# CronPulse — Phase 1: Discovery & Plan

> Status: **Delivered through M7 production hardening (2026-12-27).**
> Plan date: 2026-12-15
> Delivery addenda: §10–§12. Delivered milestones are recorded in
> [`docs/milestones/`](milestones/) and the security review in
> [`docs/threat-model.md`](threat-model.md). Phase 5 k6 load testing was executed
> and is reported in [`docs/load-testing.md`](load-testing.md).

---

## 0. Environment discovery

The workspace is empty and is not yet a Git repository. Read-only checks found:

| Tool | Status |
|---|---|
| Python | 3.14.8 |
| Node.js / npm | 24.21.0 / 11.19.0 |
| Git | 2.56.0 |
| Docker / Docker Compose | **Not installed** |
| PostgreSQL client (`psql`) | Not installed |
| k6 | **Not installed** |
| uv | Not installed |

Implications:

- M0 setup needs Docker Desktop (local PostgreSQL + Compose). k6 is only needed when we reach load testing.
- I propose `python:3.14-slim` to match local Python 3.14, with `uv` + a lockfile for deterministic dependency installs. If a dependency is incompatible during M0, we fall back to Python 3.13.
- Nothing has been installed or scaffolded yet.

---

## 1. Product Requirements Document (concise)

### Problem
Developers run cron jobs, scripts, and scheduled pipelines on infrastructure CronPulse does not control. Silent failures — a crashed worker, a misconfigured crontab, a hung process — often go unnoticed until users complain. CronPulse provides a small heartbeat contract, reliable overdue/failure detection, and email alerts.

### Product boundary
**CronPulse monitors jobs. It never executes, schedules, or accesses customer workloads.**

### Target users
Python developers, indie hackers, small SaaS teams, and operators of cron jobs, scripts, and ETL pipelines.

### Core user journey
1. Register and sign in.
2. Create a monitor: name, optional description, expected interval, grace period, alerts on/off.
3. Copy the one-time heartbeat URL (and snippet) into a cron job or script.
4. Job sends `start`, `success`, or `fail` signals.
5. Dashboard shows status, recent runs, 7-day run success rate, and incident history.
6. On a missed deadline or explicit failure, CronPulse records an incident and emails the account owner. It emails again only on recovery (subject to the alert policy below).

### MVP functional requirements
- **Accounts:** email + password registration, login, logout, session revocation, strict tenant isolation.
- **Monitors:** create, list, view, edit, pause, resume, delete, rotate heartbeat secret.
- **Heartbeats:** per-monitor secret URL; `start`, `success`, `fail`; optional client execution ID for idempotency; optional duration; optional short failure message.
- **Detection:** background worker marks overdue monitors `late` after interval + grace; recovers after restart; no duplicate alerts.
- **History:** paginated executions and incidents per monitor.
- **Notifications:** email for missed run, failure, recovery; outbox with retries, dedupe, cooldown.
- **Dashboard:** summary counts, recent executions, monitor detail, history, notification settings.
- **Operations:** health/readiness, Prometheus metrics, JSON logs, Docker Compose, Alembic migrations, CI.

### Non-functional requirements
- Correctness under concurrency: no lost accepted signals, no duplicate logical alerts, terminal execution state is immutable.
- Security: secrets never logged or stored in plaintext; CSRF/XSS/SQLi/IDOR defenses; rate limits; secure cookies.
- Reliability: transactional state changes, outbox delivery, graceful shutdown, recovery after crash/restart.
- Honest performance: no scale claims before measured load tests. Initial target to validate later is 1,000 heartbeat req/s on documented hardware.

---

## 2. Smallest useful MVP

### In scope
- Single-user accounts (no organizations or teams), per-user monitor cap (default 100,
  race-safe; delivered in M7), and password reset via email (delivered in M7).
- Interval-based schedules only: `interval_seconds` + `grace_seconds`.
- Heartbeat URL used by curl or a tiny Python SDK helper (the helper can ship with the backend package in MVP; a standalone PyPI package is post-MVP).
- Statuses: `pending`, `healthy`, `late`, `failed`, `paused`.
- Execution statuses: `running`, `succeeded`, `failed`, `abandoned`.
- One open incident per monitor; alert once per incident, recovery once; cooldown suppressible.
- SMTP email delivery. Console backend in development; production refuses to start with console email.
- Execution retention (default 30 days), notification log retention (default 30 days).
- Responsive React dashboard, no UI component library (small custom CSS + design tokens).
- Postgres-only scheduler/outbox. **No Redis, Celery, Kafka, or message broker.**
- Docker Compose reference deployment, GitHub Actions CI, k6 scripts and measured results in Phase 5.

### Explicitly out of MVP
- Running/scheduling customer workloads.
- Cron-expression schedules and time zones (interval + grace covers most cron jobs; e.g. daily = 86400s + grace).
- Teams, RBAC, organizations, SSO/OAuth, API keys for management.
- Slack, webhooks, SMS, PagerDuty.
- Reminder/repeat notifications (one alert per incident in MVP).
- Email verification, MFA, account deletion (password reset was added in M7 — see §12).
- Per-user notification email editing, billing, audit logs, data export.
- AI failure analysis (Phase 6, only after core is stable and reviewed).
- OpenTelemetry tracing, Kubernetes manifests, multi-region/high availability.

---

## 3. Proposed architecture

### 3.1 Components

```text
                    HTTPS (same origin)
 Browser SPA ─────────────────────────────┐
                                          ▼
                                 ┌─────────────────┐
                                 │ Caddy / Nginx   │  TLS, static SPA, reverse proxy,
                                 │ (prod edge)     │  IP limits, heartbeat log redaction
                                 └────────┬────────┘
                                          │ /api/*
                                          ▼
 ┌──────────────┐   heartbeat URL  ┌─────────────────┐        ┌──────────────────┐
 │ Customer job │ ───────────────► │ FastAPI (API)   │ ─────► │ PostgreSQL       │
 │ curl / SDK   │                  │ uvicorn, 1 proc │  SQL   │ data + scheduler │
 └──────────────┘                  └─────────────────┘        │ + outbox         │
                                                               └────────▲─────────┘
                                                                        │ SQL
                                                               ┌────────┴─────────┐
                                                               │ Worker process   │
                                                               │ - deadline sweep │
                                                               │ - outbox sender  │
                                                               │ - retention      │
                                                               └────────┬─────────┘
                                                                        │ SMTP (TLS)
                                                                        ▼
                                                                 Email provider
```

- **One codebase, one backend image, two processes:** `api` (FastAPI/Uvicorn) and `worker` (asyncio loops). The worker is separate so API latency is isolated from detection and SMTP retries.
- **PostgreSQL is the only stateful dependency.** Row locks, `FOR UPDATE SKIP LOCKED`, partial unique indexes, and a transactional outbox replace Redis/Celery. This is boring, durable, and sufficient at MVP scale.
- **Polling, not timers:** the worker polls absolute deadlines; it keeps no critical state in memory. Downtime or restarts only delay detection by at most the poll interval.
- **No Redis justification found:** no caching, pub/sub, or distributed lock requirement is demonstrated. The heartbeat rate limiter is in-process with edge IP limits; auth throttling is Postgres-backed. If strict global per-token limits are later required, a Postgres token bucket or Redis can be evaluated with measurements.
- **Frontend:** React + TypeScript + Vite, React Router, native `fetch` wrapper and polling (15–30s, paused when tab hidden). No global state library or UI kit.
- **Reverse proxy:** Caddy in production for automatic HTTPS, static SPA serving, security headers, request size limits, and heartbeat-path log redaction. Nginx is an equivalent alternative.

