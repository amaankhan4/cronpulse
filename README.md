# CronPulse

CronPulse is a background-job reliability monitor. Customers send heartbeats from jobs
running on their own infrastructure; CronPulse detects missed deadlines, records history,
and sends email alerts. **CronPulse never executes or schedules customer workloads.**

> **Status: M0 foundation — awaiting review.** Auth, monitors, heartbeat ingestion, the
> worker, and the dashboard are not implemented yet. See
> [`docs/phase-1-plan.md`](docs/phase-1-plan.md) and
> [`docs/milestones/m0-foundation.md`](docs/milestones/m0-foundation.md).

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
- Alembic, PostgreSQL 17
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
diagnostic instead.

Useful commands:

```powershell
# Create a migration after adding/changing SQLAlchemy models
uv run alembic revision --autogenerate -m "describe change"

# Inspect the current database revision
uv run alembic current

# Stream API logs
docker compose logs -f api
```

## Configuration

All runtime configuration comes from environment variables. See `.env.example`.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `development`, `test`, or `production` |
| `APP_SECRET_KEY` | At least 32 characters; required, never committed |
| `APP_BASE_URL` | Public base URL used later in alert links |
| `DATABASE_URL` | `postgresql+psycopg://...` connection URL |
| `TEST_DATABASE_URL` | Dedicated test database (tests only) |
| `LOG_LEVEL` | Structured log threshold |
| `POSTGRES_*` | Local Compose database credentials |
| `DB_*` | Pool/timeout settings with safe defaults |

Production startup is fail-fast: missing/short secrets and a non-psycopg database URL are
rejected. Do not copy development credentials or defaults into production.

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

Current M0 foundation:

- FastAPI app factory with explicit settings injection for tests
- PostgreSQL async engine with pool, connect, statement, lock, and idle-transaction timeouts
- Alembic baseline migration with readiness verification against the migration head
- Structured JSON logs with request IDs; heartbeat-like paths are redacted before routing
- Consistent error envelope that does not echo validation input or internal exceptions
- Liveness and readiness endpoints; readiness returns 503 if DB/migrations are unavailable
- Non-root backend image, Compose dev stack, and CI workflow

## Repository layout

```text
backend/
  app/api/          HTTP routers
  app/core/         settings, errors, request context, logging, platform helpers
  app/db/           SQLAlchemy engine/session/Base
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
- Access logs use route templates and redact heartbeat paths; request IDs are validated.
- Error responses hide internal exceptions and omit raw validation input.
- PostgreSQL port `5432` is published for host-side development. Do not expose it publicly.

## Roadmap

M0 foundation (this milestone) → M1 auth and tenancy → M2 monitors → M3 heartbeats and
history → M4 worker/detection/incidents → M5 email outbox → M6 dashboard → M7 hardening and
deployment docs → Phase 5 measured k6 load tests. Each milestone stops for review.
