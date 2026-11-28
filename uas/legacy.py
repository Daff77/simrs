"""Validate a legacy SIMRS export and import it into staged UAS databases.

Input is UTF-8 JSON with format "simrs-legacy-v1" and a "tables" object.
The object contains an array of complete legacy rows per named table, using
the columns in COLUMNS below. Use an empty array for an empty table.
Optional "episode_links" maps each eligible table to {old_row_id: booking_id}.
For example, {"episode_links": {"rekam_medis": {"15": 42}}}. Unlinked
historical rows preserve their data with a null encounter_id.

The default plans without contacting a database. --manifest PATH writes the
old-to-new IDs and checksums. --apply runs inside a UAS app container with the
export piped on stdin, with all mode switches false and empty migrated tables.
It never reads or modifies a legacy database. Reapply the same bundle with
writes still off to resume after an interrupted multi-database commit.
"""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import sys


MARKER = "uas-legacy-v1"
COLUMNS = {
    "pasien": "id nik nama tgl_lahir jaminan alergi created_at",
    "rekam_medis": "id pasien_id tanggal keluhan tanda_vital diagnosis tindakan dokter created_at",
    "dokter": "id str_no nama spesialisasi poliklinik tarif status created_at",
    "jadwal": "id dokter_id dokter_nama poliklinik hari jam_mulai jam_selesai kuota_harian created_at",
    "booking": "id jadwal_id pasien_id pasien_nama tanggal no_antrean status created_at",
    "obat": "id kode nama bentuk golongan stok harga created_at",
    "resep": "id no_resep pasien_id pasien_nama dokter_nama alergi_pasien tanggal status total override_alergi created_at",
    "resep_item": "id resep_id obat_id obat_nama jumlah aturan_minum harga_satuan subtotal",
    "kamar": "id kode kelas tarif_malam status created_at",
    "admisi": "id no_admisi kamar_id kamar_kode kelas tarif_malam pasien_id pasien_nama dokter_nama diagnosis tgl_masuk tgl_keluar status lama_hari total_biaya catatan_pulang",
    "visite": "id admisi_id waktu dokter catatan",
    "tagihan": "id no_invoice pasien_id pasien_nama jaminan biaya_konsultasi biaya_obat biaya_rawat biaya_lain total status metode catatan created_at paid_at",
}
REFERENCES = {
    "rekam_medis": {"pasien_id": "pasien"},
    "jadwal": {"dokter_id": "dokter"},
    "booking": {"jadwal_id": "jadwal", "pasien_id": "pasien"},
    "resep": {"pasien_id": "pasien"},
    "resep_item": {"resep_id": "resep", "obat_id": "obat"},
    "admisi": {"kamar_id": "kamar", "pasien_id": "pasien"},
    "visite": {"admisi_id": "admisi"},
    "tagihan": {"pasien_id": "pasien"},
}
SHARDED = {"pasien", "rekam_medis", "tagihan"}
EPISODE_TABLES = {"rekam_medis", "resep", "admisi", "tagihan"}
INTEGERS = set(
    "tarif kuota_harian no_antrean stok harga total override_alergi jumlah harga_satuan subtotal "
    "tarif_malam lama_hari total_biaya biaya_konsultasi biaya_obat biaya_rawat biaya_lain".split()
)
NULLABLE = {"paid_at", "tgl_keluar"}
GROUPS = {
    ("pasien", 0): ("pasien", "rekam_medis"),
    ("pasien", 1): ("pasien", "rekam_medis"),
    ("dokter", 0): ("dokter",),
    ("jadwal", 0): ("jadwal", "booking"),
    ("apotek", 1): ("obat", "resep", "resep_item"),
    ("rawatinap", 1): ("kamar", "admisi", "visite"),
    ("billing", 0): ("tagihan",),
    ("billing", 1): ("tagihan",),
}
MAX_LEGACY_ID = (1 << 31) - 1


class InvalidExport(ValueError):
    pass


