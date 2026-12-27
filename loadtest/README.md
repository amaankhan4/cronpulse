# Load tests (Phase 5, k6)

k6 scenarios for the CronPulse API and heartbeat ingest path, plus the seeding and
orchestration helpers. Results and analysis are in
[`docs/load-testing.md`](../docs/load-testing.md).

## Prerequisites

- The Compose stack is running (`docker compose up -d`).
- Docker is available; k6 runs from the `grafana/k6` image (no local install).
- Python 3.12+ for `seed.py` / `summarize.py`.
- Windows: run the PowerShell script with `pwsh`/Windows PowerShell. On Linux/macOS
  run the equivalent commands from the report by hand or adapt `run.ps1`.

## 1. Seed data

```powershell
python loadtest/seed.py --out loadtest/data.json
```

Creates 4 users × 100 monitors (the default per-user cap) plus 4 users for the
write scenario, and writes `data.json` with heartbeat URLs and session cookies.
`data.json` and `results/` are gitignored; re-seed to start fresh.

## 2. Run a scenario

```powershell
pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 20 -Duration 60s
pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 40 -Duration 60s -LoadMode
pwsh loadtest/run.ps1 -Scenario reads -Rate 20 -Duration 60s
pwsh loadtest/run.ps1 -Scenario writes -Rate 10 -Duration 60s
```

- `-Rate` is k6 iterations per second (`constant-arrival-rate`).
- `-LoadMode` raises only the heartbeat per-IP token bucket on the api service for
  the duration of the run (within the configured validation bounds) and restores
  the normal configuration afterwards. Use it to measure capacity; omit it to
  observe the limiter itself.
- Each run writes `<stamp>-<scenario>-summary.json`, `-metrics.txt`, and
  `-container-logs.txt` under `loadtest/results/`.

## 3. Summarize samples

```powershell
python loadtest/summarize.py loadtest/results/<stamp>-<scenario>-metrics.txt
```

Prints container CPU and DB pool min/avg/max plus the last backlog/detection-lag
gauges.

## Notes

- k6 runs in a container on the same host, so it competes with the API for CPU.
- Heartbeat URLs in `data.json` are rewritten to `host.docker.internal` so the k6
  container can reach the dev edge; change `--k6-base-url` if your setup differs.
- Monitor creation serializes per user on the user row; `writes.js` spreads across
  the seeded write users on purpose.
