# CronPulse

CronPulse is a background-job reliability monitor. Customers send heartbeats from jobs
running on their own infrastructure; CronPulse detects missed deadlines, records history,
and sends email alerts. **CronPulse never executes or schedules customer workloads.**

> **Status: M1 auth and tenancy — delivered for review.** Monitors, heartbeat ingestion, the
> worker, email delivery, and the dashboard are not implemented yet. See
> [`docs/phase-1-plan.md`](docs/phase-1-plan.md) and
> [`docs/milestones/m0-foundation.md`](docs/milestones/m0-foundation.md),
> [`docs/milestones/m1-auth.md`](docs/milestones/m1-auth.md).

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

This starts PostgreSQL, runs Alembic migrations in a one-shot service, and starts the API.
The development `.env` values are intentionally not production secrets.

Check the service:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

Interactive API docs are available in development at <http://127.0.0.1:8000/docs>.
API docs are disabled in production; configuration tests cover this.

### Try the auth flow

Register (the password must be at least 12 characters):

```powershell
$register = Invoke-WebRequest -Uri http://127.0.0.1:8000/api/v1/auth/register `
  -Method Post -ContentType 'application/json' `
  -Body '{"email":"owner@example.com","password":"correct horse battery staple"}' `
  -SessionVariable session
$csrf = ($session.Cookies.GetCookies('http://127.0.0.1:8000') |
  Where-Object Name -eq 'cronpulse_csrf').Value

Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/auth/me -WebSession $session
Invoke-WebRequest -Uri http://127.0.0.1:8000/api/v1/auth/logout -Method Post `
  -WebSession $session -Headers @{ 'X-CSRF-Token' = $csrf }
```

Unsafe authenticated routes require both the signed CSRF cookie and a matching
`X-CSRF-Token` header. Login and registration are CSRF-exempt but validate `Origin`/`Referer`
when present. Production cookies use the `__Host-` prefix and `Secure`.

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
diagnostic instead. Auth tests truncate the test tables between cases.

Useful commands:

```powershell
# Create a migration after adding/changing SQLAlchemy models
uv run alembic revision --autogenerate -m "describe change"

# Inspect the current database revision / check for schema drift
uv run alembic current
uv run alembic check

# Stream API logs
docker compose logs -f api
```

## Configuration

All runtime configuration comes from environment variables. See `.env.example`.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `development`, `test`, or `production` |
| `APP_SECRET_KEY` | At least 32 characters; required, never committed |
| `APP_BASE_URL` | Public base URL; used for Origin validation and later alert links |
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
| `POSTGRES_*` | Local Compose database credentials |
| `DB_*` | Pool/timeout settings with safe defaults |

Production startup is fail-fast: missing/short secrets, an insecure cookie override, a
non-psycopg database URL, or a non-HTTPS base URL are rejected. Do not copy development
credentials or defaults into production.

## Architecture

```text
Browser SPA (later) ──HTTPS──► Caddy (TLS/static/proxy)
                                  │ /api/*
                                  ▼
Customer job ──heartbeat──► FastAPI API ─────────► PostgreSQL
                                                    ▲ (state/scheduler/outbox)
                                                    │
                                           Worker process (M4)
```

Current M1 foundation:

- FastAPI app factory with explicit settings injection for tests
- PostgreSQL async engine with pool, connect, statement, lock, and idle-transaction timeouts
- Alembic baseline + auth migrations; readiness verifies the schema is at the migration head
- Signup/login/logout/current-user API with Argon2id password hashes
- Opaque 256-bit session cookies; only SHA-256 token hashes stored
- Signed double-submit CSRF tokens bound to the server-side session
- Postgres-backed, race-safe login and registration throttling with `Retry-After`
- Optional trusted-proxy parsing; `X-Forwarded-For` is ignored by default
- 64 KiB body cap, security headers, strict error envelope, and no-store auth responses
- Structured JSON logs with request IDs, route templates, and email/hash/token redaction
- Non-root backend image, Compose dev stack, and CI workflow

## Repository layout

```text
backend/
  app/api/          HTTP routers and auth dependencies
  app/core/         settings, errors, security, logging, middleware, platform helpers
  app/db/           SQLAlchemy engine/session/Base and models
  app/schemas/      request/response models
  app/services/     auth and rate-limit logic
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
- Throttling stores HMAC-SHA256 keys, not raw email addresses or IPs.
- `X-Forwarded-For` is ignored unless the direct peer is in `TRUSTED_PROXY_CIDRS`. Keep that
  list limited to the actual reverse proxy.
- Error responses hide internal exceptions and omit raw validation input.
- PostgreSQL port `5432` is published for host-side development. Do not expose it publicly.

Known M1 limitations:

- No email verification, password reset, or MFA (per the approved plan).
- No Caddy/production Compose yet; TLS and edge limits arrive in M7.
- Expired sessions and untouched rate-limit rows are not yet swept by the worker; indexes
  and opportunistic cleanup are in place.
- Login throttling can temporarily block an account under a deliberate attack; this is the
  accepted trade-off for brute-force resistance.

## Roadmap

M0 foundation → **M1 auth and tenancy (delivered)** → M2 monitors → M3 heartbeats and history
(+ optional source-CIDR allowlist) → M4 worker/detection/incidents → M5 email outbox →
M6 dashboard → M7 hardening and deployment docs → Phase 5 measured k6 load tests. Each
milestone stops for review.