def ensure(condition, message):
    if not condition:
        raise InvalidExport(message)


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        ensure(key not in obj, "Nama properti JSON duplikat.")
        obj[key] = value
    return obj


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def legacy_id(value, context):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value):
        value = int(value)
    ensure(type(value) is int and 0 < value <= MAX_LEGACY_ID, f"{context}: ID lama tidak valid.")
    return value


def read_tables(document):
    ensure(isinstance(document, dict), "Ekspor harus berupa objek JSON.")
    allowed = {"format", "tables", "episode_links"}
    ensure(set(document) <= allowed and document.get("format") == "simrs-legacy-v1", "Format ekspor tidak dikenal.")
    source = document.get("tables")
    ensure(isinstance(source, dict) and set(source) == COLUMNS.keys(), "Ekspor harus mencantumkan seluruh tabel lama.")
    tables = {}
    for name, columns in COLUMNS.items():
        ensure(isinstance(source[name], list), f"Tabel {name} harus berupa array.")
        fields = set(columns.split())
        table = tables[name] = {}
        for index, record in enumerate(source[name], start=1):
            context = f"Tabel {name}, baris {index}"
            ensure(isinstance(record, dict) and set(record) == fields, f"{context}: kolom tidak sesuai format.")
            row = dict(record)
            for field, value in row.items():
                if field == "id" or field.endswith("_id"):
                    row[field] = legacy_id(value, f"{context}.{field}")
                elif field in INTEGERS:
                    ensure(type(value) is int and -(1 << 31) <= value <= MAX_LEGACY_ID, f"{context}.{field}: integer tidak valid.")
                else:
                    ensure(isinstance(value, str) or (field in NULLABLE and value is None), f"{context}.{field}: teks tidak valid.")
                    ensure(value is None or "\x00" not in value, f"{context}.{field}: karakter NUL tidak valid.")
            if name == "pasien":
                row["nik"] = row["nik"].strip()
                ensure(re.fullmatch(r"[0-9]{16}", row["nik"]), f"{context}: NIK harus 16 digit ASCII.")
            ensure(row["id"] not in table, f"{context}: ID duplikat.")
            table[row["id"]] = row
    return tables


def distinct(rows, fields, context):
    seen = set()
    for row in rows:
        key = tuple(row[field] for field in fields)
        ensure(key not in seen, f"{context}: data unik berulang.")
        seen.add(key)


def validate_tables(tables):
    for table, constraints in REFERENCES.items():
        for old_id, row in tables[table].items():
            for field, target in constraints.items():
                ensure(row[field] in tables[target], f"{table}[{old_id}].{field}: referensi {target} tidak ditemukan.")
    for table, fields in {
        "pasien": ("nik",), "dokter": ("str_no",), "obat": ("kode",), "kamar": ("kode",),
        "booking": ("jadwal_id", "tanggal", "no_antrean"),
    }.items():
        distinct(tables[table].values(), fields, table)
    active = (row for row in tables["admisi"].values() if row["status"] == "Dirawat")
    distinct(active, ("pasien_id",), "admisi aktif")


def read_episode_links(document, tables):
    provided = document.get("episode_links", {})
    ensure(isinstance(provided, dict) and set(provided) <= EPISODE_TABLES, "episode_links tidak valid.")
    all_links = {}
    for table in sorted(EPISODE_TABLES):
        provided_links = provided.get(table, {})
        ensure(isinstance(provided_links, dict), f"episode_links.{table} harus berupa objek.")
        links = all_links[table] = {}
        for row_id, booking_id in provided_links.items():
            row_id = legacy_id(row_id, f"episode_links.{table} ID baris")
            booking_id = legacy_id(booking_id, f"episode_links.{table} ID booking")
            row = tables[table].get(row_id)
            booking = tables["booking"].get(booking_id)
            ensure(
                row is not None and booking is not None and row["pasien_id"] == booking["pasien_id"],
                f"episode_links.{table}[{row_id}]: booking tidak sesuai dengan pasien.",
            )
            links[row_id] = booking_id
        if table == "tagihan":
            ensure(len(set(links.values())) == len(links), "Satu episode memiliki lebih dari satu tagihan.")
    return all_links


