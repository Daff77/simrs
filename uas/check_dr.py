"""Verify data and session continuity by failing over the isolated UAS stack."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import secrets
from threading import Event
import time

from uas import ops
from uas.check_http import COOKIE, CheckFailed, Client, fixture_password, local_gateway, require, write_headers


TEST_DATE = date.today()
TODAY = TEST_DATE.isoformat()
BOOKING_DAY = (TEST_DATE + timedelta(days=(-TEST_DATE.weekday()) % 7)).isoformat()
READ_RTO_SECONDS = 120
PROBE_INTERVAL = 5


def validate_project():
    require(ops.PROJECT == "simrs-uas", "Pengujian hanya dapat memakai proyek simrs-uas.")
    labels = [item["Config"]["Labels"] for item in ops.containers()]
    require(labels and all(label.get("com.docker.compose.project") == "simrs-uas" for label in labels),
            "Container proyek simrs-uas belum siap.")
    services = {label.get("com.docker.compose.service") for label in labels}
    require(set(ops.DATA_SERVICES) | {"nginx-gateway"} <= services, "Topologi database uji belum lengkap.")
    require(ops.state("routes") == ops.INITIAL_ROUTES and all(ops.state("mode").values()),
            "Pulihkan seluruh primary ke zona A dan aktifkan proteksi sebelum pengujian.")


def find_niks(count):
    prefix = f"97{secrets.randbelow(10**8):08d}"
    groups = {0: [], 1: []}
    probes = {}
    for index in range(1, 4 * count + 1):
        nik = prefix + f"{index:06d}"
        shard = sha256(nik.encode()).digest()[0] & 1
        if len(groups[shard]) < count // 2:
            groups[shard].append(nik)
        else:
            probes.setdefault(shard, nik)
        if len(probes) == 2:
            return groups, probes
    raise RuntimeError("Tidak dapat membagi fixture dengan tepat ke kedua shard.")


def sql_copy(service, database, columns, rows, statement):
    tabular = "\n".join("\t".join(map(str, row)) for row in rows)
    script = f"""SET statement_timeout = '40s';
BEGIN;
CREATE TEMP TABLE uji_dr ({columns}) ON COMMIT DROP;
COPY uji_dr FROM STDIN;
{tabular}
\\.
{statement}
COMMIT;
"""
    return ops.compose(
        "exec", "-T", service, "psql", "-U", "postgres", "-d", database, "-XAtq", "-v", "ON_ERROR_STOP=1",
        capture=True, input=script, timeout=55,
    )


def seed(count, marker):
    groups, mutation_niks = find_niks(count)
    patients = {}
    for shard, niks in groups.items():
        rows = [(nik, f"{marker}-{nik}") for nik in niks]
        raw = sql_copy(f"pg-a{shard}", "db_pasien", "nik text, nama text", rows, f"""
INSERT INTO pasien.pasien (nik, nama, tgl_lahir, jaminan, alergi, created_at)
SELECT nik, nama, '1999-01-01', 'Umum', '-', '{TODAY}' FROM uji_dr
RETURNING id, nama;
""")
        patients[shard] = [(int(identity), name) for identity, name in (row.split("|") for row in raw.splitlines())]
        require(len(patients[shard]) == count // 2 and all(identity & 1 == shard for identity, _ in patients[shard]),
                f"ID fixture tidak sesuai dengan shard {shard}.")

    doctor = int(ops.psql("pg-a0", "SELECT MIN(id) FROM dokter.dokter WHERE status='On-Duty'", "db_dokter"))
    schedule = int(ops.psql("pg-a0", f"""
INSERT INTO jadwal.jadwal (dokter_id, dokter_nama, poliklinik, hari, jam_mulai, jam_selesai, kuota_harian, created_at)
VALUES ({doctor}, 'Dokter Simulasi DR', '{marker}', 'Senin', '08:00', '16:00', {count}, '{TODAY}')
RETURNING id;
""", "db_jadwal"))
    source = [row for group in patients.values() for row in group]
    raw = sql_copy("pg-a0", "db_jadwal", "pasien_id bigint, pasien_nama text, nomor integer",
                   [(identity, name, number) for number, (identity, name) in enumerate(source, 1)], f"""
