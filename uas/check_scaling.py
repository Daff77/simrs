"""Verify request distribution and a manual or automatic scale cycle."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
from pathlib import Path
import subprocess
import sys
import threading
import time

from uas import ops
from uas.check_http import Client, fixture_password, local_gateway, require


def distribution(origin, requests=24):
    client = Client(origin)
    result = Counter()
    for _ in range(requests):
        response = client.request("GET", "/api/pasien/health")
        require(response.status == 200 and response.headers.get("X-Served-By"), "Probe distribusi gagal")
        result[response.headers["X-Served-By"]] += 1
    return dict(result)


def counts():
    return Counter(replica["zone"] for replica in ops.probes().values() if replica["domain"] == "pasien")


def manual(origin, proof):
    try:
        proof["before"] = distribution(origin)
        require(len(proof["before"]) == 2, "Jumlah upstream baseline bukan dua")
        ops.scale("pasien", "b", 2)
        proof["expanded"] = distribution(origin)
        proof["limits_expanded"] = [float(ops.resources()[0]), ops.resources()[1]]
        require(len(proof["expanded"]) == 3, "Jumlah upstream setelah scale-out bukan tiga")
    finally:
        if counts()["b"] > 1:
            ops.scale("pasien", "b", 1)
    proof["contracted"] = distribution(origin)
    require(len(proof["contracted"]) == 2, "Jumlah upstream setelah scale-in bukan dua")


def compare(origin, proof):
    client = Client(origin)
    reply = client.request("POST", "/api/auth/login",
                           {"username": "resepsionis", "password": fixture_password()})
    require(reply.status == 200, "Login pembanding gagal")
    headers = {"Cookie": f"simrs_session={client.session_cookie()}"}
    workers, window = 12, 12
    proof.update(workers=workers, nominal_window_s=window, endpoint="/api/pasien?limit=100")

    def run_read_profile():
        deadline = time.monotonic() + window
        began = time.monotonic()

        def workload():
            client = Client(origin)
            latencies, statuses, upstreams = [], Counter(), Counter()
            while time.monotonic() < deadline:
                try:
                    response = client.request("GET", proof["endpoint"], headers=headers)
                    statuses[str(response.status)] += 1
                    if response.status == 200:
                        latencies.append(response.duration_ms)
                        upstreams[response.headers.get("X-Served-By", "unknown")] += 1
                except OSError:
                    statuses["transport_error"] += 1
            return latencies, statuses, upstreams

        combined, outcomes, instances = [], Counter(), Counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for latencies, statuses, upstreams in pool.map(lambda _: workload(), range(workers)):
                combined.extend(latencies)
                outcomes.update(statuses)
                instances.update(upstreams)
        seconds = time.monotonic() - began
        combined.sort()
        require(combined, "Tidak ada pembacaan sukses")
        return {"responses": dict(outcomes), "by_upstream": dict(instances), "seconds": round(seconds, 3),
                "successful_rps": round(len(combined) / seconds, 2),
                "p95_success_ms": combined[ceil(len(combined) * 0.95) - 1]}

    proof["two_replicas"] = run_read_profile()
    try:
        ops.scale("pasien", "b", 2)
        proof["three_replicas"] = run_read_profile()
    finally:
        if counts()["b"] > 1:
            ops.scale("pasien", "b", 1, drain_seconds=8)
    require(len(proof["two_replicas"]["by_upstream"]) == 2, "Baseline tidak mencapai dua upstream")
    require(len(proof["three_replicas"]["by_upstream"]) == 3, "Scale-out tidak mencapai tiga upstream")


def automatic(origin, proof, log):
    auth = Client(origin)
    response = auth.request("POST", "/api/auth/login",
                            {"username": "resepsionis", "password": fixture_password()})
    require(response.status == 200, "Login penguji autoscaler gagal")
    headers = {"Cookie": f"simrs_session={auth.session_cookie()}"}
    stop = threading.Event()
    parameters = ["--interval", "3", "--high-windows", "2", "--low-seconds", "8",
                  "--cooldown", "1", "--high-cpu", "70", "--low-cpu", "60",
                  "--p95", "0.025", "--drain-seconds", "2"]
    proof["test_parameters"] = parameters

    def traffic():
        client = Client(origin)
        outcomes = Counter()
        while not stop.is_set():
            try:
                reply = client.request("GET", "/api/pasien?limit=100", headers=headers)
                outcomes[str(reply.status)] += 1
            except OSError:
                outcomes["transport_error"] += 1
        return outcomes

    with log.open("x", encoding="utf-8") as output:
        controller = subprocess.Popen([sys.executable, "-m", "uas.ops", "watch", *parameters],
                                      cwd=ops.ROOT, stdout=output, stderr=subprocess.STDOUT)
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                requests = [pool.submit(traffic) for _ in range(8)]
                try:
                    ops.wait_until(lambda: sum(counts().values()) == 3 and '"result": "ok"' in log.read_text(),
                                   "autoscale-out", timeout=50)
                finally:
                    stop.set()
                outcomes = Counter()
                for request in requests:
                    outcomes.update(request.result())
                proof["load_responses"] = dict(outcomes)
            proof["expanded"] = distribution(origin)
            require(len(proof["expanded"]) == 3, "Tiga replika belum sama-sama melayani request")
            ops.wait_until(lambda: sum(counts().values()) == 2, "autoscale-in", timeout=75)
            time.sleep(2)
            proof["contracted"] = distribution(origin)
            require(len(proof["contracted"]) == 2, "Jumlah upstream setelah autoscale-in bukan dua")
        finally:
            controller.terminate()
            controller.wait(timeout=10)
            proof["controller"] = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
            for zone, total in counts().items():
                if total > 1:
                    ops.scale("pasien", zone, 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["manual", "auto", "compare"])
    parser.add_argument("--base", default="https://127.0.0.1:8443")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    origin = local_gateway(args.base)
    result = {"mode": args.mode, "status": "lulus"}
    try:
        require(counts() == {"a": 1, "b": 1}, "Uji membutuhkan baseline dua replika Pasien")
        if args.mode == "manual":
            manual(origin, result)
        elif args.mode == "compare":
            compare(origin, result)
        else:
            automatic(origin, result, args.out.with_suffix(".log"))
    except Exception as exc:
        result.update(status="gagal", error=str(exc))
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
    print(json.dumps(result))
    sys.exit(result["status"] != "lulus")