def plan(document):
    tables = read_tables(document)
    validate_tables(tables)
    links = read_episode_links(document, tables)
    patient_shards = {
        old_id: hashlib.sha256(row["nik"].encode("ascii")).digest()[0] & 1
        for old_id, row in tables["pasien"].items()
    }
    id_maps = {
        table: {
            old_id: 2 * old_id + patient_shards[row.get("pasien_id", old_id)]
            for old_id, row in tables[table].items()
        }
        for table in sorted(SHARDED)
    }
    destinations = {}
    for group, names in GROUPS.items():
        _, shard = group
        destination = destinations[group] = {}
        for table in names:
            rows = destination[table] = []
            for old_id, record in sorted(tables[table].items()):
                patient = record.get("pasien_id")
                if table in SHARDED and patient_shards[patient if patient is not None else old_id] != shard:
                    continue
                row = dict(record)
                if table in SHARDED:
                    row["id"] = id_maps[table][old_id]
                if patient is not None:
                    row["pasien_id"] = id_maps["pasien"][patient]
                if table in EPISODE_TABLES:
                    row["encounter_id"] = links[table].get(old_id)
                rows.append(row)
    for table, source in tables.items():
        planned = sum(len(target.get(table, [])) for target in destinations.values())
        ensure(planned == len(source), f"{table}: jumlah baris tujuan tidak sesuai dengan sumber.")

    manifest = {
        "format": "simrs-uas-legacy-plan-v1",
        "source_counts": {table: len(rows) for table, rows in tables.items()},
        "id_maps": {table: {str(old): str(new) for old, new in mapping.items()} for table, mapping in id_maps.items()},
        "historical_without_episode": {table: len(tables[table]) - len(mapping) for table, mapping in links.items()},
        "targets": {
            group_name(group): {
                table: {"count": len(rows), "sha256": digest(rows)} for table, rows in target.items()
            }
            for group, target in destinations.items()
        },
    }
    manifest["bundle_sha256"] = digest(manifest)
    return destinations, manifest


def group_name(group):
    domain, shard = group
    return f"shard{shard}/{domain}"


def maintenance_mode():
    path = os.getenv("SIMRS_MODE_FILE")
    ensure(path, "SIMRS_MODE_FILE wajib tersedia di container UAS.")
    switches = json.loads(Path(path).read_text(encoding="utf-8"))
    ensure(
        isinstance(switches, dict) and all(switches.get(key) is False for key in ("shard0", "shard1", "session")),
        "Import membutuhkan mode pemeliharaan. Matikan semua penulisan dan perubahan sesi.",
    )


def table_checksum(connection, table, columns, sql):
    query = sql.SQL("SELECT {} FROM {} ORDER BY id").format(
        sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier(table),
    )
    return digest(connection.execute(query).fetchall())


