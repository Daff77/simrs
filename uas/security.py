"""Session validation and role checks shared by the SIMRS services."""

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from flask import g, jsonify, request
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry


ROLES = frozenset({"resepsionis", "dokter", "apotek", "rawat_inap", "kasir"})
COOKIE_NAME = "simrs_session"
SESSION_TTL = 1800
COOKIE_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
PATIENT_DETAIL = re.compile(r"/[0-9]+")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
INTERNAL_READS = {
    "dokter": re.compile(r"/[0-9]+"),
    "jadwal": re.compile(r"/booking/[0-9]+"),
    "apotek": re.compile(r"/resep(?:/[0-9]+)?"),
    "rawat-inap": re.compile(r"/admisi(?:/[0-9]+)?"),
}


@lru_cache(maxsize=1)
def redis_client():
    return Redis.from_url(
        os.environ["SIMRS_REDIS_URL"],
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=3,
        retry=Retry(NoBackoff(), 0),
        health_check_interval=20,
        max_connections=12,
    )


def session_key(cookie):
    if not cookie or COOKIE_PATTERN.fullmatch(cookie) is None:
        return None
    return "simrs:session:" + hashlib.sha256(cookie.encode("ascii")).hexdigest()


def authenticate():
    if "simrs_session" not in g:
        key = session_key(request.cookies.get(COOKIE_NAME))
        encoded = redis_client().get(key) if key else None
        try:
            session = json.loads(encoded) if encoded else None
        except ValueError:
            session = None
        if not isinstance(session, dict) or not all(
            isinstance(session.get(field), str) for field in ("username", "role", "csrf_token")
        ) or session["role"] not in ROLES:
            session = None
        g.simrs_session = session
    return g.simrs_session


def csrf_matches(session):
    supplied = request.headers.get("X-CSRF-Token", "")
    return secrets.compare_digest(supplied.encode(), session["csrf_token"].encode())


def error(message, status, retry_after=None):
    response = jsonify(error=message)
    if retry_after is not None:
        response.headers["Retry-After"] = str(retry_after)
    return response, status


def session_unavailable(_exc=None):
    return error("Layanan sesi sedang tidak tersedia", 503, 2)


def mutations_available(resource):
    mode_file = os.getenv("SIMRS_MODE_FILE")
    if not mode_file:
        return True
    try:
        state = json.loads(Path(mode_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get(resource) is True


def _allowed_roles(domain, suffix, read):
    if domain == "pasien":
        if suffix == "/rekam-medis" or suffix.startswith("/rekam-medis/"):
            return {"dokter"}
        return ROLES if read else {"resepsionis"}
    if domain == "dokter":
        return ROLES if read else {"dokter"}
    if domain == "jadwal":
        if read:
            return {"dokter", "resepsionis"} if suffix == "/antrean" else ROLES
        return {"dokter", "resepsionis"} if suffix.endswith("/status") else {"resepsionis"}
    if domain == "apotek":
        if read or suffix == "/validasi-alergi":
            return {"dokter", "apotek"}
        if suffix == "/resep":
            return {"dokter"}
        if suffix.startswith("/resep/") and not suffix.endswith("/serahkan"):
            return {"dokter", "apotek"}
        return {"apotek"}
    if domain == "rawat-inap":
        if suffix.endswith("/visite"):
            return {"dokter", "rawat_inap"}
        return {"dokter", "rawat_inap"} if read else {"rawat_inap"}
    if domain == "billing":
        return {"kasir"}
    return frozenset()


def install(app, domain):
    """Authorize the public domain API and narrowly scoped service reads."""
    if domain in {"rawatinap", "rawat_inap"}:
        domain = "rawat-inap"
    prefix = "/api/" + domain

    @app.before_request
    def authorize():
        if not request.path.startswith(prefix):
            return None
        suffix = request.path[len(prefix):]
        read = request.method in SAFE_METHODS
        if read and suffix in {"/health", "/ready"}:
            return None

        internal = request.headers.get("X-SIMRS-Internal", "")
        if internal:
            expected = os.getenv("SIMRS_INTERNAL_TOKEN", "")
            internal_rule = INTERNAL_READS.get(domain)
            if (
                request.method == "GET"
                and expected
                and secrets.compare_digest(internal.encode(), expected.encode())
                and internal_rule
                and internal_rule.fullmatch(suffix)
            ):
                return None
            return error("Akses layanan ditolak", 403)

        session = authenticate()
        if not session:
            return error("Silakan masuk terlebih dahulu", 401)
        if domain == "pasien" and request.method == "DELETE" and PATIENT_DETAIL.fullmatch(suffix):
            return error("Penghapusan permanen pasien tidak diizinkan", 403)
        roles = ROLES if read and suffix == "/info" else _allowed_roles(domain, suffix, read)
        if session["role"] not in roles:
            return error("Akses peran ditolak", 403)
        if not read and not csrf_matches(session):
            return error("Token CSRF tidak valid", 403)
        return None

    @app.after_request
    def protect_response(response):
        if not request.path.startswith(prefix):
            return response
        response.headers["Cache-Control"] = "no-store"
        if domain == "pasien":
            session = g.get("simrs_session")
            suffix = request.path[len(prefix):]
            if session and session["role"] != "dokter" and PATIENT_DETAIL.fullmatch(suffix):
                body = response.get_json(silent=True)
                if isinstance(body, dict) and "rekam_medis" in body:
                    del body["rekam_medis"]
                    response.set_data(app.json.dumps(body))
        return response

    app.register_error_handler(RedisError, session_unavailable)
