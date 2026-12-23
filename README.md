# CronPulse

CronPulse is a background-job reliability monitor. Customers send heartbeats from jobs
running on their own infrastructure; CronPulse detects missed deadlines, records history,
and sends email alerts. **CronPulse never executes or schedules customer workloads.**

> **Status: M5 email notifications and outbox — delivered for review.** Monitors,
> idempotent heartbeats, execution/incident history, source-CIDR allowlists, the
> PostgreSQL-backed detection worker, and transactional email alerts/recovery with SMTP or
> console delivery, retries, stale-lock recovery, and notification settings are implemented.
> The dashboard (M6) is not implemented yet. See [`docs/phase-1-plan.md`](docs/phase-1-plan.md)
> and [`docs/milestones/m0-foundation.md`](docs/milestones/m0-foundation.md),
> [`docs/milestones/m1-auth.md`](docs/milestones/m1-auth.md),
> [`docs/milestones/m2-monitors.md`](docs/milestones/m2-monitors.md),
> [`docs/milestones/m3-heartbeats.md`](docs/milestones/m3-heartbeats.md),
> [`docs/milestones/m4-worker-incidents.md`](docs/milestones/m4-worker-incidents.md),
> [`docs/milestones/m5-notifications.md`](docs/milestones/m5-notifications.md).

## Planned MVP

- Single-user accounts with secure sessions, CSRF protection, and tenant isolation
- Monitors with interval + grace, pause/resume, rotate, and delete
- Idempotent `start` / `success` / `fail` heartbeat signals
- PostgreSQL-backed missed-deadline detection and transactional email outbox
- Execution and incident history, deduplicated failure/missed/recovery emails
- React + TypeScript dashboard
- Docker Compose, Alembic migrations, structured logs, metrics, health checks, CI
- k6 load tests with recorded hardware and honest results

No Redis, Celery, Kafka, or extra infrastructure is planned without a measured reason.

## Stack

- Python 3.14, FastAPI, Pydantic Settings, SQLAlchemy 2 async, psycopg 3
- Argon2id (`argon2-cffi`), PostgreSQL 17, Alembic
- uv + `uv.lock` for reproducible Python dependencies
- Ruff, pytest, GitHub Actions
- React + TypeScript + Vite (added in a later milestone), Caddy for production serving

## Quick start

Prerequisites:

