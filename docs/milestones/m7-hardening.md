# M7 — Production hardening, password reset, and deployment docs

> Status: **Delivered for review.**
> Date: 2026-12-27 (implementation began 2026-12-26)
> Scope: password reset end to end (outbox email, single-use hashed tokens, API, forgot/
> reset UI), race-safe per-user monitor cap default 100, bounded heartbeat rate limiting,
> batched retention cleanup, internal Prometheus metrics, graceful shutdown hardening,
> production Compose + Caddy HTTPS edge, backup/restore scripts, migration/rollback/backup
> runbook, threat-model review, README/plan updates, and CI validation. Phase 5 k6 load
> tests remain separate and were not started.

## What was implemented

### 1. Password reset end to end

**Backend API**

- `POST /api/v1/auth/forgot-password` (`{email}`) → `202` with the generic message
  `"If an account exists for that email, password reset instructions have been sent."`
  for both known and unknown emails, `Cache-Control: no-store`, and no account
  enumeration. Unknown emails still consume per-email/per-IP throttle slots.
- `POST /api/v1/auth/reset-password` (`{token, password}`) → `204`, clears auth cookies,
  updates the Argon2id password hash, marks all unused reset tokens for the account used,
  revokes all sessions, and cancels/scrubs pending reset emails. Logins are not started
  automatically. Malformed, unknown, expired, reused, or superseded tokens return the same
  `400 invalid_reset_token` message.
- Password validation matches registration (12–128 characters, non-whitespace required).
- Tokens are `cp_pw_` + 43 URL-safe characters from 32 random bytes (256 bits), stored only
  as SHA-256 hashes in `password_reset_tokens` (`token_hash` unique). TTL defaults to 45
  minutes (`PASSWORD_RESET_TTL_MINUTES`, allowed 30–60).
- Lock order is user row → reset token rows for both issuance and confirmation, preventing
  races and deadlocks. Requesting a new reset deletes previous unused tokens for that user;
  confirmation locks the user then the presented unused/unexpired token row.
- Throttling (`AUTH_RATE_WINDOW_SECONDS`, default 900 s): forgot per-email 3, forgot per-IP
  10, reset per-IP 10; all return `429 rate_limited` with `Retry-After`.
- The public auth routes remain CSRF-exempt (no session) but still enforce
  `Origin`/`Referer` validation through `validate_origin` when those headers are present;
  normal browser origins are covered by tests.
- Reset emails are queued through the existing transactional `notifications` outbox with
  `kind = 'password_reset'`, `monitor_id = NULL`, `incident_id = NULL`, and dedupe key
  `password_reset:{token_hash_hex}`. Migration `0007_password_reset` makes
  `monitor_id`/`incident_id` nullable, adds check constraint
  `ck_notifications_target_consistent` (reset rows have both NULL; incident kinds require
  both), extends the kind check, creates `password_reset_tokens`, and adds
  `ix_rate_limit_events_occurred_at` for retention.
- Reset email templates are plain text + escaped HTML with a clear expiry/one-time warning
  and no user-controlled content in headers. Stored `body_text`/`body_html` are cleared when
  the reset email is sent, permanently failed, cancelled (superseded or password reset),
  or terminally stale-lock failed. Outbox error strings and JSON logs redact emails and
  `cp_pw_*` tokens; `cp_pw_*` was added to the logging redaction patterns.
- Frontend: "Forgot password?" link on sign-in, `/forgot-password` page (generic success
  state and rate-limit error display), `/reset-password` page (password/confirm validation,
  success state, invalid/expired/missing token states, offers a fresh link). The reset page
  reads the token once into React state and removes `?token=` from the address bar and
  history via `history.replaceState`; it remains reachable while signed in or anonymous,
  and the API client exempts forgot/reset paths from the global unexpected-401 handler.

### 2. Per-user monitor cap

- `MAX_MONITORS_PER_USER` defaults to **100** (config range 1–10,000) and is documented in
  `.env.example`, Compose files, and README.
