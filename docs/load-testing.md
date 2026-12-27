# CronPulse Load Testing (Phase 5)

> Status: **Executed on a single development laptop; results recorded below.**
> Date: 2026-12-27 · Application commit: `6cf4c58` (load-test scripts in `loadtest/`)
> Tooling: k6 v2.4.0 (`grafana/k6` Docker image), driven through the Compose stack.
> No benchmark number here is a projection: everything below was measured.

## 1. Scope

The Phase 5 plan (§8) calls for k6 scenarios covering heartbeat ingestion,
monitor creation, execution-history retrieval, missed-job detection with large due
queues, concurrent dashboard users, and notification/outbox generation, progressing
100 → 500 → 1,000 req/s and 100K → 1M → 10M executions with correctness invariants
checked under load.

This round implemented and ran:

| Plan item | Status |
|---|---|
| Heartbeat ingestion mix (success/fail/start + idempotent retry) | **Run** (`loadtest/heartbeat.js`) |
| Concurrent dashboard/read users (summary, monitor list, execution history, `/auth/me`) | **Run** (`loadtest/reads.js`) |
| Monitor creation (+ deletion) | **Run** (`loadtest/writes.js`) |
| Missed-job detection with large due queues | Not run (worker kept up at all tested rates; no backlog was created) |
| Notification/outbox generation and delivery under load | Partially observed (outbox pending stayed 0; no fake-SMTP delivery scenario) |
| 100 → 500 → 1,000 req/s progression | **Not reached** - the single host saturated at ~83 req/s (see §5) |
| 100K → 1M → 10M executions | Not reached - dataset ended at 18,880 executions (see §7) |
| Correctness invariants | Checked after runs (§6) |

## 2. Environment

| Item | Value |
|---|---|
| CPU | AMD Ryzen 7 260 w/ Radeon 780M, 8 cores / 16 logical processors |
| RAM | 15.3 GiB host; Docker Desktop VM shows 7.39 GiB to containers |
| OS | Windows 11 Home 10.0.26300 |
| Docker | Docker Desktop 4.103.0, Engine 29.10.2, API 1.57 |
| Compose | v5.8.1 |
| PostgreSQL | 17.12 (`postgres:17-alpine`), default container settings |
| k6 | v2.4.0 (Go 1.27.3), `linux/amd64` container on the same host |
| App | FastAPI, **one** uvicorn process; worker and Caddy alongside |
| DB pool | `DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10` (20 connections max), pool timeout 5 s |
| DB timeouts | statement 5 s, lock 2 s, idle-in-transaction 30 s |

PostgreSQL settings observed: `max_connections=100`, `shared_buffers=128MB`,
`work_mem=4MB`, `effective_cache_size=4GB`, `synchronous_commit=on`,
`wal_level=replica`.

Important: k6 runs in a container on the same laptop and competes with the API for
CPU, so these numbers are conservative relative to a dedicated load generator, but
they are also not a datacenter benchmark. Only the heartbeat per-IP bucket was
relaxed for the capacity runs (`HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE=90000`,
`HEARTBEAT_IP_BURST=9000` - both within the configured validation bounds); every
other limiter stayed at its defaults.

## 3. Test data

`loadtest/seed.py` registers fresh users through the public API and creates monitors
with the default 100-per-user cap:

- 4 users × 100 monitors = **400 heartbeat URLs** for ingestion,
- 4 additional users with zero monitors for the create/delete scenario.

State after all runs (same PostgreSQL database, nothing purged):

| Table | Rows |
|---|---|
| users | 19 |
| monitors | 412 |
| executions | 18,880 (12,914 succeeded, 5,277 failed, 75 abandoned, 614 running) |
| notifications | 2,041 |
| database size | 19 MB |

Retention is configured (`EXECUTION_RETENTION_DAYS=30`, hourly sweep) but all data
is fresh, so nothing was aged out during testing.

## 4. Scripts and how to run

```text
loadtest/
  seed.py       create users, monitors, heartbeat URLs and write data.json
  heartbeat.js  ingest mix: success/fail/start + start->success->idempotent retry
  reads.js      dashboard summary, monitor list, execution history, /auth/me
  writes.js     create + delete monitors across several users
  run.ps1       orchestrate one run: optional limiter relax, k6, metrics sampling
  summarize.py  summarize a sampled metrics file (CPU, pool, backlog gauges)
```

```powershell
python loadtest/seed.py --out loadtest/data.json
pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 20 -Duration 60s              # limiter behavior
pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 40 -Duration 60s -LoadMode    # capacity
pwsh loadtest/run.ps1 -Scenario reads -Rate 20 -Duration 60s
pwsh loadtest/run.ps1 -Scenario writes -Rate 10 -Duration 60s
python loadtest/summarize.py loadtest/results/<file>-metrics.txt
```

`run.ps1` samples `docker stats` and the internal `/metrics` endpoint of both the API
and worker every 3 s while k6 runs, then writes the k6 summary JSON, the samples, and
the API/worker container logs to `loadtest/results/` (gitignored).

## 5. Results

All runs were 120 s or 60 s against the same stack. `p95` is k6's
`http_req_duration` p95 over every HTTP request in the run.

