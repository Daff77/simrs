"""Exercise the UAS gateway from a local test client."""

import argparse
from dataclasses import dataclass
import hashlib
from http.cookiejar import CookieJar
from http.cookies import SimpleCookie
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    build_opener,
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
)


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "simrs-uas"
COOKIE = "simrs_session"
AUTH_SERVICES = {"service-auth-a", "service-auth-b"}


class CheckFailed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def local_gateway(value):
    url = urlsplit(value)
    host = url.hostname
    require(
        url.scheme == "https" and host and url.username is None and url.password is None
        and url.path in {"", "/"} and not url.query and not url.fragment,
        "Gunakan URL HTTPS berupa origin saja, misalnya https://localhost:8443.",
    )
    if host != "localhost":
        try:
            require(ipaddress.ip_address(host).is_loopback, "Alamat pengujian harus berupa loopback.")
        except ValueError as exc:
            raise CheckFailed("Gunakan localhost atau alamat IP loopback.") from exc
    addresses = socket.getaddrinfo(host, url.port or 443, type=socket.SOCK_STREAM)
    require(
        addresses and all(ipaddress.ip_address(info[4][0]).is_loopback for info in addresses),
        "Pengujian dengan sertifikat lokal hanya diizinkan pada alamat loopback.",
    )
    return value.rstrip("/")


def fixture_password():
    env_file = ROOT / ".uas" / ".env"
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == "AUTH_DEMO_PASSWORD":
            value = value.strip()
            if len(value) >= 2 and value[0] in {'"', "'"} and value[0] == value[-1]:
                value = value[1:-1]
            require(value, "AUTH_DEMO_PASSWORD kosong di .uas/.env.")
            return value
    raise CheckFailed("AUTH_DEMO_PASSWORD tidak ditemukan di .uas/.env.")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


@dataclass(frozen=True)
class Reply:
    status: int
    headers: object
    body: bytes
    duration_ms: float

    def json(self):
        return json.loads(self.body)


class Client:
    def __init__(self, origin, timeout=8):
        self.origin = origin
        self.timeout = timeout
        self.cookies = CookieJar()
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.opener = build_opener(
            ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context),
            HTTPCookieProcessor(self.cookies),
        )

    def request(self, method, path, payload=None, headers=None):
        headers = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.origin + path, data=data, headers=headers, method=method)
        started = time.perf_counter()
        try:
            stream = self.opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            stream = exc
        with stream:
            return Reply(stream.status, stream.headers, stream.read(), elapsed_ms(started))

    def session_cookie(self):
        return next((cookie.value for cookie in self.cookies if cookie.name == COOKIE), None)


def elapsed_ms(started):
    return round((time.perf_counter() - started) * 1000, 2)


def check(label, reply, status, results):
    require(reply.status == status, f"{label}: HTTP {reply.status}, harapan {status}.")
    entry = {
        "uji": label, "http": reply.status, "durasi_ms": reply.duration_ms,
    }
    if identity := reply.headers.get("X-Served-By"):
        entry["replika"] = identity
    results.append(entry)
    return reply


def write_headers(csrf, key):
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key}


def nik_by_shard():
    identifiers = {}
    base = secrets.randbelow(10**14 - 128)
    for offset in range(128):
        nik = f"99{base + offset:014d}"
        shard = hashlib.sha256(nik.encode("ascii")).digest()[0] & 1
        identifiers.setdefault(shard, nik)
        if len(identifiers) == 2:
            return identifiers
    raise CheckFailed("Fixture NIK untuk kedua shard tidak terbentuk.")