- Monitor creation locks the owner's `users` row (`FOR UPDATE`) and counts the owner's
  monitors in the same transaction; concurrent creations for one user serialize on that
  row. At the cap the API returns `409 monitor_limit_reached` with `details: {"limit": N}`.
- Deleting a monitor frees capacity immediately; existing monitors keep running if the cap
  is lowered. Tests cover creation at the limit, delete freeing capacity, default config
  value, and concurrent creations at the boundary.

### 3. Heartbeat rate limiting

- New `app/services/heartbeat_rate_limit.py`: `TokenBucketLimiter` + `HeartbeatRateLimiter`.
  Each API process keeps two LRU-bounded maps (`OrderedDict`): per-token and per-IP token
  buckets. Token keys are `SHA-256(token).hex()`; IP keys use
  `rate_limit_key(APP_SECRET_KEY, action="heartbeat_ip", value=client_ip)` (HMAC-SHA256).
  Raw tokens and IPs are not retained in limiter state.
- Defaults: token burst 30, refill 120/min (`HEARTBEAT_TOKEN_BURST`,
  `HEARTBEAT_TOKEN_RATE_LIMIT_PER_MINUTE`); IP burst 120, refill 600/min
  (`HEARTBEAT_IP_BURST`, `HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE`); max keys per map 10,000
  (`HEARTBEAT_RATE_LIMIT_MAX_KEYS`, minimum 100).
- Both buckets are checked before database work (client IP resolution still happens so the
  IP key is correct). Denied requests do not consume tokens, return `429 rate_limited` with
  `Cache-Control: no-store`, `Retry-After` (whole seconds, minimum 1), and
  `details.retry_after_seconds`, and increment
  `cronpulse_heartbeats_total{signal=...,result="rate_limited"}`.
- Unit/integration tests cover burst/refill, key isolation, LRU eviction and recency,
  invalid config, opaque key derivation, token and IP limiting through HTTP, 429 headers,
  and bounded map size. Per-replica residual risk is documented and accepted (no Redis).

### 4. Retention cleanup

- New `app/worker/retention.py` plus a third worker loop (`detector`, `outbox`,
  `retention`) that runs on startup and every `RETENTION_INTERVAL_SECONDS` (default 3600;
  allowed 10–86,400).
- Deletes in bounded ID batches of `RETENTION_BATCH_SIZE = 5000`, each batch in its own
  transaction (max 20 batches per resource per run):
  - executions with `started_at < now() - EXECUTION_RETENTION_DAYS` (default 30; 1–365) —
    indexed by `started_at`;
  - sessions with `expires_at < now()`;
  - rate-limit events with `occurred_at < now() - 24 hours` — new index added in 0007;
  - password-reset tokens expired or used more than 24 hours ago.
- Terminal notification pruning remains in the outbox loop (5,000-row limit per pass).
- Logs `retention cleanup completed` with per-resource counts when anything was deleted;
  increments `cronpulse_retention_deleted_total{resource=...}`.
- Tests cover cutoff behavior, batch/max-batch limits, configurable execution retention,
  explicit `now`, worker retention loop execution + clean stop, and token cleanup.

### 5. Prometheus metrics

- New stdlib-only registry `app/core/metrics.py` (counters, gauges, histograms; fixed metric
  names/label sets; escaped label rendering; thread-safe) and a minimal asyncio HTTP/1.1
  server `app/core/metrics_server.py` bound to `METRICS_HOST:METRICS_PORT` (default
  `0.0.0.0:9100`). Both API and worker start it when `METRICS_ENABLED=true`; `port=0` is
  supported for ephemeral test binding. No new dependency was added.
- Server contract: only `GET`/`HEAD /metrics` (others 404/405 with `Allow: GET, HEAD`),
  `text/plain; version=0.0.4; charset=utf-8`, `Cache-Control: no-store`, 8 KiB request
  header cap, 64 header lines, 5-second read timeout, `Connection: close`. It never crashes
  the host process on bad requests.