INSERT INTO jadwal.booking (jadwal_id, pasien_id, pasien_nama, tanggal, no_antrean, status, created_at)
SELECT {schedule}, pasien_id, pasien_nama, '{BOOKING_DAY}', nomor, 'Selesai', '{TODAY}' FROM uji_dr
RETURNING pasien_id, id;
""")
    sessions = {int(identity): int(episode) for identity, episode in (row.split("|") for row in raw.splitlines())}
    require(len(sessions) == count, "Jumlah episode fixture tidak cocok.")
    for shard, group in patients.items():
        rows = [(identity, name, sessions[identity]) for identity, name in group]
        layout = "pasien_id bigint, pasien_nama text, encounter_id bigint"
        sql_copy(f"pg-a{shard}", "db_pasien", layout, rows, f"""
INSERT INTO pasien.rekam_medis (pasien_id, tanggal, keluhan, diagnosis, dokter, created_at, encounter_id)
SELECT pasien_id, '{BOOKING_DAY}', '{marker}', 'Diagnosis sintetis', 'Dokter Simulasi DR', '{TODAY}', encounter_id
FROM uji_dr;
""")
        sql_copy(f"pg-a{shard}", "db_billing", layout, rows, f"""
INSERT INTO billing.tagihan
  (no_invoice, pasien_id, pasien_nama, biaya_konsultasi, total, status, catatan, created_at, encounter_id)
SELECT pasien_nama, pasien_id, pasien_nama, 75000, 75000, 'Belum Lunas', '{marker}', '{TODAY}', encounter_id
FROM uji_dr;
""")
    return patients, schedule, mutation_niks


def checksum(service, database, table, where):
    return json.loads(ops.psql(service, f"""
