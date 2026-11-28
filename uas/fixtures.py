"""Provision repeatable synthetic fixtures on the UAS stack."""

import argparse
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row


DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
CLINIC = "UAS-Poli Simulasi"
MEDICINE_GROUP = "UAS-Obat Simulasi"
DAILY_QUOTA = 40
UNITS_PER_MEDICINE = 1024


def connect(domain, shard):
    key = os.environ["SIMRS_DB_KEY"]
    return psycopg.connect(
        host="state-router",
        port=54320 + shard,
        dbname=f"db_{domain}",
        user=domain,
        password=hashlib.sha256(f"{key}:{domain}".encode()).hexdigest(),
        row_factory=dict_row,
        connect_timeout=5,
        target_session_attrs="read-write",
    )


def seed_doctors(count, created_at):
    codes = [f"UAS-DR-{number:04d}" for number in range(1, count + 1)]
    with connect("dokter", 0) as conn:
        conn.execute(
            """
            INSERT INTO dokter.dokter
                (str_no, nama, spesialisasi, poliklinik, tarif, status, created_at)
            SELECT code, code || ' Dokter Simulasi', 'Umum', %s,
                   75000 + (ordinality %% 8) * 5000, 'On-Duty', %s
            FROM unnest(%s::text[]) WITH ORDINALITY AS fixture(code, ordinality)
            ON CONFLICT (str_no) DO NOTHING
            """,
            (CLINIC, created_at, codes),
        )
        doctors = conn.execute(
            """
            SELECT id, nama FROM dokter.dokter
            WHERE str_no = ANY(%s) AND poliklinik = %s AND status = 'On-Duty'
            ORDER BY str_no
            """,
            (codes, CLINIC),
        ).fetchall()
        if len(doctors) != count:
            raise RuntimeError("Fixture doctor codes overlap existing or inactive accounts")
    return doctors


def seed_schedules(doctors, created_at):
    doctor_ids = [row["id"] for row in doctors]
    names = [row["nama"] for row in doctors]
    days = [DAYS[index % len(DAYS)] for index in range(len(doctors))]
    with connect("jadwal", 0) as conn:
        # The legacy schedule table has no unique identity for this group of fixtures.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("uas-load-schedules",))
        conn.execute(
            """
            INSERT INTO jadwal.jadwal
                (dokter_id, dokter_nama, poliklinik, hari, jam_mulai, jam_selesai,
                 kuota_harian, created_at)
            SELECT fixture.id, fixture.nama, %s, fixture.hari, '08:00', '16:00', %s, %s
            FROM unnest(%s::integer[], %s::text[], %s::text[]) AS fixture(id, nama, hari)
            WHERE NOT EXISTS (
                SELECT 1 FROM jadwal.jadwal AS stored
                WHERE stored.dokter_id = fixture.id AND stored.hari = fixture.hari
                  AND stored.poliklinik = %s AND stored.jam_mulai = '08:00'
                  AND stored.jam_selesai = '16:00'
            )
            """,
            (CLINIC, DAILY_QUOTA, created_at, doctor_ids, names, days, CLINIC),
        )
        schedules = conn.execute(
            """
            SELECT jadwal.id, jadwal.kuota_harian
            FROM jadwal.jadwal
            JOIN unnest(%s::integer[], %s::text[]) AS fixture(id, hari)
              ON jadwal.dokter_id = fixture.id AND jadwal.hari = fixture.hari
            WHERE jadwal.poliklinik = %s AND jadwal.jam_mulai = '08:00'
              AND jadwal.jam_selesai = '16:00'
            ORDER BY jadwal.id
            """,
            (doctor_ids, days, CLINIC),
        ).fetchall()
        if len(schedules) != len(doctors):
            raise RuntimeError("Fixture schedules have duplicate slots")
    return schedules


def seed_medicines(count, created_at):
    codes = [f"UAS-OBAT-{number:04d}" for number in range(1, count + 1)]
    with connect("apotek", 1) as conn:
        conn.execute(
            """
            INSERT INTO apotek.obat (kode, nama, bentuk, golongan, stok, harga, created_at)
            SELECT code, code || ' Tablet Simulasi', 'Tablet', %s, %s, 5000, %s
            FROM unnest(%s::text[]) AS fixture(code)
            ON CONFLICT (kode) DO NOTHING
            """,
            (MEDICINE_GROUP, UNITS_PER_MEDICINE, created_at, codes),
        )
        medicines = conn.execute(
            """
            SELECT id, stok FROM apotek.obat
            WHERE kode = ANY(%s) AND golongan = %s
            ORDER BY kode
            """,
            (codes, MEDICINE_GROUP),
        ).fetchall()
        if len(medicines) != count:
            raise RuntimeError("Fixture medicine codes overlap existing records")
    return [row for row in medicines if row["stok"] > 0]


def seed_rooms(count, created_at):
    codes = [f"UAS-BED-{number:04d}" for number in range(1, count + 1)]
    with connect("rawatinap", 1) as conn:
        conn.execute(
            """
            INSERT INTO rawatinap.kamar (kode, kelas, tarif_malam, status, created_at)
            SELECT code, 'Kelas 3', 300000, 'Tersedia', %s
            FROM unnest(%s::text[]) AS fixture(code)
            ON CONFLICT (kode) DO NOTHING
            """,
            (created_at, codes),
        )
        return conn.execute(
            """
            SELECT id FROM rawatinap.kamar
            WHERE kode = ANY(%s) AND kelas = 'Kelas 3' AND status = 'Tersedia'
            ORDER BY kode
            """,
            (codes,),
        ).fetchall()


def positive_count(value):
    count = int(value)
    if not 1 <= count <= 9999:
        raise argparse.ArgumentTypeError("Fixture count must be between 1 and 9999")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--load", action="store_true", required=True)
    parser.add_argument("--doctors", type=positive_count, default=120)
    parser.add_argument("--medicines", type=positive_count, default=40)
    parser.add_argument("--rooms", type=positive_count, default=1100)
    args = parser.parse_args()
    created_at = datetime.now(timezone(timedelta(hours=7))).isoformat(timespec="seconds")
    doctors = seed_doctors(args.doctors, created_at)
    schedules = seed_schedules(doctors, created_at)
    medicines = seed_medicines(args.medicines, created_at)
    rooms = seed_rooms(args.rooms, created_at)
    selectors = {
        "UAS_JADWAL_IDS": ",".join(str(row["id"]) for row in schedules),
        "UAS_OBAT_IDS": ",".join(str(row["id"]) for row in medicines),
        "UAS_KAMAR_IDS": ",".join(str(row["id"]) for row in rooms),
    }
    slots_per_week = sum(row["kuota_harian"] for row in schedules)
    print(json.dumps({
        "doctor_ids": [row["id"] for row in doctors],
        "schedule_count": len(schedules),
        "nominal_appointment_slots_in_16_weeks": slots_per_week * 16,
        "medication_stock_remaining": sum(row["stok"] for row in medicines),
        "rooms_available": len(rooms),
        "k6": selectors,
    }))


if __name__ == "__main__":
    main()
