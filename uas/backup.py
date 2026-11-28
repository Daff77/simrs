"""Back up both active shards and verify restore on one fifth instance."""

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import secrets
import time

from uas import ops


def label_folder(label):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", label):
        raise ValueError("Nama backup harus berupa huruf kecil, angka, atau tanda hubung")
    return ops.WORK / "backups" / label


def snapshot(service, database, schema):
    tables = ops.psql(
        service,
        f"SELECT table_name FROM information_schema.tables WHERE table_schema='{schema}' ORDER BY table_name",
        database,
    ).splitlines()
    content = {}
    for table in tables:
        if not re.fullmatch(r"[a-z_]+", table):
            raise RuntimeError(f"Nama tabel di luar kontrak SIMRS: {table}")
        statement = f"""
            SELECT count(*), encode(sha256(convert_to(
                coalesce(string_agg(row_to_json(t)::text, chr(10) ORDER BY row_to_json(t)::text), ''),
                'UTF8')), 'hex')
            FROM "{schema}"."{table}" t
        """
        count, digest = ops.psql(service, statement, database).split("|", 1)
        content[table] = {"rows": int(count), "sha256": digest}
    return content


def checksum(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def back_up(label):
    folder = label_folder(label)
    folder.mkdir()
    routes = ops.state("routes")
    previous = ops.state("mode")
    ops.save_state("mode", {**previous, "shard0": False, "shard1": False})
    began = time.monotonic()
    entries = []
    try:
        for shard in ops.DATABASES:
            service = routes[shard]
            ops.wait_until(lambda: ops.psql(
                service,
                "SELECT count(*) FROM pg_stat_activity WHERE datname LIKE 'db_%' "
                "AND xact_start IS NOT NULL AND state <> 'idle' AND query NOT LIKE 'SELECT 1%'",
                check=False,
            ) == "0", f"transaction drain {shard}", timeout=35)
        for shard, domains in ops.DATABASES.items():
            service = routes[shard]
            for domain in domains:
                database = "db_" + domain
                name = f"{shard}-{domain}.dump"
                ops.compose("exec", "-T", service, "pg_dump", "-U", "postgres", "-Fc", "-d", database,
                            "-f", f"/opt/simrs/backups/{label}/{name}")
                entries.append({
                    "shard": shard, "schema": domain, "file": name, "sha256": checksum(folder / name),
                    "tables": snapshot(service, database, domain),
                })
    finally:
        ops.save_state("mode", previous)
    manifest = {
        "label": label, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seconds": round(time.monotonic() - began, 3), "entries": entries,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def restore(label):
    folder = label_folder(label)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    expected = {(shard, domain) for shard, domains in ops.DATABASES.items() for domain in domains}
    if len(manifest["entries"]) != len(expected) or {(entry["shard"], entry["schema"]) for entry in manifest["entries"]} != expected:
        raise RuntimeError("Manifest shard tidak lengkap")
    for entry in manifest["entries"]:
        name = f"{entry['shard']}-{entry['schema']}.dump"
        if entry["file"] != name or checksum(folder / name) != entry["sha256"]:
            raise RuntimeError(f"Checksum backup gagal: {name}")
    cpu, ram = ops.resources()
    if cpu + Decimal("0.65") > Decimal("11.50") or ram + 512 > 6400:
        raise RuntimeError("Kurangi replika tambahan sebelum restore")
    began = time.monotonic()
    result = []
    ops.compose("--profile", "restore", "up", "--wait", "--wait-timeout", "60", "--no-deps", "pg-restore")
    try:
        ops.wait_until(lambda: ops.psql("pg-restore", "SELECT 1", check=False) == "1", "restore database")
        for entry in manifest["entries"]:
            database = "uas_restore_" + secrets.token_hex(8)
            ops.compose("exec", "-T", "pg-restore", "createdb", "-U", "postgres", database)
            try:
                ops.compose("exec", "-T", "pg-restore", "pg_restore", "-U", "postgres", "-d", database,
                            "--no-owner", "--no-privileges", "--exit-on-error",
                            f"/opt/simrs/backups/{label}/{entry['file']}")
                actual = snapshot("pg-restore", database, entry["schema"])
                if actual != entry["tables"]:
                    raise RuntimeError(f"Manifest restore berbeda untuk {entry['file']}")
                result.append({"shard": entry["shard"], "schema": entry["schema"], "tables": len(actual),
                               "rows": sum(table["rows"] for table in actual.values()), "match": True})
            finally:
                ops.compose("exec", "-T", "pg-restore", "dropdb", "-U", "postgres", database)
    finally:
        ops.compose("--profile", "restore", "stop", "-t", "3", "pg-restore")
    return {"label": label, "seconds": round(time.monotonic() - began, 3),
            "peak_pg_instances": 5, "entries": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "restore"])
    parser.add_argument("label")
    arguments = parser.parse_args()
    operation = back_up if arguments.action == "create" else restore
    print(json.dumps(operation(arguments.label), indent=2))