- Metrics: `cronpulse_http_requests_total{method,route,status}`,
  `cronpulse_http_request_duration_seconds{method,route}` (bucket/sum/count),
  `cronpulse_heartbeats_total{signal,result}`, `cronpulse_monitors_due_backlog`,
  `cronpulse_detection_lag_seconds`, `cronpulse_notifications_enqueued_total{kind}`,
  `cronpulse_notifications_delivery_total{result}`, `cronpulse_outbox_pending`,
  `cronpulse_outbox_oldest_pending_age_seconds`,
  `cronpulse_db_pool_connections{state}` (`checked_out`, `checked_in`, `overflow` clamped
  ≥0, `size`; refreshed at scrape time), and
  `cronpulse_retention_deleted_total{resource}`.
- Cardinality/secret safety: HTTP route labels use FastAPI route templates (for example
  `/api/v1/hb/{token}/success`, `/api/v1/monitors/{monitor_id}`), unknown/method-not-allowed
  requests collapse to `route="unmatched"`, methods normalize to known verbs or `OTHER`;
  labels never include tokens, emails, user/monitor IDs, raw paths, or query strings.
  Tests assert label exclusion and cardinality bounds, server contract, internal-port-only
  exposure, disable flag, HTTP/heartbeat/worker metrics, and DB pool gauges.
- Production Compose and dev Compose never publish 9100; production Compose `expose`s it
  only for internal scraping and Caddy has no route to it.

### 6. Graceful shutdown hardening

- API (`app/__main__.py`): `CronPulseServer(uvicorn.Server)` overrides `handle_exit` to set
  `app.state.shutting_down = True` before uvicorn drains; `/health/ready` immediately returns
  `503` with `{"checks": {"shutdown": "in_progress"}}`. Uvicorn runs with
  `timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS` (default 20), `access_log=False`,
  `server_header=False`, `date_header=False`, `proxy_headers=False`, and the app's
  trusted-proxy middleware remains the only `X-Forwarded-For` parser. Lifespan shutdown
  stops the metrics server and disposes the DB engine.
- Worker (`app/worker/__main__.py` + `runner.py`): signal handlers set `stop_event`; the
  detector, outbox, and retention loops stop between iterations; in-flight outbox dispatch
  releases claimed-but-unsent rows back to `pending` (decrementing `attempts`), logs the
  release, and stops; metrics server and engine dispose on exit. Stale-lock recovery still
  covers hard crashes.
- Production Compose gives `api` and `worker` a 30-second `stop_grace_period` (margin over
  default SMTP timeout 10 s and graceful drain 20 s), `web` 10 s, and healthchecks for `db`,
  `api`, and `web`.

### 7. Production Compose and Caddy HTTPS edge

- `docker-compose.prod.yml` (project `cronpulse-prod`) is a standalone single-host stack:
  `db` (PostgreSQL 17-alpine, named volume `cronpulse_pgdata`, no init test-database mount,
  `pg_isready` healthcheck), `migrate` (one-shot `alembic upgrade head`, gates api/worker),
  `api`, `worker`, and `web` (Caddy).
- Required interpolation variables (Compose fails fast with `:?` if missing):
  `APP_SECRET_KEY`, `APP_BASE_URL`, `CRONPULSE_DOMAIN`, `POSTGRES_PASSWORD`, `SMTP_HOST`,
  `SMTP_FROM_EMAIL`. The stack forces `APP_ENV=production`, `EMAIL_BACKEND=smtp`,
  `SMTP_SECURITY=starttls` default, exposes metrics internally (`9100`), sets
  `TRUSTED_PROXY_CIDRS` to the pinned Compose subnet `172.29.0.0/24`, and rotates container
  JSON logs (`10m` × 5 per service).
- Only `web` publishes host ports: `80/tcp`, `443/tcp`, `443/udp`. `db`, `api`, `worker`,
  and `migrate` publish nothing.
