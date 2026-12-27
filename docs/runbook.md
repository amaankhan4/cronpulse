# CronPulse Production Runbook

This runbook covers deploying, migrating, monitoring, backing up, and restoring the
single-host production reference stack in [`docker-compose.prod.yml`](../docker-compose.prod.yml).
For local development, see the [README](../README.md). For the security review, see
[`threat-model.md`](threat-model.md).

> Scope: one Docker host running PostgreSQL, the API, the worker, and Caddy. This is a
> reference deployment, not a highly available multi-host setup. The worker and API are
> stateless apart from PostgreSQL and the in-process heartbeat limiter/metrics, so they can
> be restarted independently; PostgreSQL is the only stateful service.

## 1. Topology and network exposure

```text
Internet ──80/443(tcp), 443(udp)──► web (Caddy, non-root, automatic HTTPS)
                                      │ /api/*, /health/*
                                      ▼
                                  api:8000 (internal only) ──► db:5432 (internal only)
                                  worker  (internal only)  ──► db:5432
                                  api/worker metrics :9100 (internal only, never published)
```

Only `web` publishes host ports:

| Port | Protocol | Purpose |
|---|---|---|
| 80 | TCP | ACME HTTP-01 challenge and HTTP → HTTPS redirect |
| 443 | TCP | HTTPS (HTTP/2, HTTP/1.1) |
| 443 | UDP | HTTP/3 (optional; Caddy advertises it automatically) |

PostgreSQL (`5432`), the API (`8000`), and Prometheus metrics (`9100`) are not published.
Verify after any deploy:

```powershell
docker compose -f docker-compose.prod.yml --env-file .env.production ps
```

Only the `web` row should show host port mappings. `api`/`worker` may list `8000/tcp` and
`9100/tcp` as exposed container ports; those are not reachable from the host.

## 2. Prerequisites and secrets

1. A host with Docker Engine/Compose v2+, outbound HTTPS for ACME, and inbound TCP 80/443
   (and optionally UDP 443) from the internet.
