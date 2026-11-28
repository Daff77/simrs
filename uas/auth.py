"""Authentication API and explicit provisioning for synthetic UAS accounts."""

import argparse
from functools import lru_cache
import json
import os
import re
import secrets
import socket
from threading import BoundedSemaphore, Lock

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from flask import Flask, jsonify, request
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from redis.exceptions import RedisError

from uas.security import (
    COOKIE_NAME,
    ROLES,
    SESSION_TTL,
    authenticate,
    csrf_matches,
    error,
    mutations_available,
    redis_client,
    session_key,
    session_unavailable,
)


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4096
hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
verification_slots = BoundedSemaphore(2)
pool_lock = Lock()
account_pool = None
hostname = socket.gethostname()
username_pattern = re.compile(r"[a-z0-9_-]{1,64}")


def database_pool():
    global account_pool
    with pool_lock:
        if account_pool is None:
            account_pool = ConnectionPool(
                os.environ["SIMRS_AUTH_DATABASE_URL"],
                kwargs={"row_factory": dict_row, "connect_timeout": 2},
                min_size=0,
                max_size=3,
                timeout=2,
                max_waiting=4,
                check=ConnectionPool.check_connection,
                open=True,
            )
        return account_pool


@lru_cache(maxsize=1)
def dummy_hash():
    return hasher.hash(secrets.token_urlsafe(32))


def verify_account(username, password):
    with database_pool().connection() as conn:
        account = conn.execute(
            "SELECT username, role, password_hash FROM auth.accounts WHERE username = %s",
            (username,),
        ).fetchone()
    try:
        hasher.verify(account["password_hash"] if account else dummy_hash(), password)
    except VerificationError:
        return None
    return account


def session_acknowledged(client):
    local, replicas = client.execute_command("WAITAOF", 1, 1, 2000)
    return local >= 1 and replicas >= 1


@app.after_request
def identify_instance(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Served-By"] = hostname
    return response


app.register_error_handler(RedisError, session_unavailable)


@app.errorhandler(psycopg.Error)
def accounts_unavailable(_exc):
    return error("Layanan akun sedang tidak tersedia", 503, 2)


@app.get("/api/auth/health")
def health():
    return jsonify(status="ok", service="auth", container=hostname)


@app.get("/api/auth/ready")
def ready():
    redis_client().ping()
    with database_pool().connection() as conn:
        conn.execute("SELECT 1 FROM auth.accounts LIMIT 1")
    return jsonify(status="ready", service="auth", container=hostname)


@app.post("/api/auth/login")
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Username dan password wajib diisi", 400)
    username, password = data.get("username"), data.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        return error("Username dan password wajib diisi", 400)
    username = username.strip().lower()
    if username_pattern.fullmatch(username) is None or not 1 <= len(password) <= 256:
        return error("Username atau password tidak valid", 400)
    if not mutations_available("session"):
        return session_unavailable()
    if not verification_slots.acquire(blocking=False):
        return error("Layanan masuk sedang sibuk", 429, 1)
    try:
        account = verify_account(username, password)
    finally:
        verification_slots.release()
    if not account or account["role"] not in ROLES:
        return error("Username atau password tidak cocok", 401)

    cookie = secrets.token_urlsafe(32)
    session = {
        "username": account["username"],
        "role": account["role"],
        "csrf_token": secrets.token_urlsafe(32),
    }
    old_key = session_key(request.cookies.get(COOKIE_NAME))
    with redis_client().client() as client:
        if not client.set(session_key(cookie), json.dumps(session), ex=SESSION_TTL, nx=True):
            return session_unavailable()
        if old_key:
            client.delete(old_key)
        # WAITAOF must follow both writes on the same Redis connection.
        if not session_acknowledged(client):
            return session_unavailable()

    response = jsonify(session)
    response.set_cookie(
        COOKIE_NAME, cookie, max_age=SESSION_TTL, secure=True, httponly=True, samesite="Lax",
    )
    return response


@app.get("/api/auth/me")
def me():
    session = authenticate()
    if not session:
        return error("Silakan masuk terlebih dahulu", 401)
    return jsonify(session)


@app.post("/api/auth/logout")
def logout():
    session = authenticate()
    if not session:
        return error("Silakan masuk terlebih dahulu", 401)
    if not csrf_matches(session):
        return error("Token CSRF tidak valid", 403)
    if not mutations_available("session"):
        return session_unavailable()
    with redis_client().client() as client:
        if client.delete(session_key(request.cookies.get(COOKIE_NAME))) != 1:
            return error("Silakan masuk terlebih dahulu", 401)
        if not session_acknowledged(client):
            return session_unavailable()

    response = jsonify(message="Sesi ditutup")
    response.delete_cookie(COOKIE_NAME, secure=True, httponly=True, samesite="Lax")
    return response


def migrate():
    with psycopg.connect(os.environ["SIMRS_AUTH_DATABASE_URL"], connect_timeout=3) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('simrs:auth:schema'))")
        conn.execute("CREATE SCHEMA IF NOT EXISTS auth")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth.accounts (
                username TEXT PRIMARY KEY,
                role TEXT NOT NULL CHECK (role IN ('resepsionis', 'dokter', 'apotek', 'rawat_inap', 'kasir')),
                password_hash TEXT NOT NULL
            )
        """)


def seed(burst_count):
    password = os.environ.get("AUTH_DEMO_PASSWORD", "")
    if not 12 <= len(password) <= 256:
        raise SystemExit("Atur AUTH_DEMO_PASSWORD sepanjang 12–256 karakter untuk akun sintetis.")
    migrate()
    hashed = hasher.hash(password)
    with psycopg.connect(os.environ["SIMRS_AUTH_DATABASE_URL"], connect_timeout=3) as conn:
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO auth.accounts (username, role, password_hash)
                   VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING""",
                [(role, role, hashed) for role in sorted(ROLES)],
            )
            inserted = cursor.rowcount
            cursor.execute(
                """INSERT INTO auth.accounts (username, role, password_hash)
                   SELECT 'burst' || lpad(n::text, 5, '0'), 'resepsionis', %s
                   FROM generate_series(0, %s) AS n ON CONFLICT (username) DO NOTHING""",
                (hashed, burst_count - 1),
            )
            inserted += cursor.rowcount
    print(f"Akun sintetis ditambahkan: {inserted}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Siapkan tabel akun.")
    seed_command = commands.add_parser("seed", help="Tambahkan akun pengujian sintetis.")
    seed_command.add_argument("--burst", type=int, default=0)
    args = parser.parse_args()
    if args.command == "migrate":
        migrate()
    elif 0 <= args.burst <= 20000:
        seed(args.burst)
    else:
        parser.error("--burst harus antara 0 dan 20000")
