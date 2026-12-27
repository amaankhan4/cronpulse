# CronPulse - Project Summary (Resume Reference)

> Background-job reliability monitor: customers send heartbeats from their own cron
> jobs; CronPulse detects missed deadlines, records history, and sends email alerts.
> CronPulse never executes or schedules customer workloads.
>
> Repository: <https://github.com/amaankhan4/cronpulse>
> Timeline: Phase 1 (M0-M7) plus Phase 5 load testing, December 2026.
> This document collects the project details and the actual test-run evidence. Every
> number below was measured; nothing is projected.

## At a glance

| Item | Detail |
|---|---|
| What it is | Multi-tenant heartbeat monitoring SaaS for cron jobs and background workers |
| Backend | Python 3.14, FastAPI, SQLAlchemy 2 (async), psycopg 3, Alembic, Pydantic v2 |
| Frontend | React 19 + TypeScript + Vite, hand-written responsive CSS (no UI/state libraries) |
| Database | PostgreSQL 17 (the only stateful service; no Redis/Celery/Kafka) |
| Infra | Docker Compose (dev + production), Caddy (automatic HTTPS), GitHub Actions CI |
| Observability | Internal Prometheus metrics (stdlib-only registry), structured JSON logs |
| Scale of work | 8 milestones, 111 backend Python files, 244 backend tests, 32 frontend tests |
| Head migration | `0007_password_reset` |

## Resume-ready bullets

- Built CronPulse, a production-minded background-job reliability monitor
  (FastAPI + PostgreSQL 17 + React/TypeScript), covering auth, monitor lifecycle,
  idempotent heartbeat ingestion, a detection worker, transactional email alerts,
  a dashboard, and single-host production deployment with automatic HTTPS.
- Designed a heartbeat ingest path with SHA-256-hashed capability tokens, per-token and
  per-IP bounded LRU token-bucket rate limiting, and monitor-row locking for idempotent
  signals; sustained ~60 req/s at p95 47 ms with zero errors on a laptop reference host,
  and identified the ~83 req/s saturation point (DB pool exhaustion) with
  recommendations for scaling.
- Implemented password reset end to end: 256-bit single-use tokens stored as SHA-256
  hashes, generic non-enumerating responses, per-email/IP throttling, session revocation,
  and reset email through a transactional outbox with body scrubbing and log redaction.
- Enforced a race-safe per-user monitor cap (default 100) with a row-locked creation
  transaction, proven by concurrent-creation integration tests.
- Delivered a transactional notification outbox with retries/backoff, stale-lock
  recovery, dedupe keys, escaped email templates, and SMTP/console transports.
- Hardened a single-host deployment: standalone production Compose with required
  secrets and no public DB/metrics ports, Caddy automatic HTTPS/HSTS, internal
  Prometheus metrics, graceful shutdown, and backup/restore scripts with a rehearsed
  restore.
- Kept quality gates green: Ruff lint/format, 244 backend tests on PostgreSQL, 32
  frontend tests, production builds, Alembic drift check, and Compose/Caddy validation
  in GitHub Actions.

## Features by milestone

| Milestone | Delivered |
|---|---|
| M0 | FastAPI app factory, settings, PostgreSQL async engine with timeouts, Alembic baseline, error envelope, JSON logging, 64 KiB body cap, security headers |
| M1 | Auth and tenancy: Argon2id passwords, opaque 256-bit sessions (SHA-256 at rest), signed double-submit CSRF, Origin/Referer validation, Postgres-backed race-safe throttling, trusted-proxy parsing |
| M2 | Monitor CRUD/lifecycle, tenant-scoped repository with row locks, cursor pagination, one-time heartbeat URLs, secret hashing |
| M3 | Idempotent start/success/fail heartbeat ingestion, execution and incident history, 7-day stats, optional IPv4/IPv6 source-CIDR allowlists |
| M4 | Polling detection worker (`FOR UPDATE SKIP LOCKED`), missed/failure/recovery incidents, one open incident per monitor (partial unique index), cooldown policy, graceful shutdown |
| M5 | Transactional notifications outbox, email templates (plain text + escaped HTML), SMTP and console backends, bounded retries with jitter, stale-lock recovery, notification settings API |
| M6 | Dashboard summary API, React/TypeScript SPA (auth, overview, monitor create/detail/edit, history pagination, lifecycle actions, settings), Caddy edge in Compose |
| M7 | Password reset end to end, monitor cap 100, heartbeat limiter, retention cleanup, Prometheus metrics, graceful shutdown hardening, production Compose + Caddy HTTPS, backup/restore scripts, runbook, threat model |
| Phase 5 | k6 load-test scenarios and a measured performance report (`docs/load-testing.md`) |