2. A DNS A/AAAA record for `CRONPULSE_DOMAIN` pointing at the host. Caddy obtains and renews
   TLS certificates automatically (Let's Encrypt by default); no host `certbot` is needed.
3. An SMTP relay reachable over TLS (`starttls` or `ssl`). The console email backend is
   rejected in production.
4. An `.env.production` file placed next to the Compose file, owned by the deploy user and
   readable only by them (`chmod 600 .env.production`). It is gitignored via `.env.*`.

Create it from this template and replace every placeholder with a unique secret:

```dotenv
# Required by docker-compose.prod.yml (Compose fails fast if any are missing)
APP_SECRET_KEY=<at-least-32-random-characters, e.g. from `openssl rand -base64 48`>
APP_BASE_URL=https://monitor.example.com
CRONPULSE_DOMAIN=monitor.example.com
POSTGRES_PASSWORD=<strong database password>
SMTP_HOST=smtp.example.com
SMTP_FROM_EMAIL=alerts@monitor.example.com

# Recommended for authenticated SMTP (set both or neither)
SMTP_USERNAME=cronpulse
SMTP_PASSWORD=<smtp password>
SMTP_PORT=587
SMTP_SECURITY=starttls          # starttls (default) or ssl; "none" is rejected in production

# Optional tuning (defaults shown; see .env.example and README configuration table)
LOG_LEVEL=INFO
MAX_MONITORS_PER_USER=100
PASSWORD_RESET_TTL_MINUTES=45
EXECUTION_RETENTION_DAYS=30
RETENTION_INTERVAL_SECONDS=3600
METRICS_ENABLED=true
METRICS_PORT=9100
GRACEFUL_SHUTDOWN_SECONDS=20
```

Notes:

- `APP_BASE_URL` must be the public `https://` origin with no path and must match the origin
  browsers use. It is used for auth `Origin` validation, one-time heartbeat URLs, and
  password-reset links.
- `APP_SECRET_KEY` must be at least 32 characters. Production forces Secure cookies and
  `__Host-` cookie names (`__Host-cronpulse_session`, `__Host-cronpulse_csrf`).
- Do not reuse `.env` development values. `docker-compose.prod.yml` defaults `APP_ENV` to
  `production` and `EMAIL_BACKEND` to `smtp`.
- The Compose subnet is pinned to `172.29.0.0/24` so the API trusts only the bundled Caddy
  for `X-Forwarded-For`. If that subnet conflicts on the host, change both the Compose
  `networks.default.ipam` subnet and `TRUSTED_PROXY_CIDRS` together.

## 3. First deploy

From the repository root:

```powershell
$envFile = ".env.production"
docker compose -f docker-compose.prod.yml --env-file $envFile build
docker compose -f docker-compose.prod.yml --env-file $envFile up -d
docker compose -f docker-compose.prod.yml --env-file $envFile ps
```

Startup order: `db` becomes healthy → `migrate` runs `alembic upgrade head` to completion →
`api` and `worker` start → `api` passes `/health/ready` → `web` starts and obtains a
certificate on the first HTTPS request. If `migrate` exits non-zero, `api` and `worker` do
not start.

Verify from the host:

```powershell
Invoke-RestMethod https://monitor.example.com/health/live
Invoke-RestMethod https://monitor.example.com/health/ready
```

`/health/ready` returns `200` only when PostgreSQL is reachable, migrations are at the
Alembic head (`0007_password_reset` for this release), and the API is not draining for
shutdown. `docs` and `/openapi.json` are disabled in production.

Log in through the dashboard at `https://monitor.example.com`, create a monitor, and send a
heartbeat to its one-time URL to confirm end-to-end ingestion. Then use **Forgot password?**
on the sign-in page with an account email to confirm SMTP delivery; the reset email link
format is `https://monitor.example.com/reset-password?token=cp_pw_...` and works once.

## 4. Upgrades and migrations

Normal code deploy (runs pending migrations first, then restarts services):

```powershell
docker compose -f docker-compose.prod.yml --env-file .env.production build
docker compose -f docker-compose.prod.yml --env-file .env.production up -d
```

Useful one-off migration commands (override the `migrate` service command):

```powershell
$compose = @("compose", "-f", "docker-compose.prod.yml", "--env-file", ".env.production")
docker @compose run --rm migrate alembic current
docker @compose run --rm migrate alembic heads
docker @compose run --rm migrate alembic history --verbose
docker @compose run --rm migrate alembic check     # schema drift check (expects no pending diff)
docker @compose run --rm migrate alembic upgrade head
docker @compose run --rm migrate alembic downgrade 0006_notifications
```

Migration safety rules:

- **Take a backup before every migration** (`deploy/backup.sh`, §6). Migrations run
  transactionally on PostgreSQL, but a backup is the only rollback for destructive data
  changes.
- **CI checks migrations on every push**: `alembic upgrade head` then `alembic check` against
  a fresh PostgreSQL 17 database, plus the full test suite and migration round-trip tests.
- **Application rollback vs. schema rollback**: ideally roll back the application image while
  keeping the newer schema (expand/contract). If a downgrade is required:
  1. Stop writers: `docker compose -f docker-compose.prod.yml --env-file .env.production stop web api worker`
     (keep `db` running).
  2. Run `docker ... run --rm migrate alembic downgrade <previous-revision>`.
  3. Verify `alembic current`, deploy/restart the previous application version, and check
     `/health/ready`.
- **`0007_password_reset` downgrade is destructive for reset email rows**: it deletes all
  `notifications` rows with `kind = 'password_reset'`, restores `notifications.monitor_id` /
  `incident_id` to `NOT NULL`, and drops `password_reset_tokens`. All other data is
  preserved. Upgrading is additive and safe with the previous release; the application
  downgrade path should be taken only if the new code must be removed.
- **Fresh-volume install**: on an empty PostgreSQL volume the `migrate` service applies
  `0001_baseline` through `0007_password_reset` in order. This was rehearsed locally against
  a fresh `postgres:17-alpine` container: all seven revisions applied, `alembic check`
  reported no pending operations, and the expected tables (including `password_reset_tokens`)
  were present. Production Compose does **not** mount the development test-database init
  script.

## 5. Health checks, metrics, and logging

### Health checks

| Endpoint | Used by | Behavior |
|---|---|---|
| `GET /health/live` | Public endpoint through Caddy returns API liveness. Compose's `web` check instead uses Caddy's internal loopback responder at `127.0.0.1:8081/health/live` | Process liveness only (Caddy responder verifies the edge process) |
| `GET /health/ready` | Compose `api` healthcheck | 200 only when DB reachable, schema at head, and API not draining; 503 during shutdown drain |

`docker-compose.prod.yml` healthchecks: `pg_isready` for `db`; Python `urllib` against
`127.0.0.1:8000/health/ready` for `api`; `wget` against Caddy's loopback-only `8081` health
site for `web`. `worker` has no HTTP healthcheck and is supervised by `restart:
unless-stopped`; check its logs and worker metrics for liveness.

### Prometheus metrics

The API and worker each expose process-local Prometheus text metrics on their **internal**
port `9100` (`METRICS_HOST`, `METRICS_PORT`). The HTTP server intentionally supports only
`GET /metrics` and `HEAD /metrics`, returns `Cache-Control: no-store`, and is never proxied
by Caddy or published by Compose. Do not expose port `9100` publicly or through Caddy.

Quick checks from the host:

```powershell
# API internal metrics
docker compose -f docker-compose.prod.yml --env-file .env.production exec -T api `
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/metrics').read().decode())"

# Worker internal metrics
docker compose -f docker-compose.prod.yml --env-file .env.production exec -T worker `
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/metrics').read().decode())"
```

Scrape from a monitoring service attached to the same Compose network (service names `api`
and `worker`, port `9100`):

```yaml
scrape_configs:
  - job_name: cronpulse-api
    metrics_path: /metrics
    static_configs:
      - targets: ["api:9100"]
  - job_name: cronpulse-worker
    metrics_path: /metrics
    static_configs:
      - targets: ["worker:9100"]
```

Metric catalogue:

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `cronpulse_http_requests_total` | counter | `method`, `route`, `status` | API requests. `route` is the FastAPI route template (for example `/hb/{token}/success`) or `unmatched`; never a raw path, ID, email, or token. `method` is normalized to known verbs or `OTHER`. |
| `cronpulse_http_request_duration_seconds` | histogram | `method`, `route` | API latency in seconds. |
| `cronpulse_heartbeats_total` | counter | `signal`, `result` | Heartbeats by signal (`start`/`success`/`fail`) and result (`accepted`/`duplicate`/`rate_limited`/`error`). |
| `cronpulse_monitors_due_backlog` | gauge | — | Active monitors already past deadline when the worker sweep began. |
| `cronpulse_detection_lag_seconds` | gauge | — | Seconds between the oldest due deadline and sweep start. |
| `cronpulse_notifications_enqueued_total` | counter | `kind` | Outbox rows enqueued (`missed`/`failure`/`recovery`/`password_reset`). |
| `cronpulse_notifications_delivery_total` | counter | `result` | Outbox outcomes (`sent`/`retried`/`failed`/`cancelled`/`stale_failed`). |
| `cronpulse_outbox_pending` | gauge | — | Rows currently waiting for delivery. |
| `cronpulse_outbox_oldest_pending_age_seconds` | gauge | — | Age of the oldest pending row, or `0` when empty. |
| `cronpulse_db_pool_connections` | gauge | `state` (`checked_out`, `checked_in`, `overflow`, `size`) | SQLAlchemy pool state for that process, refreshed at scrape time. |
| `cronpulse_retention_deleted_total` | counter | `resource` | Rows deleted by the retention worker (`executions`, `sessions`, `rate_limit_events`, `password_reset_tokens`). |

Metrics are **process-local and in-memory**: counters reset on process restart (Prometheus
`rate()`/`increase()` handle resets), and API vs. worker values are scraped separately. For
multiple API or worker replicas, scrape every instance and aggregate; the heartbeat limiter
is also per replica (see §10).

Suggested alerts:

- `/health/ready` failing for more than one minute.
- `cronpulse_outbox_oldest_pending_age_seconds` rising above a few minutes (SMTP or worker
  problem), or `cronpulse_outbox_pending` growing steadily.
- `cronpulse_detection_lag_seconds` greater than a couple of poll intervals, or
  `cronpulse_monitors_due_backlog` persistently high.
- `rate(cronpulse_http_requests_total{status=~"5.."}[5m])` above baseline.
- `cronpulse_db_pool_connections{state="checked_out"}` near `db_pool_size + db_max_overflow`.
- `increase(cronpulse_heartbeats_total{result="rate_limited"}[5m])` unexpectedly high
  (misbehaving job or abuse).

### Logs and redaction

- API and worker emit one JSON object per line with timestamp, level, logger, message,
  service, request ID, and route template.
- Redaction runs over messages, extra fields, and exception text: emails, Argon2 hashes,
  `cp_hb_*` heartbeat tokens, `cp_pw_*` password-reset tokens, and CSRF tokens are replaced
  with markers such as `[redacted-password-reset-token]`.
- Uvicorn access logging is disabled; API request logging uses route templates.
- In production, Caddy's access log is explicitly discarded (`output discard` in
  `frontend/Caddyfile.prod`), so request URLs containing `?token=...` reset links or
  `/api/v1/hb/*` heartbeat tokens are not written to proxy logs. Caddy error/startup logs
  still go to the container log.