### 3.2 Monitor state machine

Deadline rule: after a terminal signal (`success`/`fail`), `next_due_at = signal_time + interval + grace`. A never-run monitor has `next_due_at = created_at + interval + grace`. All times come from the database clock (`now()`), stored as UTC `timestamptz`.

| Current | Event | New status | Deadline / side effects |
|---|---|---|---|
| pending, healthy, late, failed | `start` | unchanged | Records/updates running execution + last heartbeat. **Does not move the deadline**: a hung run still becomes late. |
| pending, healthy | `success` | healthy | `next_due_at = now + interval + grace`; close open incident; queue recovery if alert was enqueued. |
| pending, healthy | `fail` | failed | `next_due_at = now + interval + grace`; open incident and queue failure alert per policy. |
| late | `fail` | failed | `next_due_at = now + interval + grace`; keep existing incident (no second alert). |
| failed | `fail` | failed | Keep incident, record execution, no repeat alert. |
| pending, healthy | deadline reached | late | Worker marks overdue, abandons running executions, opens missed incident, queues alert per policy. |
| failed, late | deadline reached | unchanged | Not scanned; existing incident already represents the outage. |
| any unpaused | `pause` | paused | `paused_at=now`, `next_due_at=NULL`; close open incident as `paused` (no recovery email); cancel unsent notifications. |
| paused | heartbeat | paused | Accepted and recorded in history, but no health, deadline, incident, or notification changes. |
| paused | `resume` | pending | `next_due_at = now + interval + grace`; fresh start, no retrospective alerts. |

`start` + `success` ordering edge cases:
- Running execution is abandoned when its monitor becomes late (no completion before deadline).
- A terminal execution with the same execution ID cannot change status later (immutable terminal state).

### 3.3 Heartbeat idempotency and concurrency

- Each run has an `execution_id` (UUID). Clients/SDK should generate one per run and reuse it on retries; if omitted, the server generates it. Retrying without an execution ID can create duplicates — documented in the API docs.
- Every heartbeat transaction locks the monitor row first (`SELECT ... FOR UPDATE`), then handles the execution and incident rows. Lock order is always monitor → execution/incident to avoid deadlocks.
- Rules:
  - `start`: create `running`; duplicate `start` is an accepted no-op; `start` on a terminal execution returns `409 execution_closed`.
  - Terminal on missing execution: create completed execution (`started_at = now - duration_ms` if duration supplied, else `completed_at`).
  - Terminal on running execution: complete it. Duration = supplied `duration_ms`, otherwise `completed_at - started_at`.
  - Duplicate terminal with the same signal: accepted no-op returning the stored result; it does **not** reset deadlines or emit alerts.
  - Conflicting terminal (success then fail, or any terminal on abandoned): `409 execution_closed`; stored state is never overwritten.
- The monitor row lock serializes signals for one monitor. Expected signal rates per monitor are low (a few per run); the lock protects correctness. Global ingestion throughput scales across monitors and is a load-test target.

### 3.4 Missed-execution worker

- Poll interval default 5s (configurable 1–60s). One sweep claims up to 500 due monitors with `FOR UPDATE SKIP LOCKED`, rechecks `next_due_at <= now`, then marks late and handles incidents. Detection latency is at most one poll interval beyond the deadline.
- Because status changes to `late`/`failed` and are committed, subsequent polls cannot re-alert. The partial unique index for open incidents is a second safety net.
- Multiple worker replicas are safe. A crash rolls back the transaction; a commit before a crash is durable. After downtime, overdue monitors are caught on the first successful poll.
- No client-supplied timestamps are trusted. Clock correctness depends on host NTP; backward jumps delay alerts, forward jumps can mark jobs late early. This is documented operationally.

### 3.5 Incident and notification policy

- **One open incident per monitor** (partial unique index). Kinds: `missed`, `failure`. The original trigger stays recorded if a late monitor later reports `fail`.
- **Open incident:** on entering `late`/`failed` without an open incident, open one. Repeated failures/checks never open another.
- **Alert emission:** if alerts are enabled and `now >= monitor.last_alert_enqueued_at + ALERT_COOLDOWN_SECONDS` (default 300s), enqueue one failure/missed email and set `incident.alert_enqueued_at` and `monitor.last_alert_enqueued_at`. Otherwise open a **silent incident** (no email, no reminder later).
- **Recovery:** on `success`, close the incident as `recovered`; enqueue one recovery email only if the incident had an alert enqueued and alerts are enabled. Silent incidents produce no recovery email.
- **Dedupe keys:** unique `(incident, alert)` and `(incident, recovery)` keys in the outbox prevent duplicates from retries or races.
- **Delivery:** the outbox sender claims due notifications in a short transaction, sends outside the transaction, then marks `sent` or schedules a retry. Retries use exponential backoff with jitter (1m, 5m, 15m, 1h, 6h; then `failed`). Stale `sending` locks are recovered after a timeout. Email delivery is at-least-once across a crash between SMTP acceptance and DB commit; this is documented.
- Email is plain text + simple escaped HTML. No heartbeat URL or secret is ever included. Recipient is always the account email (no open relay).
- No reminders in MVP. Cooldown default 300s; operators can set 0 to disable suppression. A flapping job can therefore generate at most one alert/recovery pair within the cooldown window.

### 3.6 Security architecture highlights

- **Sessions, not JWT:** opaque 256-bit session tokens in `HttpOnly`, `Secure` (prod), `SameSite=Lax` cookies; only SHA-256 hashes stored. Easy revocation and logout. No refresh-token rotation complexity.
- **CSRF:** signed double-submit cookie (`cronpulse_csrf`, readable by JS) + `X-CSRF-Token` header + Origin validation for unsafe methods. Same-origin deployment; CORS disabled by default.
- **Passwords:** Argon2id; min 12, max 128 chars; hashing off the event loop; generic login errors and dummy verify for unknown emails.
- **Heartbeat secrets:** `cp_hb_` + 32 random bytes (256 bits). Returned **once** at create/rotate as a full URL; only SHA-256 hash stored. Never in list/detail responses, logs, emails, or metrics. Rotate invalidates immediately. Full URL responses use `Cache-Control: no-store`.
- **Log redaction:** app access logs log route templates, never raw heartbeat paths; proxy access logs disable or redact the heartbeat path prefix; log filters scrub `cp_hb_...` patterns. No request bodies at info level.
- **Tenant isolation:** every user-facing query is scoped by `user_id`; foreign IDs return `404`; cross-tenant tests for every route.
- **Rate limiting:** auth failures and password-reset requests tracked in Postgres with sliding windows keyed by HMAC of IP/email; register capped per IP; heartbeat uses a bounded, LRU-evicting in-process token bucket per token (keyed by SHA-256 of token) and per client IP (HMAC-SHA256 keyed by `APP_SECRET_KEY`). Effective per-token limit is per API replica; documented. 429 responses include `Retry-After`.
- **Password reset (M7):** `cp_pw_` + 256 random bits, SHA-256 hash at rest, 30–60 minute TTL (default 45), single-use, user-row lock ordering, generic `202` forgot response with `no-store` and no account enumeration, per-email/per-IP request throttling and per-IP reset throttling, all sessions revoked on reset, reset emails queued through the existing outbox with body scrubbing on sent/cancelled/failed/stale-lock failure, and token/email redaction in logs and templates.
- **Per-user monitor cap (M7):** `MAX_MONITORS_PER_USER` default 100; creation locks the owner user row and counts in the same transaction so concurrent requests cannot exceed the cap; `409 monitor_limit_reached` with the limit in details.
- **Other headers:** CSP, HSTS (production, at both Caddy and API middleware), `X-Content-Type-Options`, `Referrer-Policy`, `frame-ancestors 'none'` at Caddy; production `__Host-` cookie prefixes. OpenAPI docs disabled in production. Request body cap 64 KB at API and Caddy.