## Architecture

```text
Browser SPA --HTTPS--> Caddy (SPA + /api proxy, HSTS, body cap, no access logs)
                              |
Customer job --heartbeat--> FastAPI API ------> PostgreSQL 17
                              |  metrics :9100       ^ (state/scheduler/outbox)
                              |  (internal only)     |
                        Worker (detection + outbox + retention) - metrics :9100
                              |
                              +--> SMTP provider
```

- PostgreSQL is the only shared state (deadlines, incidents, outbox, sessions,
  throttling, reset tokens). No Redis/Celery/broker.
- Heartbeat tokens are capability URLs returned once; only SHA-256 hashes are stored.
- Every management query is tenant-scoped by `user_id`; foreign IDs return 404.
- Production is a single-host reference stack: PostgreSQL 17, one-shot migration gate,
  API, worker, Caddy. Only Caddy publishes ports (80/443).

## Test-run details

### Backend (latest local run, `backend/`)

```text
uv run ruff format --check .   ->  111 files already formatted
uv run ruff check .            ->  All checks passed!
uv run pytest -q               ->  244 passed in 87.04s (0:01:27)
uv run alembic current         ->  0007_password_reset (head)
uv run alembic check           ->  No new upgrade operations detected.
```

Earlier identical result: 244 passed in 103.57s. Tests run against real PostgreSQL 17
(no SQLite anywhere). Coverage includes auth/CSRF, tenant isolation across routes,
heartbeat idempotency and rate limiting, monitor cap races, password reset
single-use/expiry/throttling/session revocation/outbox scrubbing, retention cutoffs
and batching, metrics label exclusion, config fail-fast, and backup-related schema
behavior.

### Migrations

- Dev database upgraded `0006_notifications` -> `0007_password_reset`, downgraded and
  re-applied (downgrade deletes reset-email rows, documented as data loss).
- Fresh-volume rehearsal: temporary `postgres:17-alpine` container, `alembic upgrade
  head` applied `0001_baseline` through `0007_password_reset` in order, `alembic check`
  clean, `password_reset_tokens` present.

### Frontend (`frontend/`)

```text
npm run typecheck  ->  tsc --noEmit clean
npm test           ->  10 test files, 32 tests passed
npm run build      ->  dist JS 315.37 kB (94.52 kB gzip), CSS 15.77 kB (4.16 kB gzip)
```

### CI (GitHub Actions, unauthenticated API verified)

Workflow: backend job (Postgres 17 service, Ruff, pytest, `alembic upgrade head` +
`alembic check`), frontend job (typecheck, Vitest, build), docker job (both images,
Compose config for dev + prod, Caddyfile validation).