- **Development only:** `EMAIL_BACKEND=console` prints full rendered emails (including reset
  links and alert content) to worker stdout. Production refuses to start with the console
  backend and requires SMTP over TLS.
- Container JSON logs are size-rotated by Compose (`10m` × `5` files per service). Ship logs
  off-host if you need retention beyond that; do not paste raw logs into tickets without
  redaction review.

## 6. Backup

`deploy/backup.sh` runs `pg_dump --format=custom` inside the `db` container, verifies the
archive with `pg_restore --list`, writes a `sha256` sidecar, and leaves a `600`-permission
file. The `db` service must be running. Passwords and heartbeat tokens are stored hashed,
but backups still contain account emails, alert bodies, and queued/sending password-reset
email bodies with a short-lived single-use reset link (terminal reset bodies are scrubbed);
treat backups as sensitive and encrypt copies before storing them off-host.

```bash
# Production (defaults to docker-compose.prod.yml)
COMPOSE_ENV_FILE=.env.production deploy/backup.sh backups

# Optional pruning of backups older than N days in the output directory
BACKUP_RETENTION_DAYS=14 COMPOSE_ENV_FILE=.env.production deploy/backup.sh backups

# Local development stack
COMPOSE_FILE=docker-compose.yml deploy/backup.sh backups-local
```

