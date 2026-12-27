# CronPulse

CronPulse is a background-job reliability monitor. Customers send heartbeats from jobs
running on their own infrastructure; CronPulse detects missed deadlines, records history,
and sends email alerts. **CronPulse never executes or schedules customer workloads.**

> **Status: M7 production hardening — delivered for review.** Monitors, idempotent
> heartbeats, execution/incident history, source-CIDR allowlists, the PostgreSQL-backed
> detection worker, transactional email alerts/recovery with SMTP or console delivery,
> retries, stale-lock recovery, notification settings, the responsive React dashboard
> served through Caddy in Compose, password reset (forgot/reset screens + outbox email),
> the per-user monitor cap (default 100), bounded heartbeat rate limiting, batched
> retention cleanup, internal Prometheus metrics, graceful shutdown hardening, production
> Compose + Caddy HTTPS, backup/restore scripts, runbook, and threat-model review are
> implemented. Phase 5 k6 load testing was executed on a development laptop; the measured
> report is in [`docs/load-testing.md`](docs/load-testing.md). See
> [`docs/phase-1-plan.md`](docs/phase-1-plan.md),
> [`docs/threat-model.md`](docs/threat-model.md), [`docs/runbook.md`](docs/runbook.md),
> and the milestone records:
> [`m0-foundation.md`](docs/milestones/m0-foundation.md),
> [`m1-auth.md`](docs/milestones/m1-auth.md),
> [`m2-monitors.md`](docs/milestones/m2-monitors.md),
> [`m3-heartbeats.md`](docs/milestones/m3-heartbeats.md),
> [`m4-worker-incidents.md`](docs/milestones/m4-worker-incidents.md),
> [`m5-notifications.md`](docs/milestones/m5-notifications.md),
> [`m6-dashboard.md`](docs/milestones/m6-dashboard.md),
> [`m7-hardening.md`](docs/milestones/m7-hardening.md).

## MVP scope

- Single-user accounts with secure sessions, CSRF protection, password reset, a
  race-safe per-user monitor cap (default 100), and tenant isolation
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
- React 19 + TypeScript + Vite + React Router 7, Vitest + Testing Library for the dashboard
- Caddy 2 serving the SPA and proxying the API (bundled development edge in Compose)

## Quick start

Prerequisites:

- Docker Desktop with Compose
- Python 3.14 and [uv](https://docs.astral.sh/uv/) for host-side development/tests
- A terminal restarted after installing Docker Desktop so `docker` is on `PATH`

```powershell
Copy-Item .env.example .env
docker compose up -d --build
```

This starts PostgreSQL, runs Alembic migrations in a one-shot service, starts the API and
detection worker, and builds/serves the dashboard through Caddy on port 8000. The API is not
published directly; all browser and API traffic goes through the `web` service. The
development `.env` values are intentionally not production secrets.

Open <http://localhost:8000> to register and use the dashboard. Check the services:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

Interactive API docs are available in development at <http://127.0.0.1:8000/docs>.
API docs are disabled in production; configuration tests cover this.

The dashboard provides signup/login/logout, a **Forgot password?** flow and reset screen
(reset links are single-use, expire after 45 minutes by default, and sign out existing
sessions), an overview with status counts, active incidents, monitor cards, and recent
executions, monitor creation with the one-time heartbeat URL reveal, detail/edit with
execution and incident history pagination, pause/resume/rotate/delete, and notification
settings with per-monitor and bulk alert toggles. Accounts can create up to 100 monitors
by default. Summary data and monitor detail poll every 20 seconds while the tab is
visible; note that a source-CIDR allowlist is defense-in-depth and dynamic IPs or shared
NAT/proxies can cause rejections. In development, password-reset emails are rendered to
the worker log by the console email backend.

### Try the API flow (PowerShell)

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

## Production deployment (single host)

`docker-compose.prod.yml` is a standalone single-host production reference stack (project
name `cronpulse-prod`). It runs PostgreSQL 17, a one-shot migration gate, the API, the
worker, and Caddy with automatic HTTPS for `CRONPULSE_DOMAIN` (ACME); only Caddy publishes
host ports (`80/tcp`, `443/tcp`, optional `443/udp`). PostgreSQL (`5432`), the API (`8000`),
and the internal metrics port (`9100`) are never published.

1. Point a DNS A/AAAA record for your domain at the host and allow inbound TCP 80/443
   (and optionally UDP 443).
2. Create `.env.production` next to the Compose file with required values
   (`APP_SECRET_KEY`, `APP_BASE_URL=https://...`, `CRONPULSE_DOMAIN`, `POSTGRES_PASSWORD`,
   `SMTP_HOST`, `SMTP_FROM_EMAIL`, plus `SMTP_USERNAME`/`SMTP_PASSWORD` if your relay uses
   auth). Compose refuses to start if required values are missing; production settings
   also reject console email, non-TLS SMTP, insecure cookies, or a non-HTTPS base URL.
3. Build and start, then verify readiness:

```powershell
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build
docker compose -f docker-compose.prod.yml --env-file .env.production ps
Invoke-RestMethod https://monitor.example.com/health/ready
```

Production Caddy (`frontend/Caddyfile.prod`) sets HSTS and security headers, caps request
bodies at 64 KiB, applies proxy timeouts, and explicitly discards access logs so reset
tokens and heartbeat URLs never reach proxy logs. `api` and `worker` expose Prometheus
metrics on the internal `9100` port for scrapers attached to the Compose network only.
Backups and restores use the included scripts (`defaults to docker-compose.prod.yml`):

```bash
COMPOSE_ENV_FILE=.env.production deploy/backup.sh backups
COMPOSE_ENV_FILE=.env.production deploy/restore.sh backups/cronpulse-<timestamp>.dump cronpulse_restore_check
```

See [`docs/runbook.md`](docs/runbook.md) for deployment, migrations and downgrade
warnings (including the `0007_password_reset` data-loss note), fresh-volume rehearsal,
metrics scraping, graceful shutdown, retention, backup/restore rehearsal details, secret
rotation, and incident checklists. The security review lives in
[`docs/threat-model.md`](docs/threat-model.md).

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

# Stream API, worker, or web edge logs
docker compose logs -f api
docker compose logs -f worker
docker compose logs -f web
```

## Local frontend development

With the backend running on the host and `db` started (`docker compose up -d db`), stop the
Compose `api`/`web` services so port 8000 is free. Start the API with the Vite origin as the
public base URL so login/registration Origin validation and generated heartbeat URLs match
the dev server:

```powershell
# From backend/, with PostgreSQL on localhost:5432
$env:APP_BASE_URL = "http://localhost:5173"
uv run python -m app
```

Then, in another terminal from `frontend/`:

```powershell
npm ci
npm run dev
```

Open <http://localhost:5173>; Vite proxies `/api` and `/health` to `http://localhost:8000`.
Run frontend checks with:

```powershell
npm run typecheck
npm test
npm run build
```

## Configuration

All runtime configuration comes from environment variables. See `.env.example`.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `development`, `test`, or `production` |
| `APP_SECRET_KEY` | At least 32 characters; required, never committed |
| `APP_BASE_URL` | Public base URL; used for Origin validation, one-time heartbeat URLs, and password-reset links |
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
| `MAX_MONITORS_PER_USER` | Race-safe per-user monitor cap (default 100; 1–10,000) |
| `PASSWORD_RESET_TTL_MINUTES` | Reset link lifetime (default 45; 30–60) |
| `FORGOT_PASSWORD_EMAIL_RATE_LIMIT` | Forgot-password requests per email/window (default 3) |
| `FORGOT_PASSWORD_IP_RATE_LIMIT` | Forgot-password requests per client IP/window (default 10) |
| `RESET_PASSWORD_IP_RATE_LIMIT` | Reset submissions per client IP/window (default 10) |
| `HEARTBEAT_TOKEN_RATE_LIMIT_PER_MINUTE` / `HEARTBEAT_TOKEN_BURST` | Per-token bucket refill (default 120/min) and burst (default 30) in each API process |
| `HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE` / `HEARTBEAT_IP_BURST` | Per-IP bucket refill (default 600/min) and burst (default 120) in each API process |
| `HEARTBEAT_RATE_LIMIT_MAX_KEYS` | LRU bound per heartbeat limiter map (default 10,000; min 100) |
| `TRUSTED_PROXY_CIDRS` | Comma-separated proxy CIDRs allowed to supply `X-Forwarded-For`; Compose defaults to the pinned `172.29.0.0/24` web subnet |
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
| `EXECUTION_RETENTION_DAYS` | Delete executions older than this many days (default 30; 1–365) |
| `RETENTION_INTERVAL_SECONDS` | Retention worker cadence (default 3600; 10–86,400) |
| `METRICS_ENABLED` | Enable the internal Prometheus metrics listener (default `true`) |
| `METRICS_HOST` / `METRICS_PORT` | Internal bind address/port (default `0.0.0.0:9100`; never publish) |
| `GRACEFUL_SHUTDOWN_SECONDS` | API graceful-drain timeout on SIGTERM/SIGINT (default 20; 1–120) |
| `POSTGRES_*` | Local Compose database credentials |
| `DB_*` | Pool/timeout settings with safe defaults |
| `CRONPULSE_DOMAIN` | Production Compose only: public hostname Caddy obtains certificates for |

Production startup is fail-fast: missing/short secrets, an insecure cookie override, a
non-psycopg database URL, a non-HTTPS base URL, the console email backend, unencrypted SMTP,
or missing SMTP host/from address are rejected. Do not copy development credentials or
defaults into production. Production Compose additionally requires the production-only
secrets at Compose interpolation time.

## Architecture

```text
Browser SPA ──HTTP(S)──► Caddy (SPA + /api proxy; dev HTTP edge in Compose,
                         production automatic-HTTPS/HSTS edge in docker-compose.prod.yml)
                                  │ /api/*
                                  ▼
Customer job ──heartbeat──► FastAPI API ─────────► PostgreSQL 17
                               │  metrics :9100        ▲ (state/scheduler/outbox)
                               │  (internal only)      │
                         Worker process (detection + outbox + retention) — metrics :9100
```

Current capabilities:

- FastAPI app factory with explicit settings injection for tests
- PostgreSQL async engine with pool, connect, statement, lock, and idle-transaction timeouts
- Alembic migrations through `0007_password_reset` (password reset tokens, reset-email
  outbox targets, rate-limit retention index); readiness verifies the schema is at the
  migration head
- Signup/login/logout/current-user API with Argon2id password hashes, plus forgot/reset
  password endpoints using single-use SHA-256-hashed `cp_pw_` tokens (default 45-minute
  TTL), generic non-enumerating 202 responses, Postgres-backed per-email/per-IP throttling,
  full session revocation, and reset emails queued through the transactional outbox with
  body scrubbing on terminal states and logs/templates redacting tokens and emails
- Opaque 256-bit session cookies; only SHA-256 token hashes stored
- Signed double-submit CSRF tokens bound to the server-side session
- Postgres-backed, race-safe login/registration/forgot/reset throttling with `Retry-After`
- Optional trusted-proxy parsing; `X-Forwarded-For` is ignored by default
- Monitor CRUD/lifecycle with a tenant-scoped repository, row locks, validation, cursor
  pagination, and a race-safe per-user cap (default 100; `409 monitor_limit_reached`)
- One-time heartbeat URLs with SHA-256 at-rest hashes and immediate rotation
- Idempotent `start`/`success`/`fail` ingestion with monitor-row locking, strict validation,
  duration/failure-message handling, optional normalized IPv4/IPv6 source-CIDR allowlists,
  and bounded LRU token-bucket rate limiting per heartbeat token and per client IP
  (`429 rate_limited` with `Retry-After`)
- Cursor-paginated execution and incident history plus grouped seven-day stats
- Separate polling worker with `FOR UPDATE SKIP LOCKED` due sweeps, graceful shutdown,
  running-execution abandonment, one open incident per monitor (DB partial unique index),
  cooldown-aware alert decisions, recovery/pause resolution, missed-incident stats, batched
  retention cleanup (executions past `EXECUTION_RETENTION_DAYS`, expired sessions,
  rate-limit events older than 24h, expired/stale reset tokens), and terminal-notification
  pruning
- Transactional notifications outbox with unique incident alert/recovery/reset dedupe keys,
  escaped plain-text/HTML templates, sanitized subjects, SMTP plus dev console transports,
  bounded retries with jitter, permanent/transient error classification, stale `sending` lock
  recovery, pause cancellation, delete cascade, 30-day terminal-row pruning, and a
  tenant-scoped notification settings API
- Tenant-scoped dashboard summary API (status counts, active incidents, latest 20 executions)
- React + TypeScript dashboard with auth screens (including forgot/reset-password), overview
  polling, one-time heartbeat URL reveal, monitor create/edit/detail, cursor-paginated
  history, lifecycle actions, and notification settings; hand-written responsive CSS and no
  state/UI libraries
- Caddy dev edge plus production edge: the dev `web` service serves the built SPA with deep
  links, security headers, no access logging, and reverse proxy for `/api/*`, `/health/*`,
  and dev documentation paths; `frontend/Caddyfile.prod` adds automatic HTTPS for
  `CRONPULSE_DOMAIN`, HSTS, SPA CSP, 64 KiB body cap, proxy timeouts, discarded access logs,
  and a loopback health responder; non-root frontend container
- Internal Prometheus metrics on `METRICS_HOST:METRICS_PORT` (default `0.0.0.0:9100`) from
  a stdlib-only registry restricted to `GET`/`HEAD /metrics`: HTTP requests/latency by route
  template, heartbeat outcomes, due backlog/detection lag, notification enqueue/delivery,
  outbox pending/oldest age, DB pool states, and retention deletions — with fixed bounded
  labels and no IDs, emails, or tokens
- Graceful shutdown: API flips `/health/ready` to 503 before draining in-flight requests;
  worker stops loops, releases claimed-but-unsent outbox rows, and closes pools; metrics
  servers and DB engines are disposed on exit
- 64 KiB body cap, security headers, strict error envelope, and no-store responses
- Structured JSON logs with request IDs, route templates, and email/hash/token redaction
  (including `cp_pw_` reset tokens)
- Production Compose (`docker-compose.prod.yml`) with required secrets, pinned internal
  network, no public DB/API/metrics ports, healthchecks, log rotation, migration gate, and
  named volumes; `deploy/backup.sh` and `deploy/restore.sh` for verified custom-format
  `pg_dump` backups and transactional restores/rehearsals
- Non-root backend/frontend images, Compose dev stack (`db`, `migrate`, `api`, `worker`,
  `web`), and CI workflow (backend lint/format/tests + Alembic drift check, frontend
  typecheck/tests/build, image builds, Compose config and Caddyfile validation)

## Repository layout

```text
backend/
  app/api/          HTTP routers and auth dependencies
  app/core/         settings, errors, security, logging, middleware, metrics, platform helpers
  app/db/           SQLAlchemy engine/session/Base and models
  app/repositories/ tenant-scoped persistence
  app/schemas/      request/response models
  app/services/     auth, password reset, rate-limit, monitor, heartbeat, heartbeat limiter, incident, notification, dashboard, email, stats logic
  app/worker/       polling runner, due-deadline detector, outbox dispatcher, retention cleanup
  migrations/       Alembic
  tests/            real-PostgreSQL integration and unit tests
frontend/
  src/              pages, components, API client, auth context, polling hook, styles
  src/**/*.test.tsx Vitest + Testing Library tests
  Dockerfile        node build stage + non-root Caddy runtime
  Caddyfile         development SPA serving, proxy routes, security headers
  Caddyfile.prod    production automatic HTTPS, HSTS, limits, loopback health responder
deploy/
  postgres/         local test-database bootstrap
  backup.sh         custom-format pg_dump + checksum script
  restore.sh        verified transactional pg_restore + rehearsal script
docs/               plan, runbook, threat model, and milestone records
.github/workflows/  CI
docker-compose.yml       local development stack (db, migrate, api, worker, web)
docker-compose.prod.yml  standalone production reference stack
```

## Security notes

- `.env` is gitignored; `.env.example` contains development-only values. Production uses
  a separate `.env.production` (also gitignored via `.env.*`) and required Compose
  interpolation so the stack refuses to start without secrets.
- The API and worker containers run as non-root users.
- Session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` in production; production
  uses the `__Host-` prefix (`__Host-cronpulse_session`, `__Host-cronpulse_csrf`). The CSRF
  cookie is intentionally readable by the SPA and is never accepted without the matching
  header.
- Access logs use route templates; emails, Argon2 hashes, heartbeat tokens (`cp_hb_*`),
  password-reset tokens (`cp_pw_*`), and CSRF tokens are redacted from formatted logs and
  exception text. Uvicorn access logs, server/date headers, and proxy-header handling are
  disabled at the server layer.
- Monitors store only a SHA-256 heartbeat token hash; the full URL appears once on create or
  rotate with `Cache-Control: no-store`. Every monitor query is scoped by `user_id`, and
  foreign IDs return `404 monitor_not_found`. Heartbeats are rate-limited per token and per
  IP with bounded LRU token buckets before database work; limiter keys are SHA-256(token)
  and HMAC-SHA256(IP), and 429 responses include `Retry-After`.
- Password reset tokens are `cp_pw_` + 256 random bits, stored only as SHA-256 hashes,
  expire after 45 minutes (30–60 configurable), and are single-use. Requesting a reset
  returns the same `202` response whether or not the account exists, deletes prior unused
  tokens, and cancels/scrubs still-pending reset emails. Completing a reset updates the
  Argon2id hash, marks all unused tokens used, revokes all sessions, clears cookies, and
  scrubs pending reset-email bodies. Reset links are only in the queued email until
  delivery/terminal state; the reset page reads the token once and removes it from the URL
  via `history.replaceState`, and Caddy production access logs are discarded.
- The per-user monitor cap (`MAX_MONITORS_PER_USER`, default 100) is enforced under a user
  row lock in the creation transaction, so concurrent requests cannot overshoot it.
- Throttling stores HMAC-SHA256 keys, not raw email addresses or IPs.
- `X-Forwarded-For` is ignored unless the direct peer is in `TRUSTED_PROXY_CIDRS`. Keep that
  list limited to the actual reverse proxy. Dev and production Compose pin the network to
  `172.29.0.0/24` and trust only that subnet.
- Error responses hide internal exceptions and omit raw validation input.
- Notification recipients are always the account email; rendered notification content never
  contains heartbeat URLs/tokens, subjects reject CR/LF, and HTML bodies are escaped.
  Password-reset emails are the only emails containing a one-time secret link, and their
  stored bodies are cleared after delivery or terminal failure.
- The development console backend prints full email previews (including recipient and body)
  to the worker's stdout; it is rejected in production, where SMTP over TLS is required.
  Outbox `last_error` values and JSON logs redact emails and secrets.
- The SPA holds the one-time heartbeat URL only in React state; it is never written to
  `localStorage`, `sessionStorage`, cookies, or a route URL. Copying it or taking a
  screenshot is still possible, as with any capability URL.
- The bundled development Caddy edge disables access logging and serves HTTP on port 8000.
  The production Caddy configuration (`frontend/Caddyfile.prod`) terminates automatic HTTPS
  for `CRONPULSE_DOMAIN`, redirects HTTP to HTTPS, sends HSTS (`max-age=31536000;
  includeSubDomains`) and security headers, caps request bodies at 64 KiB, applies proxy
  timeouts, and explicitly discards access logs so heartbeat tokens and reset tokens never
  reach proxy logs.
- Prometheus metrics bind to the internal container port `9100` and are never published by
  Compose or proxied by Caddy. Labels are fixed/bounded and contain no tokens, emails, user
  or monitor IDs, or raw request paths.
- React escapes monitor names, descriptions, and failure messages as text; the frontend
  does not use `dangerouslySetInnerHTML`.
- PostgreSQL port `5432` is published only by the development Compose stack for host-side
  tests. `docker-compose.prod.yml` publishes only Caddy's 80/443 ports.
- Backups (`deploy/backup.sh`) contain account emails, notification content, and hashed
  credentials/tokens — never plaintext passwords or heartbeat tokens. Queued/sending
  password-reset email bodies can contain a short-lived single-use reset link until they
  are delivered, cancelled, or failed (terminal reset bodies are scrubbed). Backups are
  written with `600` permissions where supported, checksum-verified, and must be encrypted
  and copied off-host by the operator. `deploy/restore.sh` refuses to overwrite the live
  database without `CONFIRM_RESTORE=yes` and verifies the checksum and archive before
  restoring.

Known current limitations:

- No email verification, MFA, account deletion, teams/RBAC, or audit logs; single-user
  accounts only. Password reset trusts control of the account email inbox.
- Heartbeat rate limiting is process-local (in-memory per API replica, LRU-bounded). With
  multiple API replicas the effective limits multiply, and LRU eviction can reset a bucket
  for an idle key; strict global limits would need a shared limiter. The shipped production
  reference runs one API replica.
- Metrics are process-local and in-memory (reset on restart; scrape API and worker
  separately), cover application/DB-pool/outbox state but not host CPU/memory, and have no
  bundled Prometheus/Grafana stack.
- The production reference is a single Docker host with no HA or zero-downtime restarts;
  PostgreSQL is the only stateful service. Automatic HTTPS was validated locally with
  Caddy's localhost issuer, not against public ACME/DNS in CI.
- Backups are logical dumps run manually/on a host schedule; off-host copying, encryption,
  and restore drills are operator responsibilities per the runbook.
- Retention runs in bounded batches (up to 100,000 rows per resource per run, hourly by
  default); very large backlogs may take multiple runs. Concurrent workers may duplicate
  deletion work harmlessly.
- Dashboard updates are polled (20s, visible tab only), not real-time; on the overview, the
  monitor card list refreshes on initial load, manual Refresh, or Load more while summary
  cards and recent executions poll automatically.
- Full browser E2E is a manual smoke check per the plan; CI runs typecheck, Vitest,
  production build, backend tests/lint/Alembic drift check, both image builds, Compose
  config validation, and Caddyfile validation. The Playwright smoke script is not committed.
- SMTP delivery is at-least-once: a crash after SMTP acceptance but before marking a row
  `sent` can cause a duplicate email after stale-lock recovery (deduplicated incidents and
  unique dedupe keys prevent duplicate outbox rows, not duplicate SMTP deliveries).
- Login/reset throttling can temporarily block an account under a deliberate attack; this is
  the accepted trade-off for brute-force resistance.
- Load testing was executed on one development laptop with k6 (scripts in `loadtest/`,
  report in [`docs/load-testing.md`](docs/load-testing.md)): the single API process
  saturates at ~83 req/s, so the 500/1,000 req/s tiers and 100K–10M-execution datasets
  are unmeasured; multi-replica behavior and retention at scale remain open.

## Roadmap

M0 foundation → M1 auth and tenancy → M2 monitors and secrets → M3 heartbeats and history
(+ optional source-CIDR allowlist) → M4 worker, detection, and incidents →
M5 email notifications and outbox → M6 React dashboard → **M7 production hardening and
docs (delivered)** → **Phase 5 k6 load testing (executed; report in
[`docs/load-testing.md`](docs/load-testing.md))**.