def verify_registration(client, csrf, results):
    run = "Uji UAS HTTP " + secrets.token_hex(7)
    ids = {}
    registered = False
    try:
        for shard, nik in sorted(nik_by_shard().items()):
            payload = {
                "nik": nik, "nama": f"{run} {shard}", "tgl_lahir": "1999-01-01",
                "jaminan": "Umum", "alergi": "-",
            }
            headers = write_headers(csrf, f"register-{run.split()[-1]}-{shard}")
            if shard == 0:
                check(
                    "Registrasi tanpa token CSRF",
                    client.request("POST", "/api/pasien", payload, {"Idempotency-Key": headers["Idempotency-Key"]}),
                    403, results,
                )
            created = check(
                f"Registrasi shard {shard}",
                client.request("POST", "/api/pasien", payload, headers), 201, results,
            ).json()
            identity = created["id"]
            require(isinstance(identity, str) and identity.isdecimal(), "ID pasien harus berupa string desimal.")
            ids[shard] = identity
            require(int(identity) > 0 and int(identity) & 1 == shard, f"Paritas ID tidak cocok dengan shard {shard}.")
            stored = check(
                f"Baca detail shard {shard}", client.request("GET", f"/api/pasien/{identity}"), 200, results,
            ).json()
            require(stored["id"] == identity and stored["nik"] == nik, "Detail pasien berbeda dari hasil registrasi.")
            require("rekam_medis" not in stored, "Resepsionis menerima rekam medis melalui detail pasien.")

            replay = check(
                f"Putar ulang idempotensi shard {shard}",
                client.request("POST", "/api/pasien", payload, headers), 201, results,
            ).json()
            require(replay == created, "Respons pengulangan berbeda dari respons awal.")
            changed = dict(payload, nama=payload["nama"] + " berbeda")
            check(
                f"Tolak penggunaan ulang kunci shard {shard}",
                client.request("POST", "/api/pasien", changed, headers), 409, results,
            )

        params = {"q": run, "limit": 1}
        first = check(
            "Halaman pertama daftar lintas shard",
            client.request("GET", "/api/pasien?" + urlencode(params)), 200, results,
        )
        rows = first.json()
        cursor = first.headers.get("X-Next-Cursor")
        require(len(rows) == 1 and cursor == rows[0]["id"], "Cursor halaman pertama tidak sesuai dengan ID terakhir.")
        second = check(
            "Halaman kedua daftar lintas shard",
            client.request("GET", "/api/pasien?" + urlencode(dict(params, before=cursor))), 200, results,
        )
        remaining = second.json()
        require(len(remaining) == 1 and not second.headers.get("X-Next-Cursor"), "Halaman akhir atau cursor tidak sesuai.")
        require(
            {rows[0]["id"], remaining[0]["id"]} == set(ids.values())
            and int(rows[0]["id"]) > int(remaining[0]["id"]),
            "Pagination tidak menemukan kedua pasien secara berurutan.",
        )
        registered = True
        return {str(shard): identity for shard, identity in ids.items()}
    finally:
        if registered:
            for shard, identity in ids.items():
                headers = write_headers(csrf, f"protected-{run.split()[-1]}-{shard}")
                reply = client.request("DELETE", f"/api/pasien/{identity}", headers=headers)
                check(f"Tolak penghapusan permanen pada shard {shard}", reply, 403, results)


def command(*args):
    completed = subprocess.run(
        args, cwd=ROOT, encoding="utf-8", errors="replace", capture_output=True, timeout=45, check=False,
    )
    require(completed.returncode == 0, f"Perintah lokal {args[0]} gagal saat {args[1]}.")
    return completed.stdout.strip()


def auth_container(instance):
    candidates = command("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}").splitlines()
    require(candidates, "Tidak ada container proyek simrs-uas yang berjalan.")
    fields = (
        '[{{json .Id}},{{json .Config.Hostname}},{{json .State.Running}},'
        '{{json (index .Config.Labels "com.docker.compose.project")}},'
        '{{json (index .Config.Labels "com.docker.compose.service")}}]'
    )
    containers = command("docker", "inspect", "--format", fields, *candidates)
    matches = []
    for line in containers.splitlines():
        identity, hostname, running, project, service = json.loads(line)
        if project == PROJECT and service in AUTH_SERVICES and hostname == instance and running:
            matches.append(identity)
    require(len(matches) == 1, "Identitas Auth dari gateway tidak cocok dengan persis satu replika Docker.")
    return matches[0]


def verify_failover(client, identity, session, results):
    container = auth_container(identity)
    cookie = client.session_cookie()
    require(bool(cookie), "Cookie hilang sebelum simulasi kegagalan.")
    started = time.perf_counter()
    try:
        command("docker", "stop", "--time", "3", container)
        command(sys.executable, "-m", "uas.ops", "reconcile")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                reply = client.request("GET", "/api/auth/me")
            except (URLError, TimeoutError):
                time.sleep(0.25)
                continue
            instance = reply.headers.get("X-Served-By")
            if reply.status == 200 and instance and instance != identity:
                require(reply.json() == session, "Akun atau token CSRF berubah setelah replika Auth dihentikan.")
                require(client.session_cookie() == cookie, "Cookie berubah setelah replika Auth dihentikan.")
                check("Sesi setelah Auth awal dihentikan", reply, 200, results)
                return {
                    "replika_dihentikan": identity, "replika_pengganti": instance,
                    "waktu_hingga_sesi_terbaca_ms": elapsed_ms(started),
                }
            time.sleep(0.25)
        raise CheckFailed("Sesi tidak diteruskan oleh replika Auth lain dalam batas pengujian.")
    finally:
        command("docker", "start", container)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = command("docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{end}}", container)
            if status != "starting":
                break
            time.sleep(0.5)
        command(sys.executable, "-m", "uas.ops", "reconcile")