The script prints the archive path, for example
`backups/cronpulse-20261226T020000Z.dump` with `cronpulse-20261226T020000Z.dump.sha256`.
Suggested schedule (daily on the host, with off-host encrypted copy):

```cron
15 2 * * * cd /opt/cronpulse && COMPOSE_ENV_FILE=.env.production BACKUP_RETENTION_DAYS=14 /opt/cronpulse/deploy/backup.sh /var/backups/cronpulse >> /var/log/cronpulse-backup.log 2>&1
```

Test restores periodically into a scratch database (non-destructive) and keep at least one
copy outside the Docker host. `pg_dump` is a consistent logical snapshot; for very large
databases consider `pg_dump --jobs` tuning or filesystem/volume snapshots as an additional
layer, but the custom-format dump is the supported path here.

## 7. Restore

`deploy/restore.sh <dump> [target-database]` restores a custom-format archive with
`pg_restore --clean --if-exists --single-transaction`. It verifies the dump and sidecar
checksum, creates the target database if needed, and reports the restored
`alembic_version`.

- **Rehearsal / non-destructive**: pass a different database name (for example
  `cronpulse_restore_check`). It is created if absent and the live database is untouched.
  Drop the scratch database when finished.
- **Live recovery**: omit the target database to restore into `POSTGRES_DB`. This is
  destructive and requires `CONFIRM_RESTORE=yes`.