### 3.7 Observability and operations

- **Health:** `GET /health/live` (process responsive), `GET /health/ready` (DB reachable, migrations at head, not shutting down). API returns 503 while draining.
- **Logs:** JSON lines, UTC timestamps, request ID, service, route, status, duration. No tokens, cookies, passwords, emails, or failure messages. Worker logs transitions and delivery outcomes with monitor ID only.
- **Metrics (M7):** `/metrics` on an internal container port (default `9100`, not published by Compose or proxied by Caddy), stdlib-only process-local Prometheus text registry. HTTP request counts/latency by route template (`unmatched` fallback, normalized `OTHER` method), heartbeat outcomes, due backlog/detection lag, notification enqueue/delivery, outbox pending/oldest age, DB pool states, and retention deletions. Fixed bounded labels only; no monitor/user IDs, emails, tokens, or raw paths.
- **OpenTelemetry:** deferred. Single service + one worker + Postgres does not justify tracing infrastructure yet; logs, request IDs, and Prometheus cover MVP diagnosis.
- **DB resilience:** SQLAlchemy async + psycopg 3, pooled connections with pre-ping/recycle/timeouts, `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`. Pool sizes documented against Postgres `max_connections`.
- **Graceful shutdown (M7):** API flips readiness to 503 on SIGTERM/SIGINT (`CronPulseServer.handle_exit` sets `app.state.shutting_down`), stops accepting, drains in-flight requests within `GRACEFUL_SHUTDOWN_SECONDS` (default 20) and Compose allows 30 s before SIGKILL; metrics server and pool close on exit. Worker stops loops on stop_event, finishes the current iteration/email within bounded SMTP timeouts, releases claimed-but-unsent outbox rows back to pending, closes metrics server and pool. Uvicorn access logs, server/date headers, and proxy-header handling disabled at server layer (application trusted-proxy middleware handles `X-Forwarded-For`).
- **Retention (M7):** worker loop (startup + every `RETENTION_INTERVAL_SECONDS`, default 3600) deletes executions older than `EXECUTION_RETENTION_DAYS` (default 30), expired sessions, rate-limit events older than 24 h, and expired/stale password-reset tokens in batches of 5,000 (up to 20 batches per resource per run, one transaction per batch). Terminal notification pruning remains in the outbox loop.
- **Migrations:** Alembic only; never `create_all` in production. Entrypoint does not auto-migrate; the production Compose `migrate` one-shot service runs `alembic upgrade head` once before rollout and gates API/worker startup. Readiness requires schema at head. CI runs `alembic upgrade head` then `alembic check`.
- **Config:** Pydantic Settings from env; production fails fast on missing/short secrets, missing SMTP/APP_BASE_URL, console email backend, unencrypted SMTP, non-HTTPS base URL, insecure cookie override, or non-psycopg DB URL. Production Compose uses required `${VAR:?}` interpolation.
- **Production deployment (M7):** `docker-compose.prod.yml` (PostgreSQL 17, migrate gate, API, worker, Caddy) publishes only Caddy 80/443; no DB/API/metrics host ports. `frontend/Caddyfile.prod` provides automatic HTTPS for `CRONPULSE_DOMAIN`, HSTS, security headers, 64 KiB body cap, proxy timeouts, discarded access logs, and a loopback health responder. `deploy/backup.sh` / `deploy/restore.sh` provide verified custom-format `pg_dump` backups and transactional restores with rehearsal support; runbook in `docs/runbook.md`.

### 3.8 Planned repository layout

```text
backend/
  app/
    api/          routers: auth, monitors, heartbeats, dashboard, settings, ops
    core/         config, security, logging, metrics, rate limits
    db/           engine/session, models
    services/     monitors, heartbeats, incidents, notifications, cursor
    worker/       runner, detector, outbox dispatcher, retention
    main.py
  migrations/     Alembic
  tests/          unit, integration, concurrency
  pyproject.toml, uv.lock
frontend/
  src/            pages, components, api client, auth context
  tests/          Vitest + Testing Library
  package.json, package-lock.json, vite.config.ts
deploy/           Caddyfile, production compose override, backup/restore scripts
k6/               load scenarios and datasets
docs/             phase-1-plan.md, architecture, runbook, load-testing results
.github/workflows/ci.yml
docker-compose.yml, .env.example, README.md
```

---

## 4. Database schema (PostgreSQL 17+)

All timestamps are `timestamptz` in UTC, set by the database. Primary keys for user-facing entities are UUIDs; high-volume append tables use `bigint GENERATED ALWAYS AS IDENTITY`.

### `users`
| Column | Type / constraint |
|---|---|
| id | UUID PK |
| email | varchar(320) NOT NULL, stored normalized lowercase, UNIQUE |
| password_hash | text NOT NULL (Argon2id encoded hash) |
| created_at, updated_at | timestamptz NOT NULL |

### `sessions`
| Column | Type / constraint |
|---|---|
| id | UUID PK |
| user_id | UUID NOT NULL → users ON DELETE CASCADE |
| token_hash | bytea NOT NULL UNIQUE (SHA-256 of cookie token) |
| expires_at | timestamptz NOT NULL |
| revoked_at | timestamptz NULL |
| created_at | timestamptz NOT NULL |

Indexes: `(user_id)`, `(expires_at)` for cleanup.

### `monitors`
| Column | Type / constraint |
|---|---|
| id | UUID PK |
| user_id | UUID NOT NULL → users ON DELETE CASCADE |
| name | varchar(100) NOT NULL |
| description | varchar(1000) NULL |
| interval_seconds | integer NOT NULL, CHECK 10 … 2,592,000 (10s–30d) |
| grace_seconds | integer NOT NULL, CHECK 0 … 604,800 (0–7d) |
| status | text NOT NULL, CHECK IN (pending, healthy, late, failed, paused) |
| paused_at | timestamptz NULL |
| next_due_at | timestamptz NULL |
| last_heartbeat_at | timestamptz NULL |
| status_changed_at | timestamptz NOT NULL |
| alerts_enabled | boolean NOT NULL DEFAULT true |
| heartbeat_token_hash | bytea NOT NULL UNIQUE (SHA-256; raw token never stored) |
| last_alert_enqueued_at | timestamptz NULL |
| created_at, updated_at | timestamptz NOT NULL |

Constraints/invariants: `(status = 'paused') = (paused_at IS NOT NULL)`; `next_due_at IS NULL` only when paused.
Indexes:
- partial due index `(next_due_at) WHERE status IN ('pending','healthy') AND paused_at IS NULL`
- `(user_id, created_at DESC, id DESC)` for listing
- `(user_id, status)`

