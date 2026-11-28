"""Operator entry points for the isolated SIMRS UAS Compose project."""

import argparse
from collections import defaultdict
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".uas"
RUNTIME = WORK / "runtime"
ENV = WORK / ".env"
PROJECT = "simrs-uas"
BASE = ["docker", "compose", "-p", PROJECT, "-f", "compose.uas.yml", "--env-file", str(ENV)]
SERVICES = {
    "pasien": (5001, "0.55", 256), "dokter": (5002, "0.30", 160),
    "jadwal": (5003, "0.50", 224), "apotek": (5004, "0.50", 224),
    "rawat-inap": (5005, "0.40", 192), "billing": (5006, "0.55", 256),
    "auth": (5007, "0.65", 256),
}
DATABASES = {
    "shard0": ("pasien", "billing", "dokter", "jadwal", "auth"),
    "shard1": ("pasien", "billing", "apotek", "rawatinap"),
}
INITIAL_ROUTES = {"shard0": "pg-a0", "shard1": "pg-a1", "session": "redis-a"}
INACTIVE = {"shard0": False, "shard1": False, "session": False}
DATA_SERVICES = ("pg-a0", "pg-a1", "pg-b0", "pg-b1", "redis-a", "redis-b", "state-router")


def command(*args, capture=False, check=True, **kwargs):
    result = subprocess.run(
        list(args), cwd=ROOT, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        **kwargs,
    )
    if check and result.returncode:
        if capture and result.stderr:
            print(result.stderr.strip(), flush=True)
        raise RuntimeError(f"{args[0]} command failed ({result.returncode})")
    return result.stdout.strip() if capture else result.returncode


def compose(*args, **kwargs):
    return command(*BASE, *args, **kwargs)


def write_if_changed(path, contents):
    if path.exists() and path.read_text(encoding="utf-8") == contents:
        return False
    temp = path.with_suffix(".new")
    temp.write_text(contents, encoding="utf-8", newline="\n")
    temp.replace(path)
    return True


def state(name):
    return json.loads((RUNTIME / (name + ".json")).read_text(encoding="utf-8"))


def save_state(name, data):
    write_if_changed(RUNTIME / (name + ".json"), json.dumps(data, sort_keys=True) + "\n")


def router_config(routes):
    return """global
  maxconn 256
  log stdout format raw local0
defaults
  mode tcp
  timeout connect 2s
  timeout client 10m
  timeout server 10m
resolvers docker
  nameserver dns 127.0.0.11:53
  hold valid 1s
  hold nx 1s
""" + "".join(f"""
listen {name}
  bind :{bind_port}
  server active {routes[name]}:{target_port} check inter 1s resolvers docker init-addr libc,none
""" for name, bind_port, target_port in (("shard0", 54320, 5432), ("shard1", 54321, 5432), ("session", 6379, 6379)))


def gateway_config(endpoints):
    parts = []
    for domain, (port, _, _) in SERVICES.items():
        servers = [f"    server {ip}:{port} max_fails=1 fail_timeout=4s;" for ip in sorted(endpoints[domain])]
        if not servers:
            servers = ["    server 127.0.0.1:9 down;"]
        parts.append(f"upstream {domain} {{\n    zone upstream_{domain.replace('-', '_')} 64k;\n"
                     + "\n".join(servers) + "\n}\n")
    return "\n".join(parts)