Live restore procedure:

```powershell
# 1. Take a safety backup of the current database if it is still reachable.
$env:COMPOSE_ENV_FILE = ".env.production"
bash deploy/backup.sh backups

# 2. Stop everything that writes to PostgreSQL (keep db running).
docker compose -f docker-compose.prod.yml --env-file .env.production stop web api worker

# 3. Restore the chosen archive (from Git Bash/WSL on Windows, or Linux shell).
CONFIRM_RESTORE=yes COMPOSE_ENV_FILE=.env.production bash deploy/restore.sh backups/cronpulse-<timestamp>.dump

# 4. If the archive predates the current migration head, apply migrations.
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm migrate alembic upgrade head
docker compose -f docker-compose.prod.yml --env-file .env.production run --rm migrate alembic current

# 5. Start the stack and verify.
docker compose -f docker-compose.prod.yml --env-file .env.production up -d
Invoke-RestMethod https://<domain>/health/ready
```

After recovery, verify row counts/latest data, check `/health/ready`, check worker logs for
outbox delivery/retention, and confirm sign-in and password reset work. If a restore fails
midway, `--single-transaction` rolls the restore back; investigate before retrying.

### Rehearsal performed for M7

On 2026-12-17 against the local development Compose stack (PostgreSQL 17):

- `deploy/backup.sh` created a verified `.dump` and `.sha256` sidecar.
- Restoring into a fresh scratch database with `deploy/restore.sh` created the database,
  restored schema revision `0007_password_reset`, matched source counts
  (`11` users / `12` monitors in that rehearsal), and kept scrubbed reset-notification
  bodies empty.
- Re-running the restore into the same scratch database succeeded (idempotent replacement
  with `--clean --if-exists`).
- Restoring into the default database without `CONFIRM_RESTORE=yes` was refused, and a
  tampered archive with a mismatched checksum was rejected before touching the database.
- The scratch database and local backup files were removed after the rehearsal.

## 8. Retention and housekeeping

The worker runs retention on startup and every `RETENTION_INTERVAL_SECONDS` (default
`3600`, minimum `10`; set `86400` for a nightly run). Each resource is deleted in batches of
`5,000` rows, committing each batch separately, with up to `20` batches per resource per run
(`100,000` rows maximum per resource per run; any remainder is picked up on the next run).
Deletes are keyed and indexed so they do not hold a long transaction or table lock.

| Resource | Deleted when | Index used |
|---|---|---|
| Executions | `started_at < now() - EXECUTION_RETENTION_DAYS` (default 30 days) | `(started_at)` |
| Sessions | `expires_at < now()` | `(expires_at)` |
| Rate-limit events | `occurred_at < now() - 24 hours` | `(occurred_at)` |
| Password reset tokens | `expires_at < now()` or used more than 24 hours ago | `(expires_at)` |
| Notifications | terminal (`sent`/`failed`/`cancelled`) and older than `NOTIFICATION_RETENTION_DAYS` (default 30) — pruned by the outbox loop | `(status, next_attempt_at, id)` / pruning query |