### `executions`
| Column | Type / constraint |
|---|---|
| id | bigint identity PK (internal) |
| monitor_id | UUID NOT NULL → monitors ON DELETE CASCADE |
| execution_id | UUID NOT NULL (client-supplied or server-generated public ID) |
| status | text NOT NULL, CHECK IN (running, succeeded, failed, abandoned) |
| started_at | timestamptz NOT NULL |
| completed_at | timestamptz NULL |
| duration_ms | integer NULL, CHECK >= 0 |
| failure_message | varchar(500) NULL (only for failed/abandoned) |
| last_heartbeat_at | timestamptz NOT NULL |
| created_at | timestamptz NOT NULL |

Constraints: UNIQUE `(monitor_id, execution_id)`; `(status = 'running') = (completed_at IS NULL)`; `completed_at >= started_at`.
Indexes: `(monitor_id, started_at DESC, id DESC)` for cursor pagination; partial `(monitor_id) WHERE status = 'running'`; `(started_at)` for retention cleanup.

### `incidents`
| Column | Type / constraint |
|---|---|
| id | bigint identity PK |
| monitor_id | UUID NOT NULL → monitors ON DELETE CASCADE |
| kind | text NOT NULL, CHECK IN (missed, failure) |
| opened_at | timestamptz NOT NULL |
| resolved_at | timestamptz NULL |
| resolution | text NULL, CHECK IN (recovered, paused) |
| alert_enqueued_at | timestamptz NULL |
| created_at | timestamptz NOT NULL |

Constraints: partial UNIQUE `(monitor_id) WHERE resolved_at IS NULL` (at most one open incident); `(resolved_at IS NULL) = (resolution IS NULL)`.
Index: `(monitor_id, opened_at DESC, id DESC)`.

### `notifications` (transactional outbox + delivery log)
| Column | Type / constraint |
|---|---|
| id | bigint identity PK |
| dedupe_key | text NOT NULL UNIQUE, e.g. `incident:{id}:alert` / `incident:{id}:recovery` |
| user_id | UUID NOT NULL → users ON DELETE CASCADE |
| monitor_id | UUID NULL → monitors ON DELETE CASCADE (NULL only for password_reset) |
| incident_id | bigint NULL → incidents ON DELETE CASCADE (NULL only for password_reset) |
| kind | text NOT NULL, CHECK IN (missed, failure, recovery, password_reset) |
| recipient_email | varchar(320) NOT NULL (snapshot; always account email) |
| subject | varchar(255) NOT NULL, sanitized |
| body_text, body_html | text NOT NULL, rendered and escaped; scrubbed to empty for password_reset terminal states |
| status | text NOT NULL, CHECK IN (pending, sending, sent, failed, cancelled) |
| attempts | integer NOT NULL DEFAULT 0 |
| max_attempts | integer NOT NULL DEFAULT 5 |
| next_attempt_at | timestamptz NOT NULL DEFAULT now() |
| locked_at | timestamptz NULL |
| sent_at | timestamptz NULL |
| last_error | varchar(1000) NULL, sanitized |
| created_at, updated_at | timestamptz NOT NULL |

Constraint `ck_notifications_target_consistent`: password_reset rows have both target columns
NULL; incident kinds have both NOT NULL (added in `0007_password_reset`).
Indexes: `(status, next_attempt_at, id)` for claiming; `(monitor_id, created_at DESC)` for
optional history. Storing rendered content snapshots the alert at incident time; alert rows
contain no secrets. Password-reset rows contain a one-time reset link until delivered,
cancelled, or terminally failed, at which point bodies are scrubbed. Rows are cancelled on
pause/delete or superseded reset, and terminal rows are pruned after 30 days.

### `rate_limit_events` (auth throttling)
| Column | Type / constraint |
|---|---|
| id | bigint identity PK |
| key_hash | bytea NOT NULL (HMAC-SHA256 of normalized email and/or client IP) |
| occurred_at | timestamptz NOT NULL |

Indexes `(key_hash, occurred_at DESC)` and `(occurred_at)` for cleanup. Cleanup deletes rows older than 24h. Heartbeat rate limiting is in-process, not stored here.

### `password_reset_tokens` (added in `0007_password_reset`)
| Column | Type / constraint |
|---|---|
| id | bigint identity PK |
| user_id | UUID NOT NULL → users ON DELETE CASCADE |
| token_hash | bytea(32) NOT NULL UNIQUE (SHA-256 of `cp_pw_` token) |
| expires_at | timestamptz NOT NULL |
| used_at | timestamptz NULL |
| created_at | timestamptz NOT NULL DEFAULT now() |

Indexes `(user_id)` and `(expires_at)`. Unused tokens for a user are deleted when a new reset
is requested; a successful reset marks all unused tokens for the user used and revokes all
sessions. Expired tokens and tokens used more than 24 hours ago are deleted by retention.

### Retention
- Executions older than `EXECUTION_RETENTION_DAYS` (default 30) are deleted by the worker
  retention loop in batches of 5,000 (hourly by default, committing each batch, up to 20
  batches per resource per run).
- Expired sessions, rate-limit events older than 24 hours, and expired/stale password-reset
  tokens are swept by the same retention loop.
- Sent/failed/cancelled notifications older than `NOTIFICATION_RETENTION_DAYS` (default 30)
  are pruned by the outbox loop. Incidents are kept until monitor deletion (small table).
- **Uptime metric definition:** "7-day run success rate" = succeeded / (succeeded + failed + abandoned) terminal executions started in the last 7 days; `null` shown as "—" if no runs. Missed incidents are reported separately as a count, so the metric is not mislabeled as schedule availability.

### Deliberately absent tables
No organizations/teams, no notification preferences beyond `monitors.alerts_enabled`, no rollup tables, no job-lock table. Add them only when a concrete requirement appears.

---

## 5. API contracts

Base path `/api/v1`. JSON only. Management endpoints use session cookie + CSRF header on unsafe methods; heartbeat endpoints use only the secret token.

### Conventions
- Success: resource JSON, list envelope `{ "items": [...], "next_cursor": "..." | null }`.
- Error envelope (all errors, including validation):
  `{ "error": { "code": "machine_code", "message": "human message", "details": {...} | null, "request_id": "..." } }`
- Cursor pagination: `limit` (default 20/50, max 100) + opaque `cursor`; sorted newest first; cursor is not authorization.
- Status codes: 400 malformed, 401 unauthenticated/bad heartbeat token, 403 CSRF, 404 not found/not owned, 409 conflict/state error, 422 validation, 429 rate-limited (+ `Retry-After`), 500 generic.
- `X-Request-ID` accepted (sanitized) or generated; echoed. Secrets and raw tokens never appear in responses except create/rotate heartbeat URL.

### Endpoints

