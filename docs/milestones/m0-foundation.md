# M0 — Foundation

> Status: **Delivered for review (historical).** M1 subsequently built on this foundation;
> see [`m1-auth.md`](m1-auth.md).
> Date: 2026-12-14

## Problem

Before domain features can be built safely, CronPulse needs a runnable, observable, and
testable foundation: configuration validation, structured logs, consistent errors, health
checks, migrations, a real PostgreSQL test setup, a non-root container, and CI. These are
small pieces, but changing them later becomes expensive.

## What was implemented

- Git repository initialized; local `.env` created from `.env.example` and gitignored.
- Root project layout, README, `.editorconfig`, and `.gitignore`.
- `uv` project with locked dependencies (`backend/uv.lock`).
- FastAPI app factory with environment-backed settings and fail-fast secret/DB validation.
- JSON structured logging, validated request IDs, safe access logs, and heartbeat path
  redaction. Uvicorn access logs are replaced with the structured access logger.
- Uniform JSON error envelope:
  `{"error": {"code", "message", "details", "request_id"}}`.
  Validation responses omit raw input; internal errors omit exception details.
- Async SQLAlchemy engine + psycopg 3 with pool and statement/lock/idle-transaction timeouts.
- Alembic configured for async PostgreSQL with a baseline revision.
- Liveness and readiness endpoints. Readiness verifies the DB and that the schema is at the
  Alembic head; failures return 503 with no driver/secret details.
- Development Compose stack: PostgreSQL 17, one-shot migration service, non-root API service.
- Dedicated `cronpulse_test` database created on a fresh Compose volume; tests run against it.
- Pytest suite covering config validation, error envelopes, request IDs, access-log safety,
  liveness, readiness success/failure, and structured log formatting.
- GitHub Actions: install locked deps, lint, format check, tests with a PostgreSQL service,
  and backend image build.

## Important decisions and trade-offs

1. **Truthful readiness.** Readiness requires the schema to be at the migration head instead
   of only checking `SELECT 1`. A newly built API pointed at an un-migrated database is not
   ready.
2. **No request bodies in error details.** FastAPI/Pydantic validation can include rejected
   values in `input`; the handler deliberately drops them so passwords/tokens cannot be
   echoed back.
3. **Request IDs survive 500s.** Starlette's outermost error handling runs after normal
   middleware, which would reset the request context and lose the ID. The request-context
   middleware now catches unhandled route exceptions, logs them with a traceback, returns the
   standard envelope, and adds `X-Request-ID`. Responses that already started are re-raised.
4. **Event-loop compatibility on Windows.** psycopg async cannot use Windows' default
   Proactor loop. Instead of the deprecated global event-loop policy API, the app passes an
   explicit Selector loop factory to Uvicorn/TestClient, and Alembic passes one to
   `asyncio.run`. Linux uses the default loop.
5. **Migrations are explicit.** Compose uses a one-shot migration service; the API never
   auto-migrates at startup. CI/deployment can run `alembic upgrade head` once before rollout.
6. **No test skipping.** A missing test database fails setup with a useful message. This
   prevents a green CI run that silently did not exercise persistence.
7. **Error handler location.** Unhandled exceptions are handled in the request middleware so
   the response has both the request ID header and the standard envelope. This is a deliberate
   transport-layer responsibility, not a business error handler.

## Verification evidence

Commands run from `backend/` on Windows with Python 3.14.9:

```text
uv lock --check                         # lock is current
uv run ruff check .                    # All checks passed
uv run ruff format --check .           # 22 files already formatted
uv run pytest                          # 18 passed in 4.63s
```

Integration test coverage uses PostgreSQL 17.12 in Docker; the readiness test verifies
`database=ok` and `migrations=ok`. A separate test verifies readiness returns 503 without
leaking credentials when the database is unreachable.

Compose verification (after installing Docker Desktop and using its current shell path):

```text
docker compose up -d --build           # db, migrate, and api started
GET /health/live                       # 200 {"status":"ok"}
GET /health/ready                      # 200 {"status":"ok", checks: db/migrations ok}
docker compose exec -T api id          # uid=999(app) gid=999(app)
docker compose exec -T api alembic current
                                       # 0001_baseline (head)
```

## Security and correctness review

- Secrets and raw query/path values are not logged; heartbeat-like paths are redacted.
- Readiness errors expose only fixed status labels, not driver messages or connection URLs.
- API image runs non-root; DB credentials are only environment-provided in local dev.
- Request IDs are validated against a bounded character set before being logged/echoed.
- Validation errors do not echo input values.
- The test database is separate from the development database.
- Known limitation: PostgreSQL port 5432 is published for local development; production
  Compose must not publish it publicly.
- Known limitation: exception tracebacks could contain sensitive values if future code puts
  secrets into exception messages. M1 will add a log redaction filter for known token
  patterns before secrets are introduced.
- Known limitation: no API body-size limit is configured yet; network/proxy limits and an
  application limit will be added with the first endpoints that accept bodies.
- Known limitation: baseline migration is intentionally empty; domain tables begin in M1.

## Review checklist

1. Approve the foundation, dependencies, and Compose workflow.
2. Confirm the explicit Selector-loop approach for Windows development is acceptable.
3. Confirm the error envelope and request-ID behavior are the API contract for later work.
4. Approve proceeding to **M1 only**: users/sessions, register/login/logout/me, Argon2id,
   CSRF, auth throttling, and tenant-isolation test scaffolding.
