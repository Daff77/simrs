# Bab 4 — Load Test 1–500 Virtual Users

The K6 scenario is in [`scripts/load-test-500vu.js`](../scripts/load-test-500vu.js). It runs through the Docker API Gateway and tests the web home page, read endpoints for five services, and a unique patient write on every tenth iteration. The write data persists in PostgreSQL; use a test environment and avoid running repeated tests against production data.

The ramping-VU scenario starts with 1 VU and ramps to 50 over 15 seconds, 200 over 20 seconds, 500 over 30 seconds, then 0 over 10 seconds. Thresholds are p95 request duration under 500 ms, failed requests under 1%, checks above 99%, and a maximum of at least 500 VUs.

Run these commands manually in PowerShell from the project root. With the Compose project name `simrs`, the frontend network is `simrs_frontend-net`; confirm its name with `docker network ls` if `COMPOSE_PROJECT_NAME` is set differently.

## Baseline: one patient replica

```powershell
docker compose up -d --scale service-pasien=1
docker compose ps
docker run --rm -i --network simrs_frontend-net -v "${PWD}\scripts\load-test-500vu.js:/scripts/load-test-500vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/load-test-500vu.js
```

## Scale-out: three patient replicas

```powershell
docker compose up -d --scale service-pasien=3
docker compose ps service-pasien
docker run --rm -i --network simrs_frontend-net -v "${PWD}\scripts\load-test-500vu.js:/scripts/load-test-500vu.js:ro" -e BASE_URL=http://nginx-gateway:80 grafana/k6 run /scripts/load-test-500vu.js
```

The script records backend responses in the `served_by_requests` metric, labeled by service and `X-Served-By` hostname. Compare these label counts between the baseline and scale-out runs. The `X-Served-By` header identifies the responding backend container; this alone does not guarantee perfectly even distribution.

## Reading the summary

- `http_req_duration`: request latency; compare `p(95)` with the 500 ms SLA threshold.
- `http_reqs`: total HTTP requests and its rate (requests per second); the script sends multiple reads per iteration, plus periodic writes.
- `http_req_failed`: fraction of failed HTTP requests; the target is below 1%.
- `vus_max`: peak active VUs; the scenario should reach at least 500. K6 exposes this gauge using the `value` threshold aggregation.
- Threshold result: `✓` means the threshold passed; `✗` means the run did not meet that SLA.

Save the complete terminal output for each run and record the scale, threshold results, request rate, latency percentiles, errors, and `served_by_requests` counts in the practical report. Restore the normal scale afterward:

```powershell
docker compose up -d --scale service-pasien=1
docker compose ps
```