| Method & path | Auth | Purpose / notable contract |
|---|---|---|
| `POST /auth/register` | none (rate-limited) | `{email, password}` → 201 user, sets session + CSRF cookies. 409 if email exists. |
| `POST /auth/login` | none (rate-limited) | `{email, password}` → 200 user, new session + CSRF cookies. Generic 401 on failure. |
| `POST /auth/logout` | session + CSRF | Revokes current session, clears cookies → 204. |
| `GET /auth/me` | session | Current user `{id, email, created_at}`. |
| `POST /monitors` | session + CSRF | `{name, description?, interval_seconds, grace_seconds, alerts_enabled?}` → 201 monitor **plus `heartbeat_url` once** (`Cache-Control: no-store`). |
| `GET /monitors` | session | Filter `status`, paginate; each item includes 7-day stats computed by one grouped query, never tokens/URLs. |
| `GET /monitors/{id}` | session | Monitor detail + schedule + stats; never tokens/URLs. 404 for non-owned IDs. |
| `PATCH /monitors/{id}` | session + CSRF | Edit name/description/interval/grace/alerts_enabled. Schedule edits reset `next_due_at = now + new interval + new grace` for pending/healthy monitors to avoid surprise instant-late. |
| `POST /monitors/{id}/pause` | session + CSRF | Pause per policy (closes incident as paused, cancels unsent notifications). |
| `POST /monitors/{id}/resume` | session + CSRF | Status `pending`, `next_due_at = now + interval + grace`. |
| `POST /monitors/{id}/rotate-heartbeat` | session + CSRF | Generates new token, invalidates old immediately, returns **new `heartbeat_url` once**. |
| `DELETE /monitors/{id}` | session + CSRF | Hard delete; cascades executions/incidents/notifications → 204. |
| `GET /monitors/{id}/executions` | session | Cursor-paginated history; filters `status`; includes execution_id, status, timestamps, duration, failure message, last heartbeat timestamp. |
| `GET /monitors/{id}/incidents` | session | Cursor-paginated incident history with kind, open/resolved, resolution, notification alert state. |
| `GET /dashboard/summary` | session | Counts `{total, healthy, late, failed, pending, paused}`, active incident count, recent executions (last 20 across user's monitors) with monitor name. |
| `GET /settings/notifications` | session | Account email, effective cooldown seconds, SMTP delivery configured flag, per-monitor alerts toggle summary. Never returns SMTP credentials. |
| `PATCH /settings/notifications` | session + CSRF | Bulk/per-monitor `alerts_enabled` toggles (thin wrapper over monitor update). |
| `POST /hb/{token}/start` | heartbeat token | Body optional: `{execution_id?: UUID}`. Records running run; accepted duplicate no-op. |
| `POST /hb/{token}/success` | heartbeat token | `{execution_id?: UUID, duration_ms?: int}`. Completes run, resets deadline, triggers recovery if needed. |
| `POST /hb/{token}/fail` | heartbeat token | `{execution_id?: UUID, duration_ms?: int, message?: str≤500}`. Completes run, enters failed, alert per policy. |
| `GET /health/live` | none | 200 if process responds. |
| `GET /health/ready` | none | 200 if DB reachable, migrations at head, not draining; else 503. |
| `GET /metrics` | internal only | Prometheus exposition on internal port; not proxied publicly. |

### Heartbeat response contract
`200` for accepted, duplicate, and paused-and-recorded signals, e.g.:
`{ "execution_id": "...", "signal": "success", "result": "accepted" | "duplicate", "monitor_status": "healthy" }`.
`401 invalid_heartbeat_token` for unknown/rotated tokens (generic; rate-limited). `409 execution_closed` for conflicting terminal or terminal-on-abandoned. `422` invalid body (e.g., `message` on non-fail, negative duration, bad UUID). `429` with `Retry-After`.
- Body limits: duration_ms 0…604,800,000 (7 days); message trimmed, ≤500 chars, fail-only; execution_id must be UUID if supplied.
- `start` must not accept `duration_ms`/`message`; terminal endpoints accept `duration_ms`; only `fail` accepts `message`.
- No `heartbeat_url` in any response other than create and rotate. Losing the URL requires rotation.

### API security notes
- Every management route resolves the session to `user_id` and includes `user_id = current_user.id` in the query; child resources are fetched via join on owned monitor, returning 404 otherwise.
- Login/register are CSRF-exempt but Origin-validated when an Origin header is present; cookie-authenticated unsafe routes require both Origin validation and matching signed CSRF cookie/header.
- Session cookie: `HttpOnly; Secure (prod); SameSite=Lax; Path=/`; optional `__Host-` prefix in production. CSRF cookie is intentionally JS-readable and signed.
- Heartbeat endpoints never use cookies, so no CSRF applies. CORS is off in same-origin deployments.

---

## 6. Threat model and security considerations

| Asset / threat | Risk | Mitigation |
|---|---|---|
| Passwords | Offline cracking after DB leak; brute force | Argon2id with tuned parameters; min 12 chars, max 128; generic errors; dummy verify; IP+email failure throttling; no password logging. |
| Sessions | Theft via XSS, fixation, CSRF, replay after logout | 256-bit tokens; SHA-256 hash at rest; HttpOnly/Secure/SameSite; new token each login; expiry + revocation; CSRF header + Origin; CSP; no localStorage tokens. |
| Heartbeat secret | Leak via proxy/access logs, git repos, emails, browser history; brute force | 256-bit random; hash at rest; one-time display; rotate; log path redaction in API and Caddy; never in emails/UI lists/metrics; TLS; rate limits. Accepted residual risk: capability URLs can be copied by anyone holding them. |
| Tenant isolation | IDOR / cross-user data access via guessed IDs | UUIDs; every query scoped by `user_id`; 404 for foreign IDs; integration tests covering every route. |
| Heartbeat abuse | Spam alerts, DB flooding, CPU exhaustion | Per-token + per-IP bounded LRU token-bucket limiters (in-process, per replica; residual risk documented); 64 KB body limits; execution/message caps; Caddy body cap/timeouts; per-user monitor cap default 100 enforced race-safely (M7). |
| Password reset abuse | Account enumeration, email bombing, token guessing/replay, session hijack | Generic `202` with `no-store`; per-email/per-IP throttling; 256-bit `cp_pw_` tokens hashed SHA-256 at rest; 30–60 min single-use expiry; user-row lock ordering; superseding cancels old tokens and pending reset emails; reset revokes all sessions and clears cookies; reset email bodies scrubbed on terminal states; logs/templates redact emails and tokens; Caddy access logs discarded; SPA strips `?token=` from history; reset email rows constrained to null monitor/incident. |
| Metrics exposure | Secret/tenant leakage, cardinality memory growth | Metrics only on internal port 9100, never published or proxied; GET/HEAD `/metrics` only; fixed bounded labels (route templates, normalized method, fixed enums); no IDs/emails/tokens/raw paths; tests assert label exclusion and unmatched-route collapse. |
| Alert spam / email relay | Inbox flooding, becoming a spam source | Recipient is always account email; per-monitor cooldown; incident dedupe; outbox retry cap; email content escaped; no user-provided headers; reset emails carry only a one-time reset link. |
| SQL injection | Data theft/modification | SQLAlchemy parameterized queries; no raw SQL string interpolation; whitelisted filters; strict Pydantic validation. |
| Validation / injection | Stored XSS in monitor name/failure message; SMTP header injection | React auto-escaping; HTML-escape in emails; CR/LF stripped from subjects; length limits; no `dangerouslySetInnerHTML`. |
| DoS on API | Pool exhaustion, long queries, unbounded keys | Statement/lock/pool timeouts; pagination max; batch limits; bounded TTL limiter; Caddy timeouts/body cap; DB indexes for all hot queries. |
| Concurrency bugs | Duplicate/lost alerts, wrong state | Monitor row lock ordering; SKIP LOCKED claim; partial unique open incident; dedupe_key unique; immutable terminal executions; targeted race tests. |
| Worker crash / SMTP failure | Lost alerts, stuck `sending` | Durable Postgres state + outbox; retry backoff; stale-lock reclaim; at-least-once email caveat documented. |
| Clock skew / DST | False late alerts | DB `now()` only; UTC `timestamptz`; client timestamps ignored; NTP operational requirement. |
| Secret/config leakage | DB/SMTP/session secrets in repo or logs | `.env` not committed, `.env.example` placeholders only; prod config validation and fail-fast; sanitized errors; structured logs exclude secrets. |
| Supply chain / container | Vulnerable deps, root container | Lockfiles, minimal pinned images, non-root containers, CI audit, minimal npm deps, no unnecessary services. |
| Deletion / privacy | Data lingering | Hard cascade delete; short retention windows (executions, sessions, rate-limit events, reset tokens, terminal notifications); logs exclude emails/messages/tokens; backups documented and operator-encrypted. |

Residual risks explicitly accepted for MVP: no MFA or email verification, single-user accounts, at-least-once email duplicate window, in-process heartbeat limiter is per replica with LRU eviction, metrics are process-local and rely on internal network isolation, single-host Compose is not highly available, backups are unencrypted logical dumps that operators must copy off-host and encrypt, no application-level field encryption. The M7 review with change-specific analysis is in [`threat-model.md`](threat-model.md).

---

## 7. Phased implementation plan (~7–10 working days)

Estimates assume focused full-time implementation with AI assistance; review turnaround is excluded. Every milestone ends with tests run and reported, a short design/security review, and a stop for approval before the next substantial milestone. Small, coherent commits; the project stays runnable after each milestone.

| Milestone | Est. | Scope | Exit criteria |
|---|---|---|---|
| **M0 — Setup & foundation** | Day 1 | Prerequisite: Docker Desktop. Git init, repo layout, `uv` lockfile, FastAPI skeleton, config validation, JSON logging/request IDs, error envelope, health endpoints, Postgres + Alembic wiring, Compose dev stack, pytest fixture against real Postgres, initial CI. | `docker compose up` starts API + DB; `/health/live` and `/health/ready` pass; one migration applies; baseline tests and CI pass. |
| **M1 — Auth & tenancy** | Days 1–2 | users/sessions migration; register/login/logout/me; Argon2id; session + CSRF cookies; auth rate limiting; security headers; auth and cross-site tests. | Auth flow works via TestClient and browser cookies; CSRF/throttle/cookie/expiry tests pass. |
| **M2 — Monitors & secrets** | Days 2–3 | monitors migration; CRUD, pause/resume, rotate, delete; validation; one-time heartbeat URL; secret hashing; tenant-scoped repository; cursor helper + tests. | CRUD + lifecycle tests, cross-tenant 404 tests, secret-never-returned/logged tests pass. |
| **M3 — Heartbeat engine & history** | Days 4–5 | executions migration; `start`/`success`/`fail`; idempotency/conflict rules; monitor locking; duration/message; paginated execution history; stats query. | State-machine tests for every transition; duplicate/conflict tests; concurrent same-monitor heartbeat test; no secret leak. |
| **M4 — Worker, detection & incidents** | Days 6–7 | incidents migration; worker runner with signals; due-sweep with SKIP LOCKED; late transitions/abandonment; alert policy/cooldown; pause/delete edge cases; incident history. | Grace/boundary tests; two-worker race test; restart recovery; no duplicate incidents/alerts; cooldown and recovery tests. |
| **M5 — Email notifications** | Days 7–8 | notifications outbox migration; SMTP sender + console dev backend; templates; retry/backoff; stale lock recovery; cancel on pause/delete; settings endpoint; alert/recovery tests with fake transport. | Failure, missed, recovery, retry, permanent-error, stale-lock, and cancellation tests pass; no email on silent incidents; HTML/header injection tests. |
| **M6 — React dashboard** | Days 8–9 | Vite + React + TS app; auth screens, dashboard summary, monitor create (one-time URL reveal), detail/edit, executions and incidents pagination, pause/resume/rotate/delete, notification settings; responsive CSS; Vitest tests; SPA served via Caddy. | User journey works end-to-end in Compose; typecheck, build, frontend tests pass; mobile-width smoke check. |
| **M7 — Production hardening & docs (delivered 2026-12-27)** | Day 10 | Password reset (outbox + tokens + UI), per-user monitor cap 100, heartbeat rate limiter, retention cleanup, Prometheus metrics, graceful shutdown, production Compose + Caddy (automatic HTTPS), migration/backup/restore runbook, threat-model review, README/docs, full CI. | Full suite + CI green; graceful-shutdown and retention tests pass; fresh-volume migration/rollback plan documented; backup/restore rehearsed locally. |

**After MVP (Phase 5, separate approval):** 1–2+ days for k6 scenarios, baseline measurements, bottleneck fixes, and a documented load-test report. AI failure analysis is a later optional phase and only after core reliability is reviewed.

**M0 prerequisites from you:** install Docker Desktop (WSL2 backend on Windows). No other install is required for M0–M7 except dev tooling chosen in M0 (`uv`); k6 can be installed before Phase 5.

---

## 8. Testing strategy

### Principles
- Tests run against **real PostgreSQL**, never SQLite (we rely on row locks, SKIP LOCKED, partial indexes, `timestamptz` semantics).
- No timing sleeps for schedule tests: set deadlines into the past via SQL or inject the DB time into worker functions, then run a sweep. Tests are deterministic and fast.
- Every bug found in review gets a regression test. No skipped tests silently; any skip must be explicit and justified.
- `pytest` + FastAPI `TestClient` (or `httpx` ASGI transport) for integration; separate DB sessions/threads for race tests. Migrations are exercised by the test DB setup. CI runs everything on every PR.

### Test layers
1. **Unit:** password/token hashing, CSRF sign/verify, interval/grace validation, duration/deadline arithmetic, cursor encode/decode, cooldown decision function, HTML/header escaping, rate-limiter eviction.
2. **API integration:**
   - Auth: register/login/logout/me, duplicates, invalid creds, expiry, revocation, cookie attributes, CSRF missing/mismatched, Origin checks, login throttling, dummy-hash timing path.
   - Monitors: validation bounds, edit/pause/resume/rotate/delete, 404 tenant isolation on every route, one-time URL, rotation invalidates old token, hard-delete cascade.
   - Heartbeat: each signal, fresh + duplicate + conflicting + abandoned executions, start/success/fail sequences, supplied vs computed duration, failure message validation, invalid/rotated token, paused behavior, response `no-store`.
   - History: cursor ordering/pagination across equal timestamps, status filters, limit caps, aggregates correct.
3. **Detection & incident tests (worker called directly or with short test poll interval):**
   - Never-run monitor becomes late exactly at created+interval+grace; grace respected; success just before deadline does not alert; success right after deadline produces missed + recovery; start does not move deadline; hung run abandoned; repeated sweep produces no duplicate; failed monitors are not reclassified; pause stops sweeps; resume resets clock; silent cooldown incidents; alerts disabled; late→fail keeps one incident; recovery sent only when alert was enqueued; alerts newly enabled mid-incident do not send retrospective mail.
   - Restart simulation: run sweep, discard worker objects, rerun; persisted late/outbox state works.
4. **Concurrency/race tests:** two concurrent terminal heartbeats with the same execution ID; two workers sweeping one due monitor; heartbeat vs worker at the deadline boundary; duplicate alert insert blocked by partial unique index/dedupe key; outbox claim by two workers. Assert one logical incident, one alert row, consistent final state.
5. **Outbox tests:** fake transport; transient failure → backoff and eventual send; permanent rejection → failed; max attempts; stale `sending` reclaim; pause cancels pending; delete cascade; email bodies contain no secrets and escape user content; failed email never crashes worker loop.
6. **Logging/metrics tests:** capture logs during heartbeat/auth flows and assert raw tokens/passwords/CSRF values/emails never appear; metrics labels exclude monitor IDs/tokens.
7. **Migration test:** `alembic upgrade head` from empty DB; autogenerate drift check (no pending diff); downgrade tested for the latest migration where practical.
8. **Frontend:** Vitest + React Testing Library for auth guard, dashboard rendering, create-monitor one-time secret warning/copy, history pagination, error states; `tsc --noEmit` and production build in CI. Full browser E2E is a manual smoke checklist in MVP.

### CI (GitHub Actions)
- Backend job with Postgres service: lint (`ruff`), format check, type check (mypy on core/services or pyright; decide in M0), `pytest` unit + integration, migration check (`alembic upgrade head` + `alembic check`).
- Frontend job: `npm ci`, typecheck, tests, build.
- Docker build job for backend and frontend images (no push in PR), plus Compose config validation (dev and production) and Caddyfile validation.
- Dependency audit on a schedule; no secrets in CI logs.

### Load testing (Phase 5, k6)
- **Scenarios:** heartbeat ingestion (mix start/success/fail, idempotent retries), monitor creation, execution-history retrieval, missed-job detection with large due queues, concurrent dashboard users, notification/outbox generation and delivery (fake/no-op SMTP transport to avoid real email).
- **Progression:** 100 → 500 → 1,000 req/s, then higher only if measurements and hardware justify it. Synthetic event volumes: 100K → 1M → 10M executions, with retention running as configured.
- **Correctness under load:** invariants checked (accepted heartbeats present once, no duplicate open incidents/alerts, final statuses correct), not just latency.
- **Measure and record:** throughput, p50/p95/p99 latency, error rate, CPU, memory, DB CPU/connections/locks, outbox/backlog age, detection lag, recovery time after worker/API restart, duplicate alerts, data correctness.
- **Report:** hardware, OS, Postgres settings, pool sizes, commit SHA, dataset/retention, k6 script, raw output. No benchmark numbers will be claimed until actually executed. Results and limitations go in `docs/load-testing.md`.

**Delivered (2026-12-27):** scripts in `loadtest/` and measured results in
[`docs/load-testing.md`](load-testing.md). The single-host development laptop saturates at
~83 req/s with one API process, so the 500/1,000 req/s and 100K–10M-execution tiers were not
reached; reads, writes, heartbeat ingest, limiter behavior, and worker lag were measured,
and pool exhaustion under load was identified as the failure mode to address.

---

## 9. Assumptions and decisions requiring approval

| # | Decision | Recommendation | Impact if changed |
|---|---|---|---|
| D1 | **Schedules** are interval + grace, not cron expressions; times are UTC; interval 10s–30d, grace 0–7d. | Approve | Adding cron/time zones needs a parser, DST rules, and a new due-date engine. |
| D2 | **State machine** as in §3.2–3.4: start does not extend the deadline; running executions are abandoned when late; failed monitors are not re-marked late; resume resets to pending. | Approve | Alternative semantics change alert timing and tests. |
| D3 | **One open incident + cooldown**: one failure/missed alert per incident, no reminders, silent incidents inside cooldown (default 300s), recovery only after an alerted incident. | Approve | Reminders or cooldown-aware delayed alerts add scheduling state. |
| D4 | **Heartbeat URL is a bearer secret shown only once** at create/rotate; only its hash is stored. Dashboard never lists it again. | Approve (strongest simple option) | If "view anytime" is required, store the token encrypted at rest with an app key and add an explicit reveal endpoint; that increases breach impact and needs key management. |
| D5 | **Auth uses opaque server-side session cookies + CSRF**, not JWT. Argon2id passwords. | Approve | JWT + refresh rotation adds signing keys and client token handling. |
| D6 | **Single-user accounts only** (no teams/orgs); each user has a monitor cap (default 100, configurable; delivered in M7). | Approve cap value | Teams require membership/roles and a broader authorization model. |
| D7 | **No email verification or MFA in MVP.** Password reset was added in M7 on request (outbox + hashed single-use tokens + forgot/reset UI; see §12). | Approve for private/beta use | Email verification/MFA add significant UI and recovery scope. |
| D8 | **Pause semantics:** heartbeats during pause are recorded but ignored for health/alerts; resume starts fresh as pending; pause closes incidents without recovery and cancels unsent emails best-effort. | Approve | Alternative: reject pings while paused (409), or preserve health state across pause. |
| D9 | **Notifications:** SMTP only, account email only, per-monitor toggle; cooldown is deployment config (default 300s); console backend only in development. | Approve | Slack/webhooks need separate integrations and retry semantics. |
| D10 | **Uptime definition:** 7-day terminal-run success rate = succeeded/(succeeded+failed+abandoned); missed incidents shown separately; raw executions retained 30 days by default. | Approve | Schedule-based uptime needs rollups/expected-slot accounting and longer retention. |
| D11 | **Stack/tooling:** PostgreSQL 17, Python 3.14-slim, SQLAlchemy 2 async + psycopg 3, Alembic, `uv` lockfile, React + TS + Vite, hand-written CSS, Caddy, one backend image run as API and worker. No Redis/Celery/OTel in MVP. | Approve | Python 3.13 fallback if a dependency blocks 3.14; Nginx instead of Caddy is fine. |
| D12 | **Deployment reference:** single-host Docker Compose + Caddy for HTTPS as the documented reference; managed Postgres recommended for real production. No HA/Kubernetes claims. | Approve, and tell me your target host/domain if you want Phase 4 tailored | A PaaS/serverless target changes image/proxy/migration guidance. |
| D13 | **Execution ID = UUID**, optional on requests, supplied by SDK for idempotency; generated server-side if omitted. Retrying without it can duplicate runs. | Approve | Arbitrary string IDs are possible but widen indexes and validation. |
| D14 | **Load testing is Phase 5**, after MVP approval; AI analysis is later and optional. | Approve | If a specific rps/event target is a hard launch gate, we should define hardware and pass/fail thresholds now. |

### What I need from you to proceed
1. Approve the plan, or list changes to D1–D14 (especially **D4 one-time URL**, **D7 password reset**, **D8 pause behavior**, and **D10 uptime definition**).
2. Confirm Docker Desktop can be installed for local Postgres/Compose.
3. Then I will start **M0 only**: repository setup, foundation, health checks, migrations baseline, tests, and CI — and stop for your review before M1.

---

## 10. Post-approval addendum (2026-12-16)

- Plan approved. Docker Desktop and `uv` are operational; M0 foundation is delivered for review in `docs/milestones/m0-foundation.md`.
- **D15 — machine/IP binding (requested after approval).** A source IP cannot prove that
  a cron job ran on a particular machine. NAT/cloud egress shares IPs, dynamic IPs change,
  proxies/load balancers hide the client, and another process on the same host can send the
  heartbeat. IP binding is therefore **not** authentication or execution proof; the heartbeat
  secret remains the credential.
  - Approved optional enhancement for M3: per-monitor **source CIDR allowlist**, default
    empty (allow all), opt-in per monitor. Validate IPv4 and IPv6 CIDRs; enforce after token
    lookup and before state changes; require an explicit trusted-proxy configuration before
    honoring `X-Forwarded-For` (M1 adds `TRUSTED_PROXY_CIDRS`); return a generic 403 for
    disallowed sources; show a dashboard warning about dynamic IPs and shared NAT.
  - Do not store raw source IPs long-term unless needed for a user-visible audit feature;
    treat them as personal data, with retention/redaction rules.
  - Stronger machine proof would require per-machine mTLS/TPM-style attestation. That is
    disproportionate for this MVP and would add certificate lifecycle management.
  - Decision: **approved for implementation in M3.** It can be added without changing the
    heartbeat token or execution-state model. It remains defense-in-depth, not proof that a
    job executed on a particular machine.

## 11. M1 delivery (2026-12-16)

- Auth and tenancy are delivered for review in
  [`docs/milestones/m1-auth.md`](milestones/m1-auth.md): `users`, `sessions`, and
  `rate_limit_events`; register/login/logout/me; Argon2id; opaque sessions; signed
  double-submit CSRF; Origin/Referer validation; race-safe Postgres throttling; trusted-proxy
  parsing; body/security-header hardening; and log redaction.
- Verification was run against PostgreSQL 17 and the Compose API: 60 backend tests pass,
  Ruff passes, `alembic check` reports no drift, migration `0002_auth` downgrades and
  re-applies, and real HTTP checks cover cookies, CSRF, revocation, and body limits. The
  first GitHub Actions run (49625108378) completed successfully, including the Docker build.
- The trusted-proxy parsing (`TRUSTED_PROXY_CIDRS`) added in M1 is the prerequisite for the
  M3 source-CIDR allowlist.
- Next milestone: **M2 only** (monitor CRUD, one-time heartbeat URL, secret hashing, tenant-
  scoped repository tests). No M2 work has started.

## 12. M7 delivery (2026-12-27)

- M7 is delivered for review; detailed implementation, trade-offs, verification evidence,
  and limitations are in [`milestones/m7-hardening.md`](milestones/m7-hardening.md). The
  change-specific security review is in [`threat-model.md`](threat-model.md) and operations
  procedures in [`runbook.md`](runbook.md).
- Scope delivered in M7 (beyond the original §7 row, per user request to include all
  remaining hardening in one pass):
  - **Password reset end to end**: `POST /api/v1/auth/forgot-password` (generic 202,
    per-email/per-IP throttling) and `POST /api/v1/auth/reset-password` (single-use hashed
    `cp_pw_` token, 45-minute default TTL, session revocation, pending reset-email
    cancellation/scrubbing), reset email via the existing transactional outbox
    (`notifications.kind = 'password_reset'`, nullable monitor/incident target with a new
    check constraint), logs/templates/outbox errors redacting reset tokens and emails, and
    frontend "Forgot password?" → forgot/reset pages with tests.
  - **Per-user monitor cap**: `MAX_MONITORS_PER_USER` default 100, enforced under a user
    row lock in the creation transaction; `409 monitor_limit_reached` with the limit in
    details; concurrent-creation race test.
  - **Heartbeat rate limiter**: per-token (SHA-256 key) and per-IP (HMAC key) bounded
    LRU in-process token buckets, 429 `rate_limited` with `Retry-After`, defaults and
    tests; per-replica residual risk accepted.
  - **Retention cleanup**: worker loop deleting executions older than
    `EXECUTION_RETENTION_DAYS` (30), expired sessions, rate-limit events older than 24 h,
    and expired/stale reset tokens in 5,000-row batches (max 20 batches per resource/run),
    with retention metrics/logs.
  - **Prometheus metrics**: stdlib-only registry + internal HTTP server on port 9100
    (GET/HEAD `/metrics` only, never published/proxied), route-template labels, no
    IDs/emails/tokens, API and worker metrics, tests.
  - **Graceful shutdown hardening**: API readiness drains before uvicorn shutdown with
    bounded `GRACEFUL_SHUTDOWN_SECONDS`; worker releases claimed-unsent outbox rows, stops
    loops, and disposes servers/engines.
  - **Production deployment**: `docker-compose.prod.yml` (required secrets, no published
    DB/API/metrics ports, only Caddy 80/443, pinned network, healthchecks, log rotation,
    migration gate) and `frontend/Caddyfile.prod` (automatic HTTPS via
    `CRONPULSE_DOMAIN`, HSTS, security headers, 64 KiB body cap, proxy timeouts, discarded
    access logs, loopback health response).
  - **Operations/docs/CI**: `deploy/backup.sh` and `deploy/restore.sh` with local
    backup/restore rehearsal, `docs/runbook.md` (migration/rollback/fresh volume/backup/
    restore/metrics/graceful shutdown/secret rotation/incidents), threat-model review,
    README updates, and CI additions (Alembic upgrade + drift check on a fresh service DB,
    Compose config validation for both stacks, Caddyfile validation). Migration
    `0007_password_reset` adds reset tokens, nullable notification targets with the
    consistent-target check, and the rate-limit event retention index.
- Local verification performed before commit: backend `ruff check`/`ruff format --check` clean and **244 tests passed**; frontend typecheck
  clean, **32 tests passed** (10 files), production build succeeded; `alembic check` clean,
  `0007_password_reset` downgraded and re-applied, and fresh-volume upgrade through all
  seven revisions verified; dev Compose end-to-end checks passed (forgot/reset via console
  outbox email, session revocation, old password rejected/new accepted, reuse rejected,
  log/metrics secret checks, heartbeat 429 burst, retention smoke); backup/restore
  rehearsal passed (checksum and refusal checks included); production Compose config/Caddy
  validation and local HTTPS smoke passed. Full CI results are recorded in the M7 milestone
  document.
- Phase 5 k6 load testing was executed after M7; see §13.

## 13. Phase 5 load testing delivery (2026-12-27)

- Phase 5 was executed on request. Scripts live in `loadtest/` (`seed.py`,
  `heartbeat.js`, `reads.js`, `writes.js`, `run.ps1`, `summarize.py`) and the measured
  report is [`docs/load-testing.md`](load-testing.md). k6 v2.4.0 ran from the
  `grafana/k6` image against the Compose stack.
- Measured on one development laptop (Ryzen 7 260, 8C/16T, Docker Desktop, PostgreSQL
  17.12, one API process, pool 10+10): heartbeat ingest was stable at 40 it/s
  (≈60 req/s, p95 47 ms in the clean run, zero errors); the system saturated at
  ~83 req/s (p95 ≈ 5.6–6.0 s, HTTP 500 pool-checkout timeouts, API at ~100 % of one
  core, PostgreSQL < 30 %). Authenticated reads at 80 req/s had p95 22 ms and
  monitor create/delete at 20 req/s had p95 39 ms, both error-free. The default
  heartbeat limiter admitted exactly 719 requests in the first minute (120 burst +
  600/min refill). Worker detection lag and outbox backlog stayed at zero.
- The 500/1,000 req/s tiers and 100K–10M-execution datasets were not reached on this
  hardware; the report records that limitation. First follow-up identified: scale
  API processes/replicas before the database, and turn pool-checkout timeouts into a
  retryable 503 instead of a 500.