| Run | Commit | Result |
|---|---|---|
| [50079230457](https://github.com/amaankhan4/cronpulse/actions/runs/50079230457) | `dfc3b7e` (M7 docs) | success - all 3 jobs |
| [50079949482](https://github.com/amaankhan4/cronpulse/actions/runs/50079949482) | `6cf4c58` | success |
| [50092029224](https://github.com/amaankhan4/cronpulse/actions/runs/50092029224) | `d45bd14` (Phase 5) | success - all 3 jobs |

### End-to-end checks (dev Compose stack, real HTTP)

- Registration, SPA deep links (`/`, `/forgot-password`, `/reset-password?token=...`),
  heartbeat burst (31 x 200 then 14 x 429 with `Retry-After` and `no-store`).
- Forgot-password returned identical generic 202 for known and unknown emails.
- Reset email rendered by the worker console transport; reset returned 204, cleared
  cookies, invalidated the existing session (401), rejected the old password, accepted
  the new one, and rejected token replay (400 `invalid_reset_token`).
- API/worker logs contained no reset tokens, emails, or heartbeat tokens.
- Internal metrics contained expected series and no secrets/IDs; port 9100 was
  unreachable from the host; retention smoke deleted an aged execution.

### Production deployment smoke (HTTPS, localhost issuer)

- HTTP -> HTTPS redirect; HSTS `max-age=31536000; includeSubDomains`; nosniff; DENY;
  no-referrer; CSP; no `Server` header.
- `__Host-cronpulse_session` and `__Host-cronpulse_csrf` cookies Secure/HttpOnly
  (session) and SameSite=lax; authenticated API + CSRF write over HTTPS.
- Host ports 5432 and 9100 refused; missing required secrets fail fast.
- Public ACME issuance was not exercised (needs real DNS/host ports).

### Backup/restore rehearsal

- Custom-format `pg_dump` archive with SHA-256 sidecar, archive readability verified.
- Restore without `CONFIRM_RESTORE=yes` refused; restore into scratch DB matched
  source counts and schema `0007_password_reset`; second restore idempotent; tampered
  archive rejected by checksum.

### Load testing (k6 v2.4.0, Phase 5)

Environment: AMD Ryzen 7 260 (8C/16T), 15.3 GiB RAM, Windows 11, Docker Desktop
4.103.0, PostgreSQL 17.12, one API process, pool 10+10.

| Scenario | Rate | p95 | Errors |
|---|---|---|---|
| Heartbeat ingest | 40 it/s (~60 req/s) | 47 ms | 0 |
| Heartbeat ingest | 60 it/s | 5,589 ms | 1,319 x HTTP 500 (pool timeout) |
| Heartbeat ingest | 100 it/s | 6,015 ms | saturated at ~83 req/s |
| Authenticated reads | 80 req/s | 22 ms | 0 |
| Monitor create/delete | 20 req/s | 39 ms | 0 |
| Default heartbeat limiter | 20 it/s offered | 24.9 ms | 719 admitted/min (120 burst + 600 refill), rest 429 |

Findings: single API process is the bottleneck (~83 req/s, ~100 % of one core) while
PostgreSQL stays under 30 % CPU; pool exhaustion surfaces as HTTP 500; worker
detection lag and outbox backlog stayed at zero; correctness invariants (no duplicate
open incidents, no duplicate notification dedupe keys, no unscrubbed reset bodies, no
users over cap) held after all runs.

Full details, caveats, and reproduction commands: [`docs/load-testing.md`](docs/load-testing.md)
and [`loadtest/README.md`](loadtest/README.md).

## Security engineering

- Argon2id passwords; opaque sessions and capability tokens stored only as SHA-256
  hashes; signed CSRF tokens bound to server-side sessions.
- Generic non-enumerating responses for login and password reset; Postgres-backed
  sliding-window throttling keyed by HMAC, not raw email/IP.
- Reset tokens are single-use, 30-60 min TTL, hashed at rest, revoked with all
  sessions on completion; reset email bodies scrubbed on terminal outbox states.
- Metrics on an internal-only port with fixed bounded labels (no IDs, emails, tokens,
  or raw paths); Caddy access logs discarded in production; structured log redaction.
- Documented threat model with 21 threats and mitigations
  ([`docs/threat-model.md`](docs/threat-model.md)) and an operations runbook
  ([`docs/runbook.md`](docs/runbook.md)).

## Honest limitations

- Single-host reference deployment: no HA or zero-downtime restarts.
- Load testing was on one laptop: 500/1,000 req/s tiers and 100K-10M execution
  datasets were not reached; no multi-replica measurements; retention at scale
  unexercised.
- No MFA, email verification, teams/RBAC, or audit log; password reset trusts the
  account's email inbox.
- Heartbeat rate limiting is per API process (LRU-bounded); auth/reset throttling is
  PostgreSQL-backed and shared.
- Metrics are process-local; no Prometheus/Grafana stack is bundled.
- Automatic HTTPS in the smoke test used Caddy's localhost issuer, not public ACME.
- Email delivery is at-least-once (duplicate possible after SMTP acceptance before the
  DB update).