- `frontend/Caddyfile.prod`:
  - automatic HTTPS for `{$CRONPULSE_DOMAIN}` (ACME, HTTP→HTTPS redirects on port 80);
  - `log { output discard }` so access logs (which would contain reset `?token=` query
    strings and heartbeat URL paths) are never written; Caddy startup/error logs remain;
  - HSTS `max-age=31536000; includeSubDomains`, `X-Content-Type-Options: nosniff`,
    `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`,
    removes `Server`; SPA `handle` adds a tight CSP (`default-src 'self'`, `script-src
    'self'`, `style-src 'self'`, `frame-ancestors 'none'`, etc.) without overriding API
    CSP headers;
  - `request_body { max_size 64KB }`, zstd/gzip encoding, reverse proxy to `api:8000` for
    `/api/*` and `/health/*` with dial/response/read/write timeouts and `-Server` upstream;
  - loopback-only health listener `http://127.0.0.1:8081` responding `200 ok` on
    `/health/live` for the Docker healthcheck (not published);
  - named volumes `cronpulse_caddy_data` and `cronpulse_caddy_config` persist certificates
    and Caddy config.
- The development `docker-compose.yml` `web` service still uses `frontend/Caddyfile` on
  `http://localhost:8000`; it now also passes the new M7 settings through to API/worker.

### 8. Backup/restore scripts, runbook, threat model, CI

- `deploy/backup.sh`: POSIX bash with `set -euo pipefail`, repo-root resolution,
  `COMPOSE_FILE` (default `docker-compose.prod.yml`), optional `COMPOSE_ENV_FILE`, output
  directory (default `backups/`, gitignored), runs `pg_dump --format=custom --compress=9
  --no-owner --no-privileges` inside the running `db` container, verifies with
  `pg_restore --list` before publishing, writes `cronpulse-<UTC>.dump` (mode `600`) and a
  `sha256` sidecar, supports optional `BACKUP_RETENTION_DAYS` pruning.
- `deploy/restore.sh <dump> [target-database]`: verifies checksum sidecar when present and
  `pg_restore --list` readability before touching the database, refuses to overwrite the
  live `POSTGRES_DB` without `CONFIRM_RESTORE=yes`, creates a named target database when
  missing (for non-destructive rehearsal), restores with `--no-owner --no-privileges
  --clean --if-exists --single-transaction`, and prints the restored `alembic_version`.
- `docs/runbook.md`: topology/exposure, secrets, first deploy, migration/upgrade and
  rollback (with the `0007_password_reset` downgrade data-loss warning), fresh-volume
  install, health/metrics/logging catalogue and suggested alerts, backup schedule/restore
  procedure with rehearsal evidence, retention reference, password-reset operations,
  graceful shutdown/restarts, heartbeat limiter operational notes, monitor cap, secret
  rotation, and incident checklist.
- `docs/threat-model.md`: full M7 threat-model and security review (assets/trust
  boundaries, 21-row threat catalogue, change-specific password-reset/cap/limiter/
  retention/metrics/production/backup analysis, residual risks accepted for MVP).
- CI additions: backend job now runs `uv run alembic upgrade head` + `uv run alembic check`
  after tests; docker job validates both Compose files with required env and validates both
  Caddyfiles (`caddy validate --adapter caddyfile`) using the built frontend image.

## Verification evidence

### Backend

From `backend/` on Windows with Python 3.14/uv against PostgreSQL 17:

```text
uv run ruff format --check .   # 111 files already formatted
uv run ruff check .            # All checks passed!
uv run pytest -q               # 244 passed in 87.04s (0:01:27)
uv run alembic current         # 0007_password_reset (head)
uv run alembic check           # No new upgrade operations detected.
```

M7 adds 40 backend tests to M6's 204 (total 244), covering password reset, monitor cap,
heartbeat limiter, retention, metrics, config/logging/security/health changes.

Migrations:

- Dev database upgraded `0006_notifications` → `0007_password_reset`, then downgraded to
  `0006_notifications` (deleting `password_reset` notification rows as documented) and
  re-upgraded to `0007_password_reset`; `alembic check` reported no pending operations.