def apply_import(destinations, manifest, report):
    maintenance_mode()
    db_key = os.getenv("SIMRS_DB_KEY")
    ensure(db_key, "SIMRS_DB_KEY wajib tersedia di container UAS.")
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row

    stages = report["aplikasi"] = {group_name(group): "pending" for group in GROUPS}
    bundle = manifest["bundle_sha256"]
    connections = {}
    with ExitStack() as resources:
        try:
            for (domain, shard), target in destinations.items():
                name = group_name((domain, shard))
                connection = psycopg.connect(
                    host="state-router", port=54320 + shard, dbname=f"db_{domain}", user=domain,
                    password=hashlib.sha256(f"{db_key}:{domain}".encode()).hexdigest(), connect_timeout=4,
                    row_factory=dict_row,
                    options=f"-c search_path={domain} -c statement_timeout=60000 -c lock_timeout=3000 -c synchronous_commit=on",
                )
                resources.callback(connection.close)
                state = connection.execute(
                    "SELECT pg_is_in_recovery() AS recovery, "
                    "current_setting('synchronous_standby_names') <> '' AS synced, "
                    "pg_try_advisory_xact_lock(hashtext('uas-legacy-v1')) AS locked"
                ).fetchone()
                ensure(not state["recovery"] and state["synced"] and state["locked"], f"{name}: primary sinkron tidak tersedia untuk import.")
                ensure(connection.execute("SELECT 1 FROM meta WHERE k='uas-v1'").fetchone(), f"{name}: schema UAS belum disiapkan.")
                connection.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
                    sql.SQL(", ").join(sql.Identifier(table) for table in (*target.keys(), "idempotency")),
                ))
                ensure(not connection.execute("SELECT 1 FROM idempotency LIMIT 1").fetchone(), f"{name}: target memuat riwayat API.")
                recorded = connection.execute("SELECT v FROM meta WHERE k=%s", (MARKER,)).fetchone()
                already_applied = recorded is not None
                ensure(not recorded or recorded["v"] == bundle, f"{name}: target memiliki bundle lain.")
                for table, rows in target.items():
                    columns = COLUMNS[table].split()
                    if table in EPISODE_TABLES:
                        columns.append("encounter_id")
                    expected_digest = manifest["targets"][name][table]["sha256"]
                    if already_applied:
                        ensure(table_checksum(connection, table, columns, sql) == expected_digest,
                               f"{name}/{table}: checksum target berbeda dari bundle.")
                        continue
                    existing = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))
                    ensure(not connection.execute(existing).fetchone(), f"{name}/{table}: target harus kosong, termasuk data seed.")
                    if rows:
                        insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)),
                            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                        )
                        with connection.cursor() as cursor:
                            cursor.executemany(insert, (tuple(row[column] for column in columns) for row in rows))
                    ensure(table_checksum(connection, table, columns, sql) == expected_digest,
                           f"{name}/{table}: checksum setelah staging berbeda dari bundle.")
                    step = 2 if table in SHARDED else 1
                    first_id = 2 if step == 2 and shard == 0 else 1
                    next_id = rows[-1]["id"] + step if rows else first_id
                    sequence = connection.execute("SELECT pg_get_serial_sequence(%s, 'id') AS name", (table,)).fetchone()["name"]
                    ensure(sequence, f"{name}/{table}: sequence ID tidak ditemukan.")
                    connection.execute(sql.SQL("ALTER SEQUENCE {} INCREMENT BY {} RESTART WITH {}").format(
                        sql.Identifier(*sequence.split(".")), sql.Literal(step), sql.Literal(next_id),
                    ))
                if already_applied:
                    stages[name] = "verified_previous_commit"
                    connection.rollback()
                else:
                    connection.execute("INSERT INTO meta (k, v) VALUES (%s, %s)", (MARKER, bundle))
                    stages[name] = "staged"
                    connections[name] = connection

            for name, connection in connections.items():
                maintenance_mode()
                stages[name] = "commit_ack_unknown"
                connection.commit()
                stages[name] = "committed"
        except psycopg.Error as exc:
            target = name if "name" in locals() else "target"
            raise InvalidExport(f"{target}: operasi database gagal ({type(exc).__name__}, SQLSTATE {exc.sqlstate or '-'}).") from exc
        finally:
            for name, status in stages.items():
                if status == "staged":
                    stages[name] = "rolled_back"


def write_manifest(path, manifest):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
        json.dump(manifest, output, indent=2, ensure_ascii=True, sort_keys=True)
        output.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export", help="File JSON UTF-8 atau - untuk stdin.")
    parser.add_argument("--manifest", type=Path, help="File baru untuk manifest lengkap dan pemetaan ID.")
    parser.add_argument("--apply", action="store_true", help="Import eksplisit ke target UAS kosong dalam mode pemeliharaan.")
    args = parser.parse_args()
    report = {}
    try:
        raw = sys.stdin.buffer.read() if args.export == "-" else Path(args.export).read_bytes()
        document = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
        destinations, manifest = plan(document)
        manifest["source_sha256"] = hashlib.sha256(raw).hexdigest()
        report.update({key: value for key, value in manifest.items() if key != "id_maps"})
        if args.manifest:
            write_manifest(args.manifest, manifest)
        if args.apply:
            apply_import(destinations, manifest, report)
        report["status"] = "applied" if args.apply else "planned"
    except (OSError, ValueError, ImportError) as exc:
        report.update(status="failed", error=str(exc))
    print(json.dumps(report, indent=2, ensure_ascii=True, sort_keys=True))
    return int(report["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
