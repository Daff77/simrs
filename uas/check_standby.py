"""Verify bounded writes and read readiness when a PostgreSQL standby stops."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time

from uas import ops
from uas.check_http import Client, fixture_password, local_gateway, require


def probe(origin, evidence):
    require(ops.state("routes") == ops.INITIAL_ROUTES and all(ops.state("mode").values()),
            "Uji standby membutuhkan kedua pasangan sehat dan primary di Zone A")
    auth = Client(origin)
    login = auth.request("POST", "/api/auth/login", {"username": "resepsionis", "password": fixture_password()})
    require(login.status == 200, "Login penguji gagal")
    headers = {"Cookie": f"simrs_session={auth.session_cookie()}",
               "X-CSRF-Token": login.json()["csrf_token"]}
    lists = auth.request("GET", "/api/pasien?limit=100")
    require(lists.status == 200, "Daftar pasien belum tersedia")
    existing = next((row["id"] for row in lists.json() if int(row["id"]) % 2), None)
    require(existing, "Siapkan pasien uji pada shard 1 terlebih dahulu")

    payloads = []
    while len(payloads) < 4:
        nik = str(9600000000000000 + secrets.randbelow(100000000000000))
        if hashlib.sha256(nik.encode()).digest()[0] & 1:
            payloads.append(({"nik": nik, "nama": "Fixture standby UAS", "tgl_lahir": "1990-01-01", "jaminan": "Umum"},
                             secrets.token_hex(20)))

    def mutation(item):
        data, key = item
        response = Client(origin, timeout=14).request("POST", "/api/pasien", data,
                                                       {**headers, "Idempotency-Key": key})
        return {"http": response.status, "ms": response.duration_ms}

    ops.compose("stop", "-t", "1", "pg-b1")
    began = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(mutation, item) for item in payloads]
            time.sleep(0.5)
            read = auth.request("GET", f"/api/pasien/{existing}")
            evidence["read_during_writes"] = {"http": read.status, "ms": read.duration_ms}
            evidence["writes_without_standby"] = [item.result() for item in pending]
    finally:
        ops.compose("up", "-d", "--no-deps", "pg-b1")
        ops.set_sync("pg-a1", "b1")
        evidence["standby_recovery_seconds"] = round(time.monotonic() - began, 3)
    evidence["same_key_after_recovery"] = [mutation(item) for item in payloads]
    for data, _key in payloads:
        count = ops.psql("pg-a1", f"SELECT count(*) FROM pasien.pasien WHERE nik='{data['nik']}'", database="db_pasien")
        require(count == "1", "Retry tidak menghasilkan tepat satu baris")
    evidence["rows_per_key"] = [1] * len(payloads)
    require(evidence["read_during_writes"]["http"] == 200, "Baca gagal saat transaksi menunggu standby")
    require(all(item["http"] == 503 for item in evidence["writes_without_standby"]), "Ada penulisan diakui tanpa standby")
    require(all(item["http"] == 201 for item in evidence["same_key_after_recovery"]), "Retry setelah pulih gagal")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--base", default="https://127.0.0.1:8443")
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    evidence = {"status": "lulus"}
    try:
        probe(local_gateway(args.base), evidence)
    except Exception as exc:
        evidence.update(status="gagal", error=str(exc))
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(evidence, output, indent=2)
    print(json.dumps(evidence))
    sys.exit(evidence["status"] != "lulus")