- Fresh-volume rehearsal: temporary `postgres:17-alpine` container (`cronpulse_fresh`,
  host port 55432); `alembic upgrade head` applied `0001_baseline` through
  `0007_password_reset` in order, `alembic check` reported no new operations, current
  revision was `0007_password_reset`, and `password_reset_tokens` existed.

### Frontend

From `frontend/` with Node 24 / npm 11:

```text
npm run typecheck              # tsc --noEmit, clean
npm test                       # 10 files, 32 tests passed (7.15s)
npm run build                  # built in 272ms
  dist/index.html                   0.59 kB │ gzip:  0.36 kB
  dist/assets/index-3pXkPBg1.css   15.77 kB │ gzip:  4.16 kB
  dist/assets/index-DIwub9kT.js   315.37 kB │ gzip: 94.52 kB
```

M7 adds 6 frontend tests and one test file (`pages/PasswordReset.test.tsx`, 5 tests) plus
CSRF/auth-exemption coverage in `api/client.test.ts`: forgot link/flow and generic success,
rate-limit error, reset token read + URL strip + validation + success, invalid/expired token
error with fresh-link path, and missing-token state.

### Dev Compose end-to-end rehearsal

Stack: `docker compose up -d --build --remove-orphans` (db healthy, migrate exited 0,
api healthy, worker running, web healthy) against the local PostgreSQL 17 volume with
`EMAIL_BACKEND=console`. A Python HTTP script exercised real requests through
`http://localhost:8000`:

- Registered a fresh account, verified `/api/v1/auth/me`, checked `/`,
  `/forgot-password`, and `/reset-password?token=cp_pw_example` returned the SPA shell
  with CSP and without HSTS in development.
- Created a monitor with CSRF/no-store checks; sent 45 rapid heartbeats to its URL: 31
  accepted (`200`), 14 rate-limited (`429`), with `error.code == "rate_limited"`,
  `Retry-After` ≥ 1, `Cache-Control: no-store`.
- Forgot password for the known account and a nonexistent account both returned identical
  `202` generic JSON with `Cache-Control: no-store`; the worker console transport rendered
  the reset email and the `cp_pw_...` link was extracted from `docker compose logs worker`.
- Completed reset with a new password: `204`, auth cookies cleared; existing session
  `/auth/me` became `401`; login with the old password failed `401`; login with the new
  password succeeded `200`; replaying the same reset token returned
  `400 invalid_reset_token`.
- Checked `api` logs contained no reset token, email address, heartbeat token, `cp_pw_`,
  or `cp_hb_`; worker logs contained no `cp_hb_`.
- Scraped internal metrics inside the API container
  (`http://127.0.0.1:9100/metrics`): present
  `cronpulse_heartbeats_total{signal="success",result="rate_limited"}`,
  `cronpulse_http_requests_total`, histogram buckets, and
  `cronpulse_db_pool_connections`; absent email, heartbeat token, monitor UUID, reset
  token, new password, `cp_hb_`, and `cp_pw_`. Port 9100 was unreachable on the host.
- Inserted an execution aged 45 days, invoked `run_retention` in the API container, and
  observed `RetentionResult(executions_deleted=1, sessions_deleted=0,
  rate_limit_events_deleted=0, password_reset_tokens_deleted=0)`.

### Backup and restore rehearsal

Run with Git Bash against the local dev Compose stack (`COMPOSE_FILE=docker-compose.yml`):

- `deploy/backup.sh backups-rehearsal` produced a 38,539-byte custom-format dump with a
  `.sha256` sidecar; `pg_restore --list` succeeded.
- `deploy/restore.sh <dump>` without a target database and without `CONFIRM_RESTORE=yes`
  refused (exit 1) and left the live database untouched.