Incidents are intentionally kept until their monitor is deleted (small table; needed for
history and stats). Deleting a monitor cascades its executions, incidents, and
notifications. Deletion counts appear in logs and in
`cronpulse_retention_deleted_total{resource="..."}`. The worker logs `retention cleanup
completed` with per-resource counts only when at least one row was deleted.

## 9. Password reset operations

- `POST /api/v1/auth/forgot-password` (`{email}`) always returns the same `202` response,
  with `Cache-Control: no-store`, whether or not the account exists. When the account exists
  it stores a single-use SHA-256 token hash with an expiry of
  `PASSWORD_RESET_TTL_MINUTES` (default 45; allowed 30–60) and queues a `password_reset`
  email in the transactional outbox. Requesting another reset invalidates previous unused
  tokens and cancels/scrubs any still-pending reset email.
- `POST /api/v1/auth/reset-password` (`{token, password}`) returns `204`, clears auth
  cookies, updates the Argon2id password hash, marks all unused reset tokens for the
  account used, revokes all sessions, and cancels/scrubs pending reset emails. Invalid,
  expired, reused, or superseded tokens return the same `400 invalid_reset_token` error.
  Logins are not started automatically; the user signs in with the new password.
- Rate limits (`AUTH_RATE_WINDOW_SECONDS` window, default 900s):
  `FORGOT_PASSWORD_EMAIL_RATE_LIMIT=3`, `FORGOT_PASSWORD_IP_RATE_LIMIT=10`,
  `RESET_PASSWORD_IP_RATE_LIMIT=10`. All return `429 rate_limited` with `Retry-After`.
- Reset email bodies are scrubbed (`body_text`/`body_html` cleared) when sent, cancelled,
  permanently failed, or stale-lock failed; outbox error text and JSON logs redact emails
  and `cp_pw_` tokens. The plaintext token exists only in the queued email and the user's
  inbox.
- If a user reports no reset email: check worker logs for SMTP errors/outbox `failed` rows
  (database query on `notifications` where `kind = 'password_reset'`), SMTP relay health,
  spam filters, and that `APP_BASE_URL` is the public HTTPS origin so links are correct.
  If SMTP was down, the outbox retries with backoff up to `NOTIFICATION_MAX_ATTEMPTS`.

## 10. Graceful shutdown and restarts

- **API**: on `SIGTERM`/`SIGINT`, `CronPulseServer.handle_exit` sets
  `app.state.shutting_down = True` before uvicorn drains, so `/health/ready` immediately
  returns `503` with `{"checks": {"shutdown": "in_progress"}}` and load balancers/Caddy stop
  routing new traffic. In-flight requests get up to `GRACEFUL_SHUTDOWN_SECONDS` (default 20)
  via uvicorn's `timeout_graceful_shutdown`; Compose allows 30 seconds before `SIGKILL`.
  The internal metrics server is stopped and the DB engine disposed in lifespan shutdown.
  Uvicorn access logs, server/date headers, and proxy-header trust are disabled at the
  server layer; proxy trust is handled by application middleware using `TRUSTED_PROXY_CIDRS`.
- **Worker**: `SIGTERM`/`SIGINT` sets `stop_event`. The detector, outbox, and retention loops
  finish their current iteration and stop; the outbox releases/retries rows it claimed for
  shutdown cleanly (`DispatchResult.released`), and stale-lock recovery handles crashes.
  SMTP operations are bounded by `SMTP_TIMEOUT_SECONDS` (default 10), and Compose's
  `stop_grace_period: 30s` leaves margin. The worker metrics server is stopped and the
  engine disposed on exit.
- **PostgreSQL/Caddy**: PostgreSQL handles its own smart shutdown via Compose stop signals;
  Caddy drains and retains certificates/config in named volumes (`cronpulse_caddy_data`,
  `cronpulse_caddy_config`).