SELECT json_build_object(
  'jumlah', count(*),
  'sha256', encode(sha256(convert_to(COALESCE(string_agg(to_jsonb(s)::text, E'\\n' ORDER BY s.id), ''), 'UTF8')), 'hex')
)
FROM {table} s WHERE {where};
""", database))


def snapshot(routes, marker, schedule):
    evidence = {}
    for shard in (0, 1):
        service = routes[f"shard{shard}"]
        evidence[f"shard{shard}"] = {
            "pasien": checksum(service, "db_pasien", "pasien.pasien", f"s.nama LIKE '{marker}-%'"),
            "rekam_medis": checksum(service, "db_pasien", "pasien.rekam_medis", f"s.keluhan = '{marker}'"),
            "tagihan": checksum(service, "db_billing", "billing.tagihan", f"s.catatan = '{marker}'"),
        }
    evidence["booking"] = checksum(routes["shard0"], "db_jadwal", "jadwal.booking", f"s.jadwal_id = {schedule}")
    return evidence


def login(origin, password):
    client = Client(origin)
    deadline = time.monotonic() + 25
    while True:
        reply = client.request("POST", "/api/auth/login", {"username": "resepsionis", "password": password})
        if reply.status == 200 and client.session_cookie():
            return client, reply.json()
        if reply.status not in {429, 502, 503, 504} or time.monotonic() >= deadline:
            raise CheckFailed(f"Login fixture gagal (HTTP {reply.status}).")
        time.sleep(1)


def probe_round(origin, client, account, ids, revoked):
    replies = {}
    try:
        auth = client.request("GET", "/api/auth/me")
        replies["sesi"] = auth.status
        for shard, identity in ids.items():
            reply = client.request("GET", f"/api/pasien/{identity}")
            replies[f"shard{shard}"] = reply.status
            if reply.status == 200:
                require(reply.json()["id"] == str(identity), "Identitas pasien berbeda.")
        invalid = Client(origin).request("GET", "/api/auth/me", headers={"Cookie": f"{COOKIE}={revoked}"})
        replies["cookie_dicabut"] = invalid.status
        replies["lulus"] = (auth.status == 200 and auth.json() == account and invalid.status == 401
                            and all(replies[f"shard{shard}"] == 200 for shard in ids))
    except Exception as exc:
        replies.update(lulus=False, error=type(exc).__name__)
    return replies


def watch(origin, client, account, ids, revoked, started, promoted, cancelled, rounds):
    streak = 0
    deadline = started + READ_RTO_SECONDS
    while time.monotonic() < deadline and not cancelled.is_set():
        tick = time.monotonic()
        after_promotion = promoted.is_set()
        result = probe_round(origin, client, account, ids, revoked)
        duration = round(time.monotonic() - started, 3)
        rounds.append({"t_mulai_detik": round(tick - started, 3), "t_selesai_detik": duration,
                       "setelah_promosi": after_promotion, **result})
        streak = streak + 1 if after_promotion and result["lulus"] else 0
        if streak >= 3 and duration <= READ_RTO_SECONDS:
            return duration
        cancelled.wait(max(0, min(deadline, tick + PROBE_INTERVAL) - time.monotonic()))
    return None


def write_probe(client, csrf_token, marker, shard, nik, expected):
    reply = client.request(
        "POST", "/api/pasien", {"nik": nik, "nama": f"{marker}-probe-{shard}", "tgl_lahir": "1999-01-01", "jaminan": "Umum"},
        write_headers(csrf_token, f"{marker}-probe-{shard}"),
    )
    require(reply.status == expected, f"Probe tulis shard {shard} memberi HTTP {reply.status}, target {expected}.")
    return {"shard": shard, "http": reply.status, "durasi_ms": reply.duration_ms}


def exercise(origin, size, target, rejoin, output):
    validate_project()
    marker = f"DR-{size}-{secrets.token_hex(5)}"
    output["fixture"] = marker
    patients, schedule, mutation_niks = seed(size, marker)
    eligible = {shard: group[0][0] for shard, group in patients.items()}
    baseline = snapshot(ops.state("routes"), marker, schedule)
    output["sebelum"] = baseline
    require(baseline["booking"]["jumlah"] == size
            and all(item["jumlah"] == size // 2 for shard in (0, 1) for item in baseline[f"shard{shard}"].values()),
            "Jumlah baseline per shard berbeda dari jumlah fixture yang diminta.")

    password = fixture_password()
    client, account = login(origin, password)
    revoke_client, revoke_account = login(origin, password)
    revoked = revoke_client.session_cookie()
    logout = revoke_client.request("POST", "/api/auth/logout", headers={"X-CSRF-Token": revoke_account["csrf_token"]})
    require(logout.status == 200, "Cookie kontrol belum berhasil dicabut.")
    require(probe_round(origin, client, account, eligible, revoked)["lulus"], "Probe baseline tidak lulus.")

    promoted, cancelled = Event(), Event()
    rounds = output["probe"] = []
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as executor:
        watcher = executor.submit(watch, origin, client, account, eligible, revoked, started, promoted, cancelled, rounds)
        try:
            output["alih_layanan"] = ops.failover(target)
            promoted.set()
            output["rto_baca_detik"] = watcher.result()
        finally:
            cancelled.set()
    require(output["rto_baca_detik"] is not None, f"Probe tidak stabil dalam {READ_RTO_SECONDS} detik.")
    observed = snapshot(ops.state("routes"), marker, schedule)
    output["setelah"] = observed
    output["data_pasien_terkonfirmasi_hilang"] = sum(
        max(0, baseline[f"shard{s}"]["pasien"]["jumlah"] - observed[f"shard{s}"]["pasien"]["jumlah"]) for s in (0, 1)
    )
    require(observed == baseline, "Jumlah atau checksum data terkonfirmasi berubah.")

    affected = (0, 1) if target == "zone-a" else (0,)
    output["tulis_terdegradasi"] = [write_probe(client, account["csrf_token"], marker, s, mutation_niks[s], 503)
                                   for s in affected]
    if target == "zone-a":
        rejected = Client(origin).request("POST", "/api/auth/login", {"username": "resepsionis", "password": password})
        output["login_terdegradasi_http"] = rejected.status
        require(rejected.status == 503, "Pembuatan sesi seharusnya ditahan selama Redis tanpa pasangan.")
    if rejoin:
        ops.rejoin(target)
        output["rejoin"] = {"rute": ops.state("routes"), "mode": ops.state("mode")}
        output["tulis_pulih"] = [write_probe(client, account["csrf_token"], marker, s, mutation_niks[s], 201)
                                  for s in affected]
        output["rto_tulis_detik"] = round(time.monotonic() - started, 3)
        if target == "zone-a":
            login(origin, password)
            output["login_pulih_http"] = 200


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int, choices=(2000, 10000))
    parser.add_argument("target", choices=("shard0", "zone-a"))
    parser.add_argument("--base", default="https://localhost:8443")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rejoin", action="store_true")
    args = parser.parse_args()

    evidence = {"status": "lulus", "ukuran": args.size, "target": args.target}
    started = time.monotonic()
    try:
        exercise(local_gateway(args.base), args.size, args.target, args.rejoin, evidence)
    except Exception as exc:
        evidence["status"] = "gagal"
        evidence["error"] = str(exc)
    evidence["durasi_total_detik"] = round(time.monotonic() - started, 3)
    output = json.dumps(evidence, indent=2, ensure_ascii=True) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(output, encoding="utf-8")
    print(output, end="")
    return int(evidence["status"] != "lulus")


if __name__ == "__main__":
    raise SystemExit(main())