- `deploy/restore.sh <dump> cronpulse_restore_check` created the scratch database, restored
  schema revision `0007_password_reset`, and matched source counts (11 users / 12 monitors
  at rehearsal time). A second restore into the same scratch database succeeded
  (`--clean --if-exists`), and the latest sent password-reset notification row had empty
  body columns after restore (scrubbed).
- A tampered dump copy with the original checksum sidecar was rejected with a checksum
  mismatch before touching the database.
- Scratch database `cronpulse_restore_check` was dropped and `backups-rehearsal/` removed;
  `backups/` was added to `.gitignore`.

### Production Compose and edge smoke

- `docker compose -f docker-compose.prod.yml config --quiet` passed with dummy required
  env values; validation printed only `web` host-published ports (80, 443/tcp, 443/udp)
  and internal `expose: 9100` for api/worker. Empty/missing required env caused
  `config --quiet` to fail fast mentioning `APP_SECRET_KEY`.
- `caddy validate --adapter caddyfile` passed for both the dev and production Caddyfiles
  (`Valid configuration`).
- Started the production stack with a temporary dummy env file (`CRONPULSE_DOMAIN=localhost`
  so Caddy used its local issuer over self-signed TLS, `APP_BASE_URL=https://localhost`,
  dummy SMTP host/from, all services healthy) and ran HTTPS checks with a local script:
  - HTTP port 80 → `301`/`308` redirect to `https://localhost/health/live`;
  - HTTPS `/` returned the SPA with `Strict-Transport-Security: max-age=31536000;
    includeSubDomains`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
    `Referrer-Policy: no-referrer`, CSP present, and no `Server` header;
  - `/health/ready` returned `200` with database/migrations `ok`;
  - register returned `201` with `__Host-cronpulse_session` (`Secure`, `HttpOnly`,
    `SameSite=lax`, `Path=/`, no `Domain`) and `__Host-cronpulse_csrf` (`Secure`, `Path=/`);
    `/auth/me` `200`; monitor create with CSRF header `201`;
  - `/reset-password?token=cp_pw_...` deep link returned the SPA shell and the token/route
    was absent from both `web` and `api` container logs (hosting smoke did not submit a
    production reset because SMTP was a dummy host);
  - internal metrics in the API container contained HTTP/DB-pool metrics and no email,
    monitor ID, or reset token;
  - host ports 5432 and 9100 were refused; stack removed afterward with `down -v`.
- Note: the local smoke used Caddy's localhost issuer; public ACME issuance requires real
  DNS/host ports and is documented in the runbook rather than exercised in CI.

### CI

- GitHub Actions workflow now runs backend Alembic upgrade + drift check, Compose config
  validation (dev and prod), and Caddyfile validation in addition to existing lint,
  format, backend/frontend tests, build, and image builds.