def exercise(origin, password, stop_instance, output):
    results = output["pengujian"]
    client = Client(origin)
    for path, marker in [
        ("/", b'login-form'), ("/css/style.css", b"body"), ("/js/app.js", b"/api/auth/me"),
    ]:
        asset = check(f"Aset {path}", client.request("GET", path), 200, results)
        require(marker in asset.body, f"Aset {path} tidak memiliki konten yang diharapkan.")
    check("Pasien tanpa sesi", client.request("GET", "/api/pasien"), 401, results)
    bad_login = {"username": "resepsionis", "password": "invalid-" + secrets.token_hex(12)}
    denied = check(
        "Kata sandi salah", client.request("POST", "/api/auth/login", bad_login), 401, results,
    )
    require(not denied.headers.get("Set-Cookie"), "Login gagal mengeluarkan cookie.")

    login = check(
        "Login resepsionis",
        client.request("POST", "/api/auth/login", {"username": "resepsionis", "password": password}),
        200, results,
    )
    header = SimpleCookie(login.headers.get("Set-Cookie", ""))
    require(COOKIE in header, "Cookie sesi tidak diterbitkan.")
    flags = header[COOKIE]
    require(
        flags["secure"] and flags["httponly"] and flags["samesite"].lower() == "lax"
        and flags["max-age"] == "1800" and flags["path"] == "/",
        "Atribut keamanan cookie sesi tidak lengkap.",
    )
    session = login.json()
    require(
        session["username"] == session["role"] == "resepsionis" and bool(session["csrf_token"]),
        "Peran atau token CSRF hasil login tidak valid.",
    )
    first_replica = login.headers.get("X-Served-By")
    require(bool(first_replica), "Header identitas replika Auth hilang.")
    seen = set()
    for _ in range(10):
        current = check("Sesi di grup replika Auth", client.request("GET", "/api/auth/me"), 200, results)
        require(current.json() == session, "Data sesi berubah ketika permintaan berpindah replika.")
        instance = current.headers.get("X-Served-By")
        require(bool(instance), "Header identitas replika pada auth/me hilang.")
        seen.add(instance)
        if len(seen) >= 2:
            break
    require(len(seen) >= 2, "Dua replika Auth belum terlihat di gateway.")
    output["replika_auth_teramati"] = sorted(seen)

    check(
        "Resepsionis ditolak pada Billing", client.request("GET", "/api/billing/tagihan"), 403, results,
    )
    check(
        "Resepsionis ditolak pada rekam medis", client.request("GET", "/api/pasien/rekam-medis"), 403, results,
    )
    csrf = session["csrf_token"]
    output["id_pasien_fixture"] = verify_registration(client, csrf, results)
    if stop_instance:
        output["pemulihan_replika"] = verify_failover(client, first_replica, session, results)

    check("Logout tanpa CSRF", client.request("POST", "/api/auth/logout"), 403, results)
    cookie = client.session_cookie()
    check(
        "Logout sah", client.request("POST", "/api/auth/logout", headers={"X-CSRF-Token": csrf}), 200, results,
    )
    require(not client.session_cookie(), "Browser masih menyimpan cookie setelah logout.")
    check(
        "Token lama ditolak setelah logout",
        Client(origin).request("GET", "/api/auth/me", headers={"Cookie": f"{COOKIE}={cookie}"}),
        401, results,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="https://localhost:8443", help="Gateway HTTPS loopback.")
    parser.add_argument("--stop-instance", action="store_true", help="Hentikan sementara replika Auth yang melayani login.")
    args = parser.parse_args()
    output = {"status": "lulus", "pengujian": []}
    started = time.perf_counter()
    try:
        exercise(local_gateway(args.base), fixture_password(), args.stop_instance, output)
    except (CheckFailed, OSError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
        output["status"] = "gagal"
        output["error"] = str(exc)
    output["durasi_total_ms"] = elapsed_ms(started)
    print(json.dumps(output, ensure_ascii=True, indent=2))
    return int(output["status"] != "lulus")


if __name__ == "__main__":
    raise SystemExit(main())
