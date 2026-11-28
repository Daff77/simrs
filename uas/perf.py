"""Run the SIMRS UAS k6 scenarios and retain the measurement artifacts."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
UAS = ROOT / ".uas"
RESULTS = UAS / "results"
NETWORK = "simrs-uas_frontend-net"
SELECTORS = ("UAS_JADWAL_IDS", "UAS_OBAT_IDS", "UAS_KAMAR_IDS")
EXECUTION_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA",
    "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "LANG", "LC_ALL", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_HOST",
    "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH",
}
JOURNEY_SETTINGS = {
    "targets": "UAS_VU_TARGETS",
    "ramp": "UAS_RAMP_SECONDS",
    "plateau": "UAS_PLATEAU_SECONDS",
    "wait_min": "UAS_WAIT_MIN_SECONDS",
    "wait_max": "UAS_WAIT_MAX_SECONDS",
    "grace": "UAS_GRACE_SECONDS",
    "seed": "UAS_SEED",
    "run_prefix": "UAS_RUN_PREFIX",
}
LOGIN_SETTINGS = {
    "vus": "UAS_LOGIN_VUS",
    "attempts": "UAS_LOGIN_ATTEMPTS",
    "lead": "UAS_LOGIN_LEAD_SECONDS",
    "verify_every": "UAS_LOGIN_VERIFY_EVERY",
    "start_ms": "UAS_LOGIN_START_MS",
    "account_offset": "UAS_LOGIN_ACCOUNT_OFFSET",
}


def config_value(name, default=None):
    for line in (UAS / ".env").read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                return value[1:-1]
            return value
    return default


def child_environment():
    password = config_value("AUTH_DEMO_PASSWORD")
    if not password:
        raise ValueError("AUTH_DEMO_PASSWORD belum tersedia. Jalankan python -m uas.ops prepare.")
    env = {key: value for key, value in os.environ.items() if key.upper() in EXECUTION_ENV}
    env["AUTH_DEMO_PASSWORD"] = password
    return env


def read_selectors():
    path = RESULTS / "fixtures.json"
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    values = payload.get("k6") if isinstance(payload, dict) else None
    if not isinstance(values, dict) or any(
        not re.fullmatch(r"[1-9]\d*(,[1-9]\d*)*", str(values.get(key, ""))) for key in SELECTORS
    ):
        raise ValueError("Selector k6 di .uas/results/fixtures.json kosong atau tidak valid.")
    return {key: values[key] for key in SELECTORS}


def build_command(args, summary, raw):
    if args.native:
        binary = shutil.which("k6")
        if not binary:
            raise ValueError("k6 belum tersedia di PATH untuk mode --native.")
        command = [binary]
        script_path = str(ROOT / "scripts" / f"uas-{args.suite}.js")
        summary_path = str(summary)
        raw_path = str(raw) if raw else None
        origin = args.base_url or "https://localhost:" + config_value("SIMRS_TLS_PORT", "8443")
        container = None
    else:
        container = f"simrs-perf-{uuid4().hex[:12]}"
        command = [
            "docker", "run", "--name", container, "--network", NETWORK,
            "--cpus", "1.5", "--memory", f"{args.generator_memory}m", "--env", "AUTH_DEMO_PASSWORD",
            "--mount", f"type=bind,source={ROOT / 'scripts'},target=/scripts,readonly",
            "--mount", f"type=bind,source={RESULTS},target=/results",
            "grafana/k6:latest",
        ]
        script_path = f"/scripts/uas-{args.suite}.js"
        summary_path = f"/results/{summary.name}"
        raw_path = f"/results/{raw.name}" if raw else None
        origin = args.base_url or "https://nginx-gateway"
    variables = {"BASE_URL": origin, "UAS_SUMMARY": summary_path}
    if args.verify_tls:
        variables["UAS_VERIFY_TLS"] = "1"
    settings = JOURNEY_SETTINGS if args.suite == "journey" else LOGIN_SETTINGS
    variables.update({
        setting: str(getattr(args, name)) for name, setting in settings.items()
        if getattr(args, name) is not None
    })
    if args.suite == "journey":
        if args.smoke:
            variables["UAS_SMOKE"] = "1"
        if args.reuse_test_sessions:
            variables["UAS_REUSE_TEST_SESSIONS"] = "1"
        if not args.no_fixtures:
            variables.update(read_selectors())
    command.extend(["run", "--quiet", "--include-system-env-vars"])
    if raw_path:
        command.extend(["--out", f"json={raw_path}"])
    for name, value in variables.items():
        command.extend(["--env", f"{name}={value}"])
    command.append(script_path)
    return command, container


def run_k6(command, environment, container, log_path):
    with log_path.open("x", encoding="utf-8") as log:
        process = subprocess.Popen(
            command, cwd=ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", bufsize=1,
        )
        try:
            with process.stdout:
                for line in process.stdout:
                    log.write(line)
                    log.flush()
                    print(line, end="", flush=True)
            return process.wait()
        except KeyboardInterrupt:
            try:
                if container:
                    subprocess.run(
                        ["docker", "stop", "--timeout", "5", container], cwd=ROOT, env=environment,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=10,
                    )
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            return 130


def rolling_window(offsets):
    offsets.sort()
    left = 0
    busiest = 0
    window_start = None
    for right, offset in enumerate(offsets):
        while offset - offsets[left] >= 1000:
            left += 1
        if right - left + 1 > busiest:
            busiest = right - left + 1
            window_start = offsets[left]
    return {
        "send_samples": len(offsets),
        "busiest_rolling_second_count": busiest,
        "busiest_window_start_offset_ms": window_start,
        "send_window_ms": offsets[-1] - offsets[0] if offsets else None,
    }


def percentile(sorted_values, percentage):
    index = (len(sorted_values) - 1) * percentage
    lower = int(index)
    upper = min(lower + 1, len(sorted_values) - 1)
    sample = sorted_values[lower] + (index - lower) * (sorted_values[upper] - sorted_values[lower])
    return round(sample, 3)


def analyze_raw(path, suite):
    offsets = []
    durations = defaultdict(list)
    failed = defaultdict(int)
    metric = "burst_send_offset_ms" if suite == "login" else "http_req_duration"
    with path.open(encoding="utf-8") as raw:
        for line in raw:
            if f'"{metric}"' not in line:
                continue
            try:
                point = json.loads(line)
            except json.JSONDecodeError:
                continue
            if point.get("type") != "Point" or point.get("metric") != metric:
                continue
            sample = point["data"]
            if suite == "login":
                offsets.append(sample["value"])
                continue
            tags = sample["tags"]
            if tags.get("phase") != "clinical":
                continue
            key = tuple(tags.get(tag, "") for tag in ("plateau", "service", "operation", "name"))
            durations[key].append(sample["value"])
            expected = tags.get("expected_response")
            if expected is None:
                expected = str(tags.get("status", "")) in ("200", "201")
            if expected not in (True, "true"):
                failed[key] += 1
    if suite == "login":
        return rolling_window(offsets)
    endpoints = []
    for key, values in sorted(durations.items()):
        plateau, service, operation, endpoint = key
        values.sort()
        endpoints.append({
            "plateau": plateau,
            "service": service,
            "operation": operation,
            "endpoint": endpoint,
            "requests": len(values),
            "failed": failed[key],
            "p95_ms": percentile(values, 0.95),
            "p99_ms": percentile(values, 0.99),
        })
    return {"by_plateau_endpoint": endpoints}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    suites = parser.add_subparsers(dest="suite", required=True)
    journey = suites.add_parser("journey", help="Alur pasien lintas layanan")
    login = suites.add_parser("login", help="Burst login dengan akun sintetis")
    for suite in (journey, login):
        suite.add_argument("--label", required=True, help="Nama unik untuk rangkaian hasil")
        suite.add_argument("--native", action="store_true", help="Pakai k6 lokal dari PATH")
        suite.add_argument("--base-url", help="Origin HTTPS privat untuk stack UAS")
        suite.add_argument("--verify-tls", action="store_true")
        suite.add_argument("--generator-memory", type=int, default=900, metavar="MIB")
    journey.add_argument("--smoke", action="store_true")
    journey.add_argument("--targets")
    journey.add_argument("--run-prefix")
    for name in ("ramp", "plateau", "wait-min", "wait-max", "grace", "seed"):
        journey.add_argument(f"--{name}", type=int)
    journey.add_argument("--no-raw", action="store_true")
    journey.add_argument("--no-fixtures", action="store_true")
    journey.add_argument("--reuse-test-sessions", action="store_true",
                         help="Pisahkan beban transaksi klinis dari penyiapan sesi pada profil singkat")
    for name in ("vus", "attempts", "lead", "verify-every", "start-ms", "account-offset"):
        login.add_argument(f"--{name}", type=int)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", args.label):
        parser.error("--label harus 1–64 karakter dengan huruf, angka, titik, garis bawah atau tanda hubung.")
    if not 256 <= args.generator_memory <= 1536:
        parser.error("--generator-memory harus berada di antara 256 dan 1536 MiB.")
    return args


def main():
    args = parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    RESULTS.mkdir(parents=True, exist_ok=True)
    summary = RESULTS / f"{args.label}.summary.json"
    raw = None if args.suite == "journey" and args.no_raw else RESULTS / f"{args.label}.points.ndjson"
    analysis = RESULTS / f"{args.label}.analysis.json"
    log = RESULTS / f"{args.label}.log"
    if any(path.exists() for path in (summary, raw, analysis, log) if path):
        print("Label sudah dipakai. Pilih label baru agar hasil lama tersimpan.", file=sys.stderr)
        return 2
    try:
        environment = child_environment()
        command, container = build_command(args, summary, raw)
        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        if container:
            print(f"Generator Docker memakai batas terpisah 1,5 CPU dan {args.generator_memory} MiB RAM.", flush=True)
        container_state = None
        try:
            result = run_k6(command, environment, container, log)
        finally:
            if container:
                inspect = subprocess.run(
                    ["docker", "inspect", "--format", "{{json .State}}", container],
                    cwd=ROOT, env=environment, text=True, capture_output=True,
                )
                if inspect.returncode == 0:
                    state = json.loads(inspect.stdout)
                    container_state = {key: state.get(key) for key in ("Status", "OOMKilled", "ExitCode")}
                    if state.get("Status") in {"exited", "created", "dead"}:
                        subprocess.run(["docker", "rm", container], cwd=ROOT, env=environment,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        evidence = {
            "suite": args.suite,
            "label": args.label,
            "generator": f"docker (1.5 CPU, {args.generator_memory} MiB)" if container else "native",
            "started_at": started_at,
            "k6_exit_code": result,
            "container_state": container_state,
            "k6_summary": summary.name if summary.is_file() else None,
            "raw_metrics": raw.name if raw and raw.is_file() else None,
            "settings": {
                setting: value for setting, value in vars(args).items()
                if setting not in ("base_url", "label", "suite") and value is not None
            },
        }
        if raw and raw.is_file():
            evidence.update(analyze_raw(raw, args.suite))
        acceptance_failed = False
        if args.suite == "journey" and summary.is_file():
            outcome = json.loads(summary.read_text(encoding="utf-8"))["result"]
            evidence["completion_target_met"] = outcome["completionTargetMet"]
            acceptance_failed = not outcome["completionTargetMet"]
        with analysis.open("x", encoding="utf-8") as report:
            json.dump(evidence, report, indent=2)
            report.write("\n")
        print(f"Hasil k6 {result}. Analisis {analysis}")
        return result or (3 if acceptance_failed else 0)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