- Docker Desktop with Compose
- Python 3.14 and [uv](https://docs.astral.sh/uv/) for host-side development/tests
- A terminal restarted after installing Docker Desktop so `docker` is on `PATH`

```powershell
Copy-Item .env.example .env
docker compose up -d --build
```

This starts PostgreSQL, runs Alembic migrations in a one-shot service, and starts both the
API and the detection worker. The development `.env` values are intentionally not production
secrets.

Check the service:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

Interactive API docs are available in development at <http://127.0.0.1:8000/docs>.
API docs are disabled in production; configuration tests cover this.

### Try the auth and monitor flow

Register (the password must be at least 12 characters):

```powershell
$register = Invoke-WebRequest -Uri http://127.0.0.1:8000/api/v1/auth/register `
  -Method Post -ContentType 'application/json' `
  -Body '{"email":"owner@example.com","password":"correct horse battery staple"}' `
  -SessionVariable session -UseBasicParsing
$csrf = ($session.Cookies.GetCookies('http://127.0.0.1:8000') |
  Where-Object Name -eq 'cronpulse_csrf').Value

Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/auth/me -WebSession $session

# The heartbeat_url is returned only once here (and on rotate-heartbeat).
$monitor = Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/monitors `
  -Method Post -ContentType 'application/json' `
  -Body '{"name":"Nightly backup","interval_seconds":3600,"grace_seconds":300}' `
  -WebSession $session -Headers @{ 'X-CSRF-Token' = $csrf }
$monitor.heartbeat_url

Invoke-WebRequest -Uri http://127.0.0.1:8000/api/v1/auth/logout -Method Post `
  -WebSession $session -Headers @{ 'X-CSRF-Token' = $csrf } -UseBasicParsing
```

Unsafe authenticated routes require both the signed CSRF cookie and a matching
`X-CSRF-Token` header. Login and registration are CSRF-exempt but validate `Origin`/`Referer`
when present. Production cookies use the `__Host-` prefix and `Secure`.

Monitors store only a SHA-256 hash of the heartbeat token; the full URL is shown once at
create/rotate with `Cache-Control: no-store` and is never returned by list or detail routes.
Send signals to the returned `heartbeat_url`:

```powershell
# Optional JSON body: execution_id for start; execution_id/duration_ms for success;
# execution_id/duration_ms/message for fail.
Invoke-RestMethod -Uri "$($monitor.heartbeat_url)/success" -Method Post `
  -ContentType 'application/json' -Body '{"duration_ms":1234}'

# Execution history and incident history (both cursor-paginated)
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/monitors/$($monitor.id)/executions" `
  -WebSession $session
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/monitors/$($monitor.id)/incidents" `
  -WebSession $session
```

`start` records a running execution without extending the deadline. `success` resets the
deadline and recovers an open incident; `fail` marks the monitor failed and opens a failure
incident. The worker marks overdue monitors `late` after interval + grace, abandons running
executions, and opens one missed incident per outage. Eligible failure, missed, and recovery
emails are written to the transactional outbox in the same transaction and delivered by the
worker. The development default `EMAIL_BACKEND=console` prints rendered emails in
`docker compose logs worker`; production requires SMTP over TLS and refuses to start with the
console backend.

Inspect or update alert settings (bulk or per monitor):

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/settings/notifications `
  -WebSession $session
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/settings/notifications `
  -Method Patch -ContentType 'application/json' `
  -Body '{"alerts_enabled":false}' `
  -WebSession $session -Headers @{ 'X-CSRF-Token' = $csrf }
```

Stop the stack:

```powershell
docker compose down
```

Delete the local database volume only when you intend to reset it:

```powershell
docker compose down -v
```

## Local backend development

Start only PostgreSQL:

```powershell
docker compose up -d db
```

Then, from `backend/`:

```powershell
uv sync --frozen
uv run alembic upgrade head
uv run python -m app
```

Run backend checks:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

The test suite uses a dedicated `cronpulse_test` database. On a fresh Compose volume it is
created by `deploy/postgres/init/01-create-test-database.sql`; CI creates its own. Tests use
real PostgreSQL, never SQLite, because correctness relies on row locks and PostgreSQL
constraints. Tests are not skipped when the database is unavailable; setup fails with a
diagnostic instead. Integration tests truncate the test tables between cases.

Useful commands:

```powershell
# Create a migration after adding/changing SQLAlchemy models
uv run alembic revision --autogenerate -m "describe change"

# Inspect the current database revision / check for schema drift
uv run alembic current
uv run alembic check

# Run the detection worker on the host (requires PostgreSQL and migrations)
uv run python -m app.worker

# Stream API or worker logs
docker compose logs -f api
docker compose logs -f worker
```

## Configuration

All runtime configuration comes from environment variables. See `.env.example`.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `development`, `test`, or `production` |
| `APP_SECRET_KEY` | At least 32 characters; required, never committed |
| `APP_BASE_URL` | Public base URL; used for Origin validation, one-time heartbeat URLs, and later alert links |
| `DATABASE_URL` | `postgresql+psycopg://...` connection URL |
| `TEST_DATABASE_URL` | Dedicated test database (tests only) |
| `LOG_LEVEL` | Structured log threshold |
| `SESSION_TTL_DAYS` | Absolute session lifetime (default 14) |
| `SESSION_COOKIE_SECURE` | Cookie Secure flag; forced on in production |
| `MAX_REQUEST_BODY_BYTES` | Request cap (default 64 KiB) |
| `AUTH_RATE_WINDOW_SECONDS` | Auth throttling window (default 900) |
| `LOGIN_EMAIL_RATE_LIMIT` | Failed login attempts per email/window (default 5) |
| `LOGIN_IP_RATE_LIMIT` | Failed login attempts per client IP/window (default 20) |
| `REGISTER_IP_RATE_LIMIT` | Registration attempts per client IP/window (default 10) |
| `TRUSTED_PROXY_CIDRS` | Comma-separated proxy CIDRs allowed to supply `X-Forwarded-For` |
| `ALERT_COOLDOWN_SECONDS` | Suppress a new alert if one was enqueued within this window (default 300; `0` disables) |
| `WORKER_POLL_INTERVAL_SECONDS` | Due-deadline poll interval (default 5; allowed 1–60) |
| `WORKER_BATCH_SIZE` | Maximum due monitors claimed per sweep (default 500; max 500) |
| `EMAIL_BACKEND` | `console` (development default) or `smtp` (required in production) |
| `SMTP_HOST` / `SMTP_PORT` | SMTP server (port default 587) |
| `SMTP_SECURITY` | `starttls` (default), `ssl`, or `none`; production rejects `none` |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | Optional SMTP auth; must be set together |
| `SMTP_FROM_EMAIL` | Validated sender address; required for SMTP and production |
| `SMTP_TIMEOUT_SECONDS` | Bounded SMTP connect/read timeout (default 10; 1–60) |
| `NOTIFICATION_MAX_ATTEMPTS` | Total delivery attempts before `failed` (default 5; 1–10) |
| `NOTIFICATION_STALE_LOCK_SECONDS` | Reclaim stale `sending` locks after this timeout (default 300) |
| `NOTIFICATION_RETENTION_DAYS` | Prune terminal notification rows after this age (default 30) |
| `OUTBOX_POLL_INTERVAL_SECONDS` / `OUTBOX_BATCH_SIZE` | Outbox polling interval (default 5; 1–60) and claim batch size (default 20; max 100) |
| `POSTGRES_*` | Local Compose database credentials |
| `DB_*` | Pool/timeout settings with safe defaults |

Production startup is fail-fast: missing/short secrets, an insecure cookie override, a
non-psycopg database URL, a non-HTTPS base URL, the console email backend, unencrypted SMTP,
or missing SMTP host/from address are rejected. Do not copy development credentials or
defaults into production.

## Architecture

```text
Browser SPA (M6) ──HTTPS──► Caddy (TLS/static/proxy, M7)
                                  │ /api/*
                                  ▼
Customer job ──heartbeat──► FastAPI API ─────────► PostgreSQL
                                                    ▲ (state/scheduler/outbox)
                                                    │
                                           Worker process (detection + outbox)
```

Current capabilities:

- FastAPI app factory with explicit settings injection for tests
- PostgreSQL async engine with pool, connect, statement, lock, and idle-transaction timeouts
- Alembic migrations through `0006_notifications`; readiness verifies the schema is at the
  migration head
- Signup/login/logout/current-user API with Argon2id password hashes
- Opaque 256-bit session cookies; only SHA-256 token hashes stored
- Signed double-submit CSRF tokens bound to the server-side session
- Postgres-backed, race-safe login and registration throttling with `Retry-After`
- Optional trusted-proxy parsing; `X-Forwarded-For` is ignored by default
- Monitor CRUD/lifecycle with a tenant-scoped repository, row locks, validation, and cursor
  pagination
- One-time heartbeat URLs with SHA-256 at-rest hashes and immediate rotation
- Idempotent `start`/`success`/`fail` ingestion with monitor-row locking, strict validation,
  duration/failure-message handling, and optional normalized IPv4/IPv6 source-CIDR allowlists
- Cursor-paginated execution and incident history plus grouped seven-day stats
- Separate polling worker with `FOR UPDATE SKIP LOCKED` due sweeps, graceful shutdown,
  running-execution abandonment, one open incident per monitor (DB partial unique index),
  cooldown-aware alert decisions, recovery/pause resolution, and missed-incident stats
- Transactional notifications outbox with unique incident alert/recovery dedupe keys,
  escaped plain-text/HTML templates, sanitized subjects, SMTP plus dev console transports,
  bounded retries with jitter, permanent/transient error classification, stale `sending` lock
  recovery, pause cancellation, delete cascade, 30-day terminal-row pruning, and a
  tenant-scoped notification settings API
- 64 KiB body cap, security headers, strict error envelope, and no-store responses
- Structured JSON logs with request IDs, route templates, and email/hash/token redaction
- Non-root backend image, Compose dev stack (`db`, `migrate`, `api`, `worker`), and CI workflow

## Repository layout

```text
backend/
  app/api/          HTTP routers and auth dependencies
  app/core/         settings, errors, security, logging, middleware, platform helpers
  app/db/           SQLAlchemy engine/session/Base and models
  app/repositories/ tenant-scoped persistence
  app/schemas/      request/response models
  app/services/     auth, rate-limit, monitor, heartbeat, incident, notification, email, stats, cursor logic
  app/worker/       polling runner, due-deadline detector, and outbox dispatcher
  migrations/       Alembic
  tests/            real-PostgreSQL integration and unit tests
deploy/postgres/    local test-database bootstrap
docs/               plan and milestone records
.github/workflows/  CI
docker-compose.yml  local development stack
```

## Security notes for local development

- `.env` is gitignored; `.env.example` contains development-only values.
- The API container runs as a non-root user.
- Session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` in production. The CSRF cookie
  is intentionally readable by the SPA and is never accepted without the matching header.
- Access logs use route templates; emails, Argon2 hashes, heartbeat tokens, and CSRF tokens
  are redacted from formatted logs and exception text.
- Monitors store only a SHA-256 heartbeat token hash; the full URL appears once on create or
  rotate with `Cache-Control: no-store`. Every monitor query is scoped by `user_id`, and
  foreign IDs return `404 monitor_not_found`.
- Throttling stores HMAC-SHA256 keys, not raw email addresses or IPs.
- `X-Forwarded-For` is ignored unless the direct peer is in `TRUSTED_PROXY_CIDRS`. Keep that
  list limited to the actual reverse proxy.
- Error responses hide internal exceptions and omit raw validation input.
- Notification recipients are always the account email; rendered notification content never
  contains heartbeat URLs/tokens, subjects reject CR/LF, and HTML bodies are escaped.
- The development console backend prints full email previews (including recipient and body)
  to the worker's stdout; it is rejected in production, where SMTP over TLS is required.
  Outbox `last_error` values and JSON logs redact emails and secrets.
- PostgreSQL port `5432` is published for host-side development. Do not expose it publicly.

Known current limitations:

- No email verification, password reset, or MFA (per the approved plan).
- The React dashboard arrives in M6; only the API is available in this milestone.
- No per-user monitor cap yet; the proposed default of 100 still needs confirmation.
- No Caddy/production Compose yet; TLS and edge limits arrive in M7.
- Heartbeat rate limiting and Prometheus metrics arrive in M7.
- The worker prunes terminal notification rows after 30 days; expired sessions, untouched
  rate-limit rows, and 30-day execution retention cleanup are not yet swept and remain M7
  work.
- SMTP delivery is at-least-once: a crash after SMTP acceptance but before marking a row
  `sent` can cause a duplicate email after stale-lock recovery (deduplicated incidents and
  unique dedupe keys prevent duplicate outbox rows, not duplicate SMTP deliveries).
- Login throttling can temporarily block an account under a deliberate attack; this is the
  accepted trade-off for brute-force resistance.

## Roadmap

M0 foundation → M1 auth and tenancy → M2 monitors and secrets → M3 heartbeats and history
(+ optional source-CIDR allowlist) → M4 worker, detection, and incidents →
**M5 email notifications and outbox (delivered)** → M6 dashboard → M7 hardening and
deployment docs → Phase 5 measured k6 load tests. Each milestone stops for review.