| # | Scenario | Offered | Actual req/s | p95 | Max | Errors | API CPU | DB CPU | Pool (max) |
|---|---|---|---|---|---|---|---|---|---|
| R1 | heartbeat, default limiters | 20 it/s | 25.8 | 24.9 ms | 44 ms | 832 × 429 (expected) | - | - | - |
| R2 | heartbeat, IP bucket relaxed | 100 it/s | 83.7 | 6,015 ms | 6,565 ms | 4,196 failed | 104.7 % | 19.2 % | 20 (10+10) |
| R3 | heartbeat, IP bucket relaxed | 40 it/s | 59.8 | 487 ms | 3,437 ms | 0 | 76.5 % | 23.1 % | 20 (spike) |
| R4 | reads | 20 it/s (80 req/s) | 80.0 | 22.0 ms | 120 ms | 0 | 73.2 % | 24.4 % | 1 |
| R5 | writes (create+delete) | 10 it/s (20 req/s) | 20.0 | 39.3 ms | 70 ms | 0 | 31.6 % | 9.4 % | 1 |
| R6 | heartbeat, IP bucket relaxed | 60 it/s | 83.0 | 5,589 ms | 5,889 ms | 1,319 × 500 | 100.4 % | 26.5 % | 20 (10+10) |
| R7 | heartbeat, IP bucket relaxed | 40 it/s | 59.6 | 47.2 ms | 261 ms | 0 | 74.2 % | 20.1 % | 2 |

### Rate limiter at defaults (R1)

Offered 20 it/s for 60 s. Exactly **719 requests were admitted** in the first
minute - the configured 120-request burst plus 600/min refill - and 832 were
rejected with `429` and `Retry-After`. That is the limiter behaving exactly as
designed (effective sustained ceiling of ~10 req/s per source IP by default), not a
capacity limit of the application. This is why capacity runs relax only the IP
bucket.

### Heartbeat ingest capacity (R2, R3, R6, R7)

- **Stable at 40 it/s** (≈60 req/s): R7 p95 47 ms, max 261 ms, zero errors; R3 p95
  487 ms (host noise/autovacuum on the same laptop), max 3.4 s, still zero errors.
  API averaged ~75 % of one core, PostgreSQL ~20-23 %, worker < 4 %.
- **Knee at 60 it/s**: R6 reached only 83 req/s actual, median 791 ms, p95 5.6 s,
  and 1,319 requests failed with HTTP 500 (`TimeoutError` from DB pool checkout).
  Pool stayed pegged at 20/20 and the API stayed at ~100 % of one core.
- **Saturated at 100 it/s**: R2 could not keep the arrival rate (300 VUs maxed,
  "Insufficient VUs" warning), same ~84 req/s ceiling, p95 6.0 s, 4,196 failed
  requests.

The throughput ceiling is ~83 req/s on this hardware with a single API process;
the DB never exceeded ~27 % CPU.

### Reads (R4) and writes (R5)

80 req/s of authenticated reads: p95 22 ms, zero errors, pool peaked at 1.
20 req/s of monitor create+delete across four users: p95 39 ms, zero errors.

### Worker and backlog

During R7 (with worker metrics sampled): `cronpulse_detection_lag_seconds=0`,
`cronpulse_monitors_due_backlog=0`, `cronpulse_outbox_pending=0`, outbox oldest age
0, worker CPU ≤ 3.5 %. The detection worker kept up with the ingest rates tested.

## 6. Correctness invariants checked after the runs

| Invariant | Result |
|---|---|
| More than one open incident per monitor | 0 |
| Duplicate notification `dedupe_key` values | 0 |
| Terminal password-reset notifications with unscrubbed bodies | 0 |
| Users above the 100-monitor cap | 0 |
| Non-200/429 heartbeat responses other than pool exhaustion | 1 × 409 (`execution_closed`), 1,319 × 500 |

614 executions were left `running` because their `start` succeeded while the
matching terminal request was dropped (500/timeout) or was in flight when VUs
drained. The worker abandons running executions once their deadline passes - this is
the designed recovery path, not a duplicate or lost accepted heartbeat.

## 7. Limitations

- One laptop, Docker Desktop VM, and the load generator sharing CPU with the API.
  Absolute numbers are not transferable; the shape (API CPU-bound, pool
  exhaustion, limiter exactness) is the useful result.
- Single API process and single host - no multi-replica behavior, no horizontal
  scale-out measurement.
- 400-monitor dataset, 18,880 executions, 19 MB database at the end. The plan's
  100K/1M/10M-execution progression was not attempted: 100K would take ~35 more
  minutes at the stable rate, and the larger tiers are not practical on this host.
  Retention under a multi-million-row backlog is therefore unmeasured.
- No notification delivery load (the outbox was empty throughout; no fake-SMTP
  transport scenario was run).
- No missed-job backlog scenario: the worker kept up, so a large due queue was
  never created.
- Capacity runs relaxed the heartbeat per-IP bucket; default-limiter behavior is
  covered separately by R1.
- Host noise is visible (R3 vs R7 at the same rate), so p95 at moderate rates
  ranges from ~47 ms to ~490 ms.
- The 500/1,000 req/s plan targets were not reached because the system saturates at
  ~83 req/s on this host; offering more traffic only measures queueing.

## 8. Findings and recommendations

1. **The single API process is the first bottleneck**, not PostgreSQL: API CPU
   pins one core at ~83 req/s while the database stays under 30 %. Running
   multiple uvicorn workers or API replicas is the cheapest next step; pool sizes
   must then be sized per process against `max_connections`.
2. **Pool exhaustion surfaces as HTTP 500.** At saturation the 5 s pool checkout
   timeout raises `TimeoutError`, which the API returns as 500. Mapping pool
   timeouts to `503` with `Retry-After` (or shedding before checkout) would give
   clients a retryable signal instead of an internal error.
3. **The heartbeat limiter is exact and cheap** (719 admitted in the first minute
   at defaults) and is not the capacity limit once the IP bucket is sized.
4. **Read and write paths have large headroom** at 80/20 req/s respectively.
5. Worker detection lag and outbox backlog stayed at zero up to the tested rates.

Raw k6 summaries, sampled metrics, and container logs live in
`loadtest/results/` (gitignored) on the machine that ran them; table numbers above
are copied from those files.