- Run
  [`50079230457`](https://github.com/amaankhan4/cronpulse/actions/runs/50079230457)
  on `master` (`dfc3b7e`) completed successfully: **Backend quality and tests** (lint,
  format check, 244 tests against PostgreSQL 17, Alembic upgrade + drift check),
  **Frontend quality and tests** (typecheck, 32 Vitest tests, production build), and
  **Container image builds** (backend and frontend images, Compose config validation for
  both stacks, Caddyfile validation).

## Important decisions and trade-offs

1. **Reuse the notifications outbox for password reset.** One durable delivery path gives
   retries, backoff, stale-lock recovery, and redaction for free. Making
   `monitor_id`/`incident_id` nullable required a new consistency check constraint in
   migration 0007; the downgrade deletes reset-email rows (documented data-loss warning)
   because they cannot satisfy the old NOT NULL columns. Reset bodies are scrubbed on
   terminal states so the plaintext token does not linger in the delivery log.
2. **SHA-256 (not Argon2) for reset tokens.** Tokens are 256-bit random secrets, not
   low-entropy passwords; SHA-256 allows fast lookup while keeping only a hash at rest.
   Session and heartbeat tokens follow the same pattern; passwords remain Argon2id.
3. **Generic forgot-password response even for known accounts.** This prevents account
   enumeration, including for requests when SMTP fails; users get delivery/expiry guidance
   in the email and runbook support path instead. Unknown-email requests still consume
   throttling so timing/side channels do not bypass rate limits.
4. **User-row lock ordering for reset issuance/confirmation.** Serializing on the user row
   first (then token rows) makes "latest link wins" and single-use guarantees race-safe
   without deadlock against other account operations.
5. **Superseding cancels pending reset emails and bodies.** Only the newest link stays
   usable, and stale plaintext tokens are removed from pending/sending rows when a newer
   reset is requested or a reset completes; delivery outcome updates are conditional on the
   row still being `sending` so cancellation wins.
6. **No Redis or new dependencies for heartbeat limiting.** Per-process LRU token buckets
   meet the single-host reference deployment and keep operations simple. The cost is
   documented: N API replicas multiply effective limits, and LRU eviction can reset an idle
   key. A shared limiter is a future measured need, not added speculatively.
7. **Monitor cap enforced by row lock, not an advisory count.** Serializing creation on the
   owner's user row makes the cap exact under concurrency with a single existing table lock
   pattern; deletion naturally frees capacity.
8. **Stdlib-only metrics registry and separate internal server.** Avoids a runtime
   dependency and keeps `/metrics` off the public API. Trade-off: no built-in Python
   process/GC metrics (use container/host monitoring) and counters are per-process/in-memory
   (resets on restart; scrape API and worker separately).
9. **Bounded retention batches over one big delete.** Committing 5,000-row batches caps
   lock/transaction size at the cost of potentially needing multiple runs for very large
   backlogs (max 100,000 rows per resource per run). Concurrent workers can safely duplicate
   deletion work.
10. **Production Compose is deliberately fail-fast and single-host.** Required `${VAR:?}`
    interpolation plus production settings validation rejects missing/insecure config;
    only Caddy publishes ports; DB/metrics stay internal. This is a reference deployment, not
    HA or zero-downtime, and nodes may conflict with `172.29.0.0/24` (documented override).
11. **Discard Caddy access logs in production.** Reset links carry `?token=` and heartbeat
    URLs carry the token in path; discarding proxy access logs avoids persisting them while
    API application logs already use templates/redaction. Operational visibility relies on
    API/worker logs, metrics, healthchecks, and Caddy error logs.
12. **Backup/restore scripts stay logical and unencrypted.** Custom-format `pg_dump` with
    archive verification and checksum sidecars is portable and easy to rehearse; encryption,
    scheduling, and off-host copies remain operator responsibilities documented in the
    runbook. Restores require explicit confirmation for the live DB and use a single
    transaction.

## Known limitations and follow-ups

- No email verification, MFA, account deletion, teams/RBAC, or audit log. Password reset
  trusts control of the account email inbox.
- Heartbeat rate limiting is in-process per API replica (effective limits multiply across
  replicas; LRU eviction resets idle keys). Auth and reset throttling are PostgreSQL-backed
  and shared across replicas.
- Metrics are process-local and in-memory, cover application/DB-pool/outbox/detection/
  retention state but not host CPU/memory, and no Prometheus/Grafana stack is bundled.
- The production stack is single-host with no HA/zero-downtime restart. Caddy's automatic
  HTTPS was validated with a localhost issuer in the smoke test, not a public ACME
  challenge; operators need DNS and ports 80/443 reachable from the internet.
- The worker has no HTTP healthcheck (supervised by `restart: unless-stopped` and observed
  via logs/metrics). There is no dead-man alert for a worker that is down but API healthy.
- Backups are unencrypted custom-format dumps created by script; off-host encrypted
  storage, scheduling, and periodic restore drills are manual operator tasks.
- SMTP delivery remains at-least-once; duplicate email is possible after SMTP acceptance
  before the `sent` update.
- Dashboard updates are polled, not real-time; the Playwright browser smoke script is not
  committed (manual smoke per plan).
- Phase 5 k6 load tests, recorded hardware, and performance report have not been started.
