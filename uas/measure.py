"""Sample resource and request metrics for the isolated UAS project."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
import time

from uas import ops


def memory_mib(label):
    match = re.fullmatch(r"([\d.]+) ?([KMGT]?i?B)", label)
    if not match:
        return None
    units = {"B": 1, "kB": 1000, "KB": 1000, "KiB": 1024,
             "MB": 10**6, "MiB": 1024**2, "GB": 10**9, "GiB": 1024**3,
             "TB": 10**12, "TiB": 1024**4}
    return round(float(match[1]) * units[match[2]] / 1024**2, 3)


def sample():
    ids = ops.compose("ps", "-q", capture=True).splitlines()
    rows = ops.command("docker", "stats", "--no-stream", "--format", "{{json .}}", *ids, capture=True)
    resources = {}
    for line in rows.splitlines():
        row = json.loads(line)
        name = row["Name"]
        resources[name] = {
            "cpu_percent": float(row["CPUPerc"].rstrip("%")),
            "memory_mib": memory_mib(row["MemUsage"].split(" / ")[0]),
        }
    routes = ops.state("routes")
    databases = {}
    for shard in ("shard0", "shard1"):
        try:
            record = ops.psql(routes[shard], """
                SELECT json_build_object(
                    'connections', count(*) FILTER (WHERE backend_type = 'client backend'),
                    'active', count(*) FILTER (WHERE state = 'active' AND pid <> pg_backend_pid()),
                    'locking', count(*) FILTER (WHERE wait_event_type = 'Lock'),
                    'sync_commit_waits', count(*) FILTER (WHERE wait_event = 'SyncRep'),
                    'active_replicas', (SELECT count(*) FROM pg_stat_replication WHERE sync_state = 'sync'),
                    'max_replay_lag_bytes', (SELECT coalesce(max(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)), 0)
                                            FROM pg_stat_replication)
                ) FROM pg_stat_activity
            """, check=False)
            databases[shard] = json.loads(record)
        except (RuntimeError, ValueError):
            databases[shard] = None
    return {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "containers": resources, "databases": databases}


def gateway(elapsed):
    observations = defaultdict(list)
    outcomes = defaultdict(lambda: defaultdict(int))
    raw = ops.compose("logs", "--no-color", "--no-log-prefix", "--since", f"{max(1, elapsed)}s",
                      "nginx-gateway", capture=True)
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("domain") not in ops.SERVICES:
            continue
        domain = event["domain"]
        if event.get("route", "").endswith(("/health", "/ready")):
            continue
        observations[domain].append(event["duration"])
        outcomes[domain][str(event["status"])] += 1
    combined = {}
    for domain, measures in observations.items():
        measures.sort()
        combined[domain] = {"total": len(measures), "statuses": outcomes[domain],
                            "p95_ms": round(1000 * measures[int((len(measures)-1)*0.95)], 3)}
    return combined


def measure(duration, interval):
    start = time.monotonic()
    samples = []
    while not samples or time.monotonic() - start < duration:
        began = time.monotonic()
        samples.append(sample())
        left = min(interval - (time.monotonic() - began), duration - (time.monotonic() - start))
        if left > 0:
            time.sleep(left)
    return {"samples": samples, "gateway": gateway(int(time.monotonic() - start))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--every", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    if options.seconds < 1 or options.every < 3:
        parser.error("Durasi harus positif dan interval minimal 3 detik")
    with options.out.open("x", encoding="utf-8") as output:
        json.dump(measure(options.seconds, options.every), output, indent=2)