- Restarting the stack on a single host causes brief unavailability while containers
  restart; clients receive connection errors/502s during that window. Always verify
  `/health/ready` after restarts.

## 11. Heartbeat rate limiting (operational notes)

The API enforces an in-process, LRU-bounded token bucket per heartbeat token and per client
IP before touching the database:

- Per-token defaults: burst `30`, refill `120/minute` (`HEARTBEAT_TOKEN_BURST`,
  `HEARTBEAT_TOKEN_RATE_LIMIT_PER_MINUTE`). Token keys are keyed by the SHA-256 hex digest
  of the presented token; raw tokens are never stored in limiter state.
- Per-IP defaults: burst `120`, refill `600/minute` (`HEARTBEAT_IP_BURST`,
  `HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE`). IP keys use HMAC-SHA256 with `APP_SECRET_KEY`,
  domain-separated with action `heartbeat_ip` (client IP comes from the trusted-proxy-aware
  resolver).
- Both maps are capped at `HEARTBEAT_RATE_LIMIT_MAX_KEYS` (default `10000`, minimum `100`)
  with least-recently-used eviction, so memory stays bounded under token/IP spray. Denied
  requests return `429 rate_limited` with `Retry-After` (seconds) and `no-store`, and are
  counted in `cronpulse_heartbeats_total{result="rate_limited"}`.
- **Residual risk:** the limiter is process-local. With N API replicas, an attacker can
  burst up to N × burst before all replicas throttle, and eviction can reset a bucket for a
  key that goes idle. For this single-host Compose reference deployment there is one API
  replica; Caddy also caps request body size and proxy timeouts. If strict global
  per-token limits are required later, put a shared limiter (PostgreSQL token bucket or a
  dedicated store) in front after measurement.

## 12. Monitor cap

`MAX_MONITORS_PER_USER` defaults to `100` (allowed `1`–`10,000`). Creation locks the owning
user row and counts monitors in the same transaction, so concurrent creations cannot exceed
the cap. At the cap the API returns `409 monitor_limit_reached` with `details: {"limit":
N}`; deleting a monitor immediately frees capacity. Raising the cap requires only updating
the environment variable and restarting `api` (and `worker` for consistency, though the cap
is enforced in the API). Lowering the cap below an account's current monitor count blocks
new creation until the account deletes monitors; existing monitors keep running.

## 13. Incident checklist

1. **Site down / 5xx**: `docker compose ... ps`; inspect `web`, `api`, `db` logs; check
   `/health/ready`; verify ports 80/443 and DNS; check disk space and certificate renewal
   errors in Caddy logs.
2. **Alerts or resets not arriving**: inspect worker logs for SMTP errors; check
   `cronpulse_outbox_pending`, `cronpulse_outbox_oldest_pending_age_seconds`, and
   `cronpulse_notifications_delivery_total{result="failed"}`; verify SMTP credentials and
   provider status; query `notifications` for stuck `sending`/`failed` rows.
3. **Missed detections**: check worker is running, `cronpulse_detection_lag_seconds`,
   `cronpulse_monitors_due_backlog`, worker loop error logs, and DB health/time.
4. **Heartbeat 429 spike**: inspect per-token/IP configuration and client retry behavior;
   confirm `cronpulse_heartbeats_total{result="rate_limited"}`; remember rate-limit events
   are in memory and reset on API restart.
5. **Suspected secret leak / account compromise**: rotate `APP_SECRET_KEY` (invalidates
   rate-limit keying; does not invalidate sessions), reset the affected user's password via
   password reset (revokes all sessions and reset links), rotate heartbeat tokens for
   affected monitors, rotate SMTP/DB secrets, and review logs/metrics (which should contain
   no raw tokens/emails).
6. **Database corruption / bad migration**: stop `web api worker`, take a backup if
   possible, restore from the latest verified dump (§7), run migrations, then start and
   verify.