def prepare():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    (WORK / "backups").mkdir(exist_ok=True)
    (WORK / "results").mkdir(exist_ok=True)
    if not ENV.exists():
        values = {key: secrets.token_hex(24) for key in (
            "POSTGRES_PASSWORD", "SIMRS_DB_KEY", "SIMRS_REPL_PASSWORD", "SIMRS_REDIS_PASSWORD",
            "SIMRS_INTERNAL_TOKEN", "AUTH_DEMO_PASSWORD",
        )}
        auth_password = hashlib.sha256((values["SIMRS_DB_KEY"] + ":auth").encode()).hexdigest()
        values["SIMRS_AUTH_DATABASE_URL"] = f"postgresql://auth:{auth_password}@state-router:54320/db_auth"
        values["SIMRS_BIND_IP"] = "127.0.0.1"
        values["SIMRS_TLS_PORT"] = "8443"
        fd = os.open(ENV, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            output.writelines(f"{key}={value}\n" for key, value in values.items())
    values = env_file()
    prefix = values["SIMRS_DB_KEY"]
    derived = {}
    for role in {role for shard in DATABASES.values() for role in shard} - {"auth"}:
        name = "SIMRS_DB_" + role.upper() + "_PASSWORD"
        if name not in values:
            derived[name] = hashlib.sha256(f"{prefix}:{role}".encode()).hexdigest()
    if derived:
        with ENV.open("a", encoding="utf-8", newline="\n") as output:
            output.writelines(f"{key}={value}\n" for key, value in sorted(derived.items()))
    if not (RUNTIME / "key.pem").exists() or not (RUNTIME / "cert.pem").exists():
        openssl = shutil.which("openssl")
        if not openssl and os.name == "nt":
            openssl = Path("C:/Program Files/Git/usr/bin/openssl.exe")
            openssl = str(openssl) if openssl.is_file() else None
        if not openssl:
            raise RuntimeError("OpenSSL diperlukan untuk sertifikat TLS lokal")
        openssl_config = RUNTIME / "openssl.cnf"
        write_if_changed(openssl_config, "[req]\ndistinguished_name=dn\n[dn]\n")
        command(
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes", "-days", "90",
            "-config", str(openssl_config),
            "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,DNS:host.docker.internal,DNS:nginx-gateway,IP:127.0.0.1",
            "-keyout", str(RUNTIME / "key.pem"), "-out", str(RUNTIME / "cert.pem"), capture=True,
        )
    if not (RUNTIME / "routes.json").exists():
        save_state("routes", INITIAL_ROUTES)
    if not (RUNTIME / "mode.json").exists():
        save_state("mode", INACTIVE)
    if not (RUNTIME / "haproxy.cfg").exists():
        write_if_changed(RUNTIME / "haproxy.cfg", router_config(state("routes")))
    if not (RUNTIME / "upstreams.conf").exists():
        write_if_changed(RUNTIME / "upstreams.conf", gateway_config(defaultdict(list)))


def psql(service, statement, database="postgres", *, check=True):
    return compose("exec", "-T", service, "psql", "-U", "postgres", "-d", database, "-XAtq",
                   "-v", "ON_ERROR_STOP=1", "-c", statement, capture=True, check=check)


def env_file():
    return dict(line.split("=", 1) for line in ENV.read_text(encoding="utf-8-sig").splitlines()
                if "=" in line and not line.lstrip().startswith("#"))


def account_fixture(burst):
    environment = {**os.environ, "AUTH_DEMO_PASSWORD": env_file()["AUTH_DEMO_PASSWORD"]}
    compose("run", "--rm", "--no-deps", "-e", "AUTH_DEMO_PASSWORD", "service-auth-a", "python",
            "-m", "uas.auth", "seed", "--burst", str(burst), env=environment)


def fixture_dataset():
    environment = {**os.environ, "SIMRS_DB_KEY": env_file()["SIMRS_DB_KEY"]}
    output = compose("exec", "-T", "-e", "SIMRS_DB_KEY", "service-jadwal-a", "python",
                     "-m", "uas.fixtures", "--load", env=environment, capture=True)
    result = json.loads(output)
    (WORK / "results" / "fixtures.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return {key: value for key, value in result.items() if key not in {"k6", "doctor_ids"}}


def redis(service, *args, check=True):
    return compose("exec", "-T", service, "sh", "-c",
                   'REDISCLI_AUTH="$SIMRS_REDIS_PASSWORD" exec redis-cli --raw "$@"', "redis-cli", *args,
                   capture=True, check=check)


def wait_until(predicate, description, timeout=85):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(1)
    raise RuntimeError(f"Timeout: {description}")


def set_sync(primary, replica_name):
    if not re.fullmatch(r"[ab][01]", replica_name):
        raise ValueError("Nama standby tidak valid")
    wait_until(lambda: psql(primary, f"SELECT count(*) FROM pg_stat_replication WHERE application_name='{replica_name}' AND state='streaming'", check=False) == "1",
               f"streaming from {primary} to {replica_name}")
    psql(primary, f"ALTER SYSTEM SET synchronous_standby_names='FIRST 1 ({replica_name})'")
    psql(primary, "SELECT pg_reload_conf()")
    wait_until(lambda: psql(primary, f"SELECT count(*) FROM pg_stat_replication WHERE application_name='{replica_name}' AND sync_state='sync'", check=False) == "1",
               f"synchronous standby {replica_name}")


def containers():
    ids = compose("ps", "-q", capture=True).splitlines()
    if not ids:
        return []
    return json.loads(command("docker", "inspect", *ids, capture=True))


def probes():
    results = {}
    for item in containers():
        service = item["Config"]["Labels"].get("com.docker.compose.service", "")
        if service.startswith("service-"):
            domain, zone = service[len("service-"):].rsplit("-", 1)
            if domain in SERVICES and zone in {"a", "b"}:
                network = item["NetworkSettings"]["Networks"][f"{PROJECT}_app-{zone}-net"]
                results[item["Id"]] = {
                    "name": service, "domain": domain, "zone": zone, "ip": network["IPAddress"],
                    "hostname": item["Config"]["Hostname"], "health": item["State"].get("Health", {}).get("Status", ""),
                    "number": int(item["Config"]["Labels"].get("com.docker.compose.container-number", 0)),
                }
    return results


def reconcile(exclude=()):
    available = defaultdict(list)
    replicas = probes()
    for identifier, replica in replicas.items():
        if replica["health"] == "healthy" and replica["ip"] and identifier not in exclude:
            available[replica["domain"]].append(replica["ip"])
    path = RUNTIME / "upstreams.conf"
    previous = path.read_text(encoding="utf-8")
    changed = write_if_changed(path, gateway_config(available))
    if changed and compose("ps", "-q", "nginx-gateway", capture=True):
        try:
            compose("exec", "-T", "nginx-gateway", "nginx", "-t", capture=True)
            compose("exec", "-T", "nginx-gateway", "nginx", "-s", "reload", capture=True)
        except RuntimeError:
            write_if_changed(path, previous)
            raise
    return replicas


def start(burst, legacy_bundle=None):
    prepare()
    require_no_failover()
    if state("routes") != INITIAL_ROUTES:
        raise RuntimeError("Primary sudah berpindah. Gunakan status dan rejoin agar node lama tidak kembali sebagai writer.")
    if legacy_bundle:
        marker = WORK / "migration.sha256"
        digest = hashlib.sha256(legacy_bundle.read_bytes()).hexdigest()
        volumes = command("docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}", capture=True)
        resuming = marker.exists() and marker.read_text(encoding="utf-8") == digest and not any(state("mode").values())
        if volumes and not resuming:
            raise RuntimeError("Impor historis membutuhkan proyek UAS bersih atau kelanjutan bundle yang sama dalam mode pemeliharaan")
        write_if_changed(marker, digest)
    save_state("mode", INACTIVE)
    environment = {**os.environ, "SIMRS_SKIP_DOMAIN_SEED": "1"} if legacy_bundle else None
    compose("build", "service-pasien-a", "frontend-web", env=environment)
    compose("up", "-d", *DATA_SERVICES)
    for digit in (0, 1):
        set_sync(f"pg-a{digit}", f"b{digit}")
    wait_until(lambda: "master_link_status:up" in redis("redis-b", "INFO", "replication", check=False), "Redis replication")
    for domain in SERVICES:
        print(f"Migrasi {domain}", flush=True)
        entry = "uas.auth" if domain == "auth" else "uas.runtime"
        compose("run", "--rm", "--no-deps", f"service-{domain}-a", "python", "-m", entry, "migrate", env=environment)
    if legacy_bundle:
        import_environment = {**environment, "SIMRS_DB_KEY": env_file()["SIMRS_DB_KEY"]}
        with legacy_bundle.open("rb") as source:
            proof = compose("run", "--rm", "-T", "--no-deps", "-e", "SIMRS_DB_KEY", "service-pasien-a",
                            "python", "-m", "uas.legacy", "-", "--apply",
                            stdin=source, env=import_environment, capture=True)
        (WORK / "results" / "legacy-import.json").write_text(proof + "\n", encoding="utf-8")
    account_fixture(burst)
    compose("up", "-d", "--no-build")
    wait_until(lambda: len([replica for replica in probes().values() if replica["health"] == "healthy"]) >= 14,
               "14 application replicas healthy")
    reconcile()
    save_state("mode", {key: True for key in INACTIVE})
    print("SIMRS UAS siap pada port TLS di .uas/.env", flush=True)


def resources():
    items = containers()
    return (
        sum((Decimal(item["HostConfig"]["NanoCpus"]) / 10**9 for item in items), Decimal(0)),
        sum(item["HostConfig"]["Memory"] // (1024 * 1024) for item in items),
    )


def scale(domain, zone, count, drain_seconds=26):
    service = f"service-{domain}-{zone}"
    current = {identifier: rep for identifier, rep in probes().items() if rep["name"] == service}
    if count < 1:
        raise ValueError("Pertahankan setidaknya satu replika dasar")
    difference = count - len(current)
    if not difference:
        return
    _, quota, memory = SERVICES[domain]
    if difference > 0:
        cpu, ram = resources()
        if cpu + Decimal(quota) * difference > Decimal("11.50") or ram + memory * difference > 6400:
            raise RuntimeError("Scale-out ditolak oleh anggaran agregat CPU/RAM")
        compose("up", "-d", "--no-deps", "--no-build", "--scale", f"{service}={count}", service)
        wait_until(lambda: sum(rep["name"] == service and rep["health"] == "healthy" for rep in probes().values()) == count, service)
    else:
        removal = sorted(current, key=lambda identifier: current[identifier]["number"], reverse=True)[: -difference]
        reconcile(removal)
        time.sleep(drain_seconds)
        command("docker", "stop", "--timeout", "30", *removal)
        command("docker", "rm", *removal)
    reconcile()


def failover(target):
    return move_active(target, "b")


def require_no_failover():
    if (RUNTIME / "failover.json").exists():
        raise RuntimeError("Promosi tertunda. Ulangi perintah failover/failback yang sama sebelum operasi lain.")


def is_primary(resource, service):
    if resource == "session":
        info = redis(service, "INFO", "replication", check=False)
        return True if "role:master" in info else False if "role:slave" in info else None
    result = psql(service, "SELECT pg_is_in_recovery()", check=False)
    return True if result == "f" else False if result == "t" else None


def move_active(target, destination):
    journal_path = RUNTIME / "failover.json"
    if journal_path.exists():
        journal = state("failover")
        if journal["target"] != target or journal["destination"] != destination:
            raise RuntimeError("Selesaikan promosi tertunda dengan target dan zona yang sama")
    else:
        keys = list(INITIAL_ROUTES) if target == "zone-a" else [target]
        routes = state("routes")
        keys = [key for key in keys if routes[key] != destination_service(key, destination)]
        if not keys:
            raise RuntimeError("Target sudah aktif di zona tujuan")
        for key in keys:
            candidate = destination_service(key, destination)
            if is_primary(key, candidate) is not False:
                raise RuntimeError(f"Target promosi belum siap sebagai standby: {candidate}")
        journal = {"target": target, "destination": destination, "keys": keys,
                   "before": routes, "fenced": False, "promoted": []}
        save_state("failover", journal)

    keys = journal["keys"]
    routes = dict(journal["before"])
    mode = state("mode")
    for key in keys:
        mode[key] = False
    save_state("mode", mode)
    stop = [routes[key] for key in keys]
    began = time.monotonic()
    if not journal["fenced"]:
        for key in keys:
            mark_fenced(key, routes[key])
        if target == "zone-a" and destination == "b":
            stop += [rep["name"] for rep in probes().values() if rep["zone"] == "a"]
        compose("stop", "-t", "1", *sorted(set(stop)))
        for key in keys:
            if compose("ps", "-q", routes[key], capture=True):
                raise RuntimeError(f"Fencing gagal untuk {routes[key]}")
        journal["fenced"] = True
        save_state("failover", journal)
    for key in keys:
        old = routes[key]
        if compose("ps", "-q", old, capture=True):
            raise RuntimeError(f"Fencing gagal untuk {old}")
        new = destination_service(key, destination)
        primary = is_primary(key, new)
        if primary is None:
            raise RuntimeError(f"Role pada {new} belum dapat dikonfirmasi")
        if not primary and key in journal["promoted"]:
            raise RuntimeError(f"Primary terpromosi tidak sesuai jurnal: {new}")
        if not primary:
            if key == "session":
                redis(new, "REPLICAOF", "NO", "ONE")
            else:
                compose("exec", "-T", "-u", "postgres", new, "pg_ctl", "-D", "/var/lib/postgresql/data/pgdata", "promote", "-w")
        if key == "session":
            compose("exec", "-T", new, "sh", "/opt/simrs/redis.sh", "set-upstream", "")
        wait_until(lambda: is_primary(key, new) is True, f"role {new}")
        if key not in journal["promoted"]:
            journal["promoted"].append(key)
            save_state("failover", journal)
        routes[key] = new
    new_config = router_config(routes)
    write_if_changed(RUNTIME / "haproxy.cfg", new_config)
    compose("exec", "-T", "state-router", "haproxy", "-c", "-f", "/opt/simrs/runtime/haproxy.cfg", capture=True)
    compose("restart", "state-router")
    save_state("routes", routes)
    reconcile()
    journal_path.unlink()
    return {"operator_seconds": round(time.monotonic() - began, 3), "routes": routes, "write_mode": mode}


def destination_service(resource, zone):
    return f"redis-{zone}" if resource == "session" else f"pg-{zone}{resource[-1]}"


def other_service(resource, primary):
    zone = "b" if primary == destination_service(resource, "a") else "a"
    return destination_service(resource, zone)


def mark_fenced(resource, service):
    parent = "/data" if resource == "session" else "/var/lib/postgresql/data"
    if compose("ps", "-q", service, capture=True):
        compose("exec", "-T", service, "touch", parent + "/.simrs-fenced")
    else:
        compose("run", "--rm", "--no-deps", "--entrypoint", "touch", service, parent + "/.simrs-fenced")


def stop_standby(resource):
    require_no_failover()
    current = state("routes")
    mode = state("mode")
    mode[resource] = False
    save_state("mode", mode)
    replica = other_service(resource, current[resource])
    mark_fenced(resource, replica)
    compose("stop", "-t", "1", replica)
    return {"stopped": replica, "routes": current, "write_mode": mode}


def rejoin(target):
    require_no_failover()
    keys = list(INITIAL_ROUTES) if target == "zone-a" else [target]
    routes = state("routes")
    mode = state("mode")
    began = time.monotonic()
    for key in keys:
        if mode[key]:
            continue
        primary = routes[key]
        replica = other_service(key, primary)
        running = bool(compose("ps", "-q", replica, capture=True))
        if key == "session":
            if running and "role:master" in redis(replica, "INFO", "replication", check=False):
                mark_fenced(key, replica)
                compose("stop", "-t", "1", replica)
                running = False
            if not running:
                compose("run", "--rm", "--no-deps", "--entrypoint", "sh", replica,
                        "-c", 'set -eu; sh /opt/simrs/redis.sh set-upstream "$1"; rm -f /data/.simrs-fenced', "rejoin", primary)
                compose("up", "-d", "--no-deps", replica)
            wait_until(lambda: "role:slave" in redis(replica, "INFO", "replication", check=False),
                       f"Redis role {replica}")
            wait_until(lambda: "master_link_status:up" in redis(replica, "INFO", "replication", check=False),
                       f"Redis replica {replica}")
            wait_until(lambda: "state=online" in redis(primary, "INFO", "replication", check=False),
                       f"Redis replica online: {replica}")
        else:
            if running and psql(replica, "SELECT pg_is_in_recovery()", check=False) == "f":
                mark_fenced(key, replica)
                compose("stop", "-t", "1", replica)
                running = False
            if not running:
                replica_name = replica.removeprefix("pg-")
                rotate_and_clone = (
                    'set -eu; if [ -s "$PGDATA/PG_VERSION" ]; then '
                    'mv "$PGDATA" "$PGDATA.fenced.$(date +%s).$$"; fi; '
                    'sh /opt/simrs/postgres.sh clone-only; rm -f /var/lib/postgresql/data/.simrs-fenced'
                )
                compose("run", "--rm", "--no-deps", "--entrypoint", "sh",
                        "-e", f"PG_UPSTREAM={primary}", "-e", f"PG_STANDBY_NAME={replica_name}",
                        replica, "-c", rotate_and_clone)
                compose("up", "-d", "--no-deps", replica)
            wait_until(lambda: psql(replica, "SELECT pg_is_in_recovery()", check=False) == "t", f"standby {replica}")
            set_sync(primary, replica.removeprefix("pg-"))
        mode[key] = True
        save_state("mode", mode)
    if target == "zone-a":
        compose("up", "-d", "--no-deps", "--no-build", *(f"service-{domain}-a" for domain in SERVICES))
        wait_until(lambda: len([replica for replica in probes().values() if replica["health"] == "healthy"]) >= 14, "Zone A application replicas")
    reconcile()
    return {"rejoin_seconds": round(time.monotonic() - began, 3), "routes": routes, "write_mode": mode}


def recent_metrics(interval):
    raw = compose("logs", "--no-color", "--no-log-prefix", "--since", f"{interval}s", "nginx-gateway", capture=True)
    latencies = defaultdict(list)
    errors = defaultdict(int)
    requests = defaultdict(int)
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        domain = entry.get("domain")
        if domain not in SERVICES or str(entry.get("route", "")).endswith(("/health", "/ready")):
            continue
        requests[domain] += 1
        if entry.get("status", 0) >= 500:
            errors[domain] += 1
        if 200 <= entry.get("status", 0) < 400:
            latencies[domain].append(entry["duration"])
    stats = command("docker", "stats", "--no-stream", "--format", "{{json .}}", capture=True)
    cpu = defaultdict(list)
    for line in stats.splitlines():
        row = json.loads(line)
        match = re.fullmatch(rf"{PROJECT}-service-(.+)-[ab]-\d+", row["Name"])
        if match and match[1] in SERVICES and row["CPUPerc"].endswith("%"):
            cpu[match[1]].append(float(row["CPUPerc"][:-1]) / float(SERVICES[match[1]][1]))
    return cpu, latencies, errors, requests


def dependencies_healthy():
    routes = state("routes")
    if not all(state("mode").values()):
        return False
    for key in ("shard0", "shard1"):
        waits = psql(routes[key], "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND pid<>pg_backend_pid()", check=False)
        if not waits.isdigit() or int(waits) > 4:
            return False
    return "connected_slaves:1" in redis(routes["session"], "INFO", "replication", check=False)


def watch(args):
    hot = defaultdict(int)
    cool = defaultdict(float)
    last_scale = float("-inf")
    while True:
        before = time.monotonic()
        replicas = reconcile()
        cpu, times, errors, requests = recent_metrics(args.interval)
        if before - last_scale >= args.cooldown:
            for domain in SERVICES:
                usage = cpu.get(domain)
                if not usage:
                    continue
                durations = sorted(times.get(domain, ()))
                p95 = durations[int((len(durations)-1)*0.95)] if durations else 0
                high = max(usage) >= args.high_cpu and p95 >= args.p95
                idle = requests[domain] == 0
                low = (idle or max(usage) < args.low_cpu) and p95 < args.p95 and errors[domain] == 0
                hot[domain] = hot[domain]+1 if high else 0
                cool[domain] = cool[domain] or before if low else 0
                counts = {zone: sum(rep["domain"] == domain and rep["zone"] == zone for rep in replicas.values()) for zone in ("a", "b")}
                decision = None
                if hot[domain] >= args.high_windows and errors[domain] == 0 and dependencies_healthy():
                    zone = min(counts, key=counts.get)
                    decision = (zone, counts[zone]+1, "scale-out")
                elif cool[domain] and before-cool[domain] >= args.low_seconds and max(counts.values()) > 1:
                    zone = max(counts, key=counts.get)
                    decision = (zone, counts[zone]-1, "scale-in")
                if decision:
                    zone, count, operation = decision
                    info = dict(event=operation, domain=domain, zone=zone, desired=count, cpu=max(usage),
                                p95=p95, requests=requests[domain], idle=idle)
                    try:
                        scale(domain, zone, count, args.drain_seconds)
                        last_scale = time.monotonic()
                        info["result"] = "ok"
                    except RuntimeError as exc:
                        info["result"] = str(exc)
                    print(json.dumps(info), flush=True)
                    hot[domain] = 0
                    cool[domain] = 0
                    break
        time.sleep(max(0, args.interval - (time.monotonic() - before)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare")
    up = commands.add_parser("start")
    up.add_argument("--burst-accounts", type=int, default=20000)
    up.add_argument("--legacy-bundle", type=Path)
    commands.add_parser("fixtures")
    commands.add_parser("status")
    commands.add_parser("reconcile")
    scaling = commands.add_parser("scale")
    scaling.add_argument("domain", choices=SERVICES)
    scaling.add_argument("zone", choices=["a", "b"])
    scaling.add_argument("count", type=int)
    outage = commands.add_parser("failover")
    outage.add_argument("target", choices=[*INITIAL_ROUTES, "zone-a"])
    for action in ("failback", "rejoin"):
        operation = commands.add_parser(action)
        operation.add_argument("target", choices=[*INITIAL_ROUTES, "zone-a"])
    standby = commands.add_parser("stop-standby")
    standby.add_argument("target", choices=INITIAL_ROUTES)
    controller = commands.add_parser("watch")
    controller.add_argument("--interval", type=int, default=30)
    controller.add_argument("--high-windows", type=int, default=3)
    controller.add_argument("--low-seconds", type=int, default=600)
    controller.add_argument("--cooldown", type=int, default=120)
    controller.add_argument("--high-cpu", type=float, default=70)
    controller.add_argument("--low-cpu", type=float, default=35)
    controller.add_argument("--p95", type=float, default=0.5)
    controller.add_argument("--drain-seconds", type=int, default=26)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare()
    elif args.action == "start":
        start(args.burst_accounts, args.legacy_bundle.resolve(strict=True) if args.legacy_bundle else None)
    elif args.action == "fixtures":
        print(json.dumps(fixture_dataset()))
    elif args.action == "reconcile":
        reconcile()
    elif args.action == "status":
        cpu, memory = resources()
        print(json.dumps(dict(routes=state("routes"), mode=state("mode"), cpu=float(cpu), memory_mib=memory, replicas=probes()), indent=2))
    elif args.action == "scale":
        scale(args.domain, args.zone, args.count)
    elif args.action == "failover":
        print(json.dumps(failover(args.target)))
    elif args.action == "failback":
        print(json.dumps(move_active(args.target, "a")))
    elif args.action == "rejoin":
        print(json.dumps(rejoin(args.target)))
    elif args.action == "stop-standby":
        print(json.dumps(stop_standby(args.target)))
    elif args.action == "watch":
        try:
            watch(args)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
