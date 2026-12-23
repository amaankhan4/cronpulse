# M5 — Email notifications and transactional outbox

> Status: **Delivered for review.**
> Date: 2026-12-23 (implementation began 2026-12-22)
> Scope: `notifications` outbox schema/migration, in-transaction alert/recovery enqueue,
> escaped plain-text/HTML templates, SMTP and development console transports, retry/backoff
> with jitter, permanent/transient error classification, stale `sending` lock recovery,
> pause cancellation and delete cascade, terminal-row retention pruning, notification
> settings API, and production SMTP configuration fail-fast. The React dashboard remains M6.

## What was implemented

### Schema and migration

Alembic revision `0006_notifications` (revises `0005_incidents`):

- Adds the `notifications` table:
  - `id bigint GENERATED ALWAYS AS IDENTITY` primary key; `dedupe_key text NOT NULL
    UNIQUE` (for example `incident:{id}:alert` and `incident:{id}:recovery`).
  - `user_id`, `monitor_id`, and `incident_id` foreign keys with `ON DELETE CASCADE`.
  - `kind` check in `missed`, `failure`, `recovery`; `status` check in `pending`,
    `sending`, `sent`, `failed`, `cancelled`.
  - `recipient_email varchar(320)`, sanitized `subject varchar(255)`, rendered
    `body_text`/`body_html`, `attempts`, `max_attempts` (default 5), `next_attempt_at`,
    `locked_at`, `sent_at`, `last_error varchar(1000)`, and UTC timestamps.
  - Consistency checks: `attempts` in `0..max_attempts`, `max_attempts >= 1`,
    `(status = 'sending') = (locked_at IS NOT NULL)`, and
    `(status = 'sent') = (sent_at IS NOT NULL)`.
  - Index `(status, next_attempt_at, id)` for due claiming and
    `(monitor_id, created_at DESC)` for per-monitor history.
- Model metadata and migration match (`alembic check` reports no drift). The migration was
  upgraded, downgraded to `0005_incidents`, and re-upgraded successfully.

### Transactional enqueue and templates

- Incident alert rows are inserted in the same transaction and under the same monitor row
  lock as the incident/state transition:
  - Failure heartbeats enqueue `incident:{id}:alert` (`kind = failure`) only when the
    cooldown/alerts policy marks the incident alertable; the failure message snapshot is
    included.
  - Worker missed-deadline sweeps enqueue `incident:{id}:alert` (`kind = missed`).
  - Recovery heartbeats enqueue `incident:{id}:recovery` only when the closed incident had
    `alert_enqueued_at` set and alerts are enabled at recovery time.
  - Silent incidents (alerts disabled, cooldown suppressed, or alerts enabled only after the
    incident opened) never produce an alert or retrospective recovery email.
  - `ON CONFLICT (dedupe_key) DO NOTHING` makes enqueue idempotent even under races.
- Recipient is always the account email at enqueue time (snapshot); no user-supplied
  recipient or headers exist.
- Subjects strip CR/LF and control characters, collapse whitespace, and truncate to 255
  characters. HTML bodies escape monitor names, failure messages, and all interpolated
  values; plain-text bodies are included alongside escaped HTML in `multipart/alternative`
  messages. Rendered content never includes heartbeat URLs, tokens, or other secrets.

### Transports and configuration

- `ConsoleTransport` is the development default and prints the rendered preview to worker
  stdout. It is rejected in production.
- `SmtpTransport` uses stdlib `smtplib` in a worker thread with bounded
  `SMTP_TIMEOUT_SECONDS`, supporting `starttls`, implicit `ssl`, optional auth, and
  `SMTP_FROM_EMAIL` with `APP_NAME` as display name. SMTP 5xx responses and refused
  recipients are permanent errors; 4xx responses, connection/timeout errors, and other SMTP
  failures are transient.
- New settings: `EMAIL_BACKEND`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`,
  `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_TIMEOUT_SECONDS`,
  `NOTIFICATION_MAX_ATTEMPTS`, `NOTIFICATION_STALE_LOCK_SECONDS`,
  `NOTIFICATION_RETENTION_DAYS`, `OUTBOX_POLL_INTERVAL_SECONDS`, and
  `OUTBOX_BATCH_SIZE`. SMTP host/username/from validation rejects control characters and
  header-injection attempts; username/password must be set together.
- Production fail-fast rejects the console backend, unencrypted SMTP (`SMTP_SECURITY=none`),
  missing `SMTP_HOST`/`SMTP_FROM_EMAIL`, or mismatched SMTP credentials in addition to the
  existing HTTPS/cookie/secret checks. Compose and `.env.example` propagate the new settings.

### Outbox dispatcher and retention

The worker runs two independent asyncio loops in one process: the existing detection sweep
and a new outbox loop (so a slow SMTP send cannot delay deadline detection). Both finish the
current iteration and exit on `SIGINT`/`SIGTERM`.

Each outbox iteration:

1. Recovers stale `sending` rows whose `locked_at` is older than
   `NOTIFICATION_STALE_LOCK_SECONDS`: rows with attempts remaining return to `pending`
   immediately; rows at `max_attempts` become `failed` with a sanitized error.
2. Claims due `pending` rows ordered by `(next_attempt_at, id)` with `FOR UPDATE SKIP
   LOCKED`, marks them `sending`, sets `locked_at`, and increments `attempts` in a short
   transaction.
3. Sends outside the transaction. Success marks `sent` with `sent_at` and clears
   `locked_at`/`last_error`; permanent errors or exhausted attempts mark `failed`; transient
   errors mark `pending` with a jittered delay and a sanitized `last_error` (emails, tokens,
   control characters scrubbed and length bounded to 1000). Delivery result updates are
   conditional on the row still being `sending`, so a concurrent pause cancellation wins
   and the worker records it as cancelled rather than sent.
4. Retry delays follow the base schedule 1m, 5m, 15m, 1h, 6h with up to +10% jitter. With
   the default `NOTIFICATION_MAX_ATTEMPTS=5` (total attempts), an alert gets the initial
   attempt plus retries at 1m, 5m, 15m, and 1h before `failed`; setting max attempts to 6 or
   more enables the 6h step as well.
5. Prunes terminal (`sent`/`failed`/`cancelled`) rows whose `updated_at` is older than
   `NOTIFICATION_RETENTION_DAYS` (default 30) in batches of up to 5,000; pending/sending
   rows are never pruned.

### Lifecycle integration and settings API

- Pausing a monitor closes any open incident as `paused` and cancels its `pending` and
  `sending` notifications in the same transaction (clearing `locked_at`); a worker already
  inside an SMTP call cannot be unsent, so cancellation is best-effort for in-flight sends.
- Deleting a monitor cascades incidents, executions, and notifications.
- `GET /api/v1/settings/notifications` (session, `Cache-Control: no-store`) returns the
  account email, effective cooldown seconds, `email_backend`, `smtp_configured`, and the
  owned monitors' `{id, name, alerts_enabled}` summary. It never returns SMTP credentials,
  hostnames, or usernames.
- `PATCH /api/v1/settings/notifications` (session + CSRF, `Cache-Control: no-store`) accepts
  a bulk `alerts_enabled` toggle and/or per-monitor `{id, alerts_enabled}` toggles
  (validated non-empty, unique IDs, at least one toggle). Owned monitor rows are locked
  before updates; any missing or foreign monitor ID returns `404 monitor_not_found` and
  rolls back all changes. Toggles control future alert/recovery decisions only.

## Verification evidence

Run from `backend/` on Windows with Python 3.14:

```text
uv run ruff format --check .            # 95 files already formatted
uv run ruff check .                     # All checks passed
uv run pytest -q                        # 200 passed in 68.31s
uv run alembic downgrade 0005_incidents # downgrade succeeded
uv run alembic upgrade head             # re-applied successfully
uv run alembic current                  # 0006_notifications (head)
uv run alembic check                    # No new upgrade operations detected
```

M5 adds 41 tests beyond M4's 159 (total 200):

- **Config:** production rejects console email and unencrypted SMTP; SMTP requires host,
  from address, and matching username/password; host/from/app-name injection rejection;
  `SecretStr` masking and `smtp_configured` reporting.
- **Templates and transport:** subject sanitization/truncation; HTML escaping of monitor
  names and failure messages; no tokens/URLs in bodies; safe `EmailMessage` headers and
  multipart plain/HTML bodies; retry-delay jitter bounds; console preview; SMTP error
  classification (5xx/refused permanent vs 4xx/disconnect/OS transient); implicit TLS path;
  console/SMTP transport selection.
- **Enqueue policy:** failure alert and recovery rows with dedupe keys and snapshots; missed
  incident alert/recovery from the worker sweep; silent incidents (alerts disabled, enabled
  mid-incident, disabled before recovery) send nothing; cooldown-suppressed incidents get
  no alert or recovery; repeated failures do not duplicate rows; rendered content escapes
  injected monitor names/messages and omits heartbeat tokens.
- **Lifecycle:** pause cancels both pending and sending rows and closes the incident as
  paused; delete cascades notifications/incidents; notification DB constraints and unique
  dedupe keys reject invalid/duplicate rows.
- **Outbox delivery:** fake-transport send and `sent` transition; transient failure schedules
  jittered retry with sanitized `last_error` and later succeeds; permanent failure marks
  `failed` without retry; unexpected transport exceptions are retried without crashing the
  loop; max-attempts exhaustion marks `failed`; stale-lock recovery (retry, fresh-lock
  preservation, exhausted failure); `FOR UPDATE SKIP LOCKED` claim skip; two-worker claim
  race delivers each row once; cancellation during send is recorded without `sent_at`;
  worker loop containment and graceful stop; terminal-row retention pruning keeps recent
  and pending rows.
- **Settings API:** unauthenticated/CSRF/validation/tenant isolation; bulk and per-monitor
  toggles with foreign-ID rollback; combined bulk+per-monitor updates; no SMTP credentials
  or hostnames in responses; toggles controlling future alert/recovery email creation.

### Compose smoke verification

The stack was rebuilt (`docker compose up -d --build --remove-orphans`, migration
`0006_notifications` applied) and exercised against the real API, worker, and PostgreSQL:

- Registered a user, verified `GET /api/v1/settings/notifications` returned the account
  email, cooldown, console backend, `smtp_configured=false`, and monitor summary with
  `Cache-Control: no-store`; `PATCH` per-monitor and bulk toggles updated monitors.
- Failure heartbeat created a `failure` incident and a pending
  `incident:{id}:alert` notification; the worker dispatched it with the console backend
  (`notification sent`, attempts 1), the worker stdout showed the `[CronPulse] Job failed`
  preview, and the stored HTML escaped `<b>raw</b>` while the subject/body contained no
  heartbeat token or URL.
- Success heartbeat created and delivered the `incident:{id}:recovery` email.
- Forcing a monitor overdue produced a `late` status, a `missed` incident, a delivered
  `[CronPulse] Missed run` email, and a delivered recovery email after success.
- Pausing a just-failed monitor cancelled its pending notification
  (`status=cancelled`, `locked_at IS NULL`); deleting it removed its notification and
  incident rows via cascade.
- Worker logs contained JSON delivery records without raw account emails in structured log
  fields; the dev console preview (stdout, non-JSON) is the intentional development email
  backend and includes the recipient/body.

## Important decisions and trade-offs

1. **Outbox rows are written in the same transaction as incident transitions.** A crash
   cannot leave an alerted incident without a row or a row for an uncommitted incident; the
   monitor row lock preserves the established monitor → incident → notification lock order.
2. **At-least-once delivery is explicit.** Claim → send → mark happens outside a database
   transaction so SMTP latency never holds locks. A crash between SMTP acceptance and the
   `sent` update can duplicate one email after stale-lock recovery; unique dedupe keys still
   guarantee at most one logical outbox row per incident/kind.
3. **Rendered content is snapshotted at enqueue time.** Later monitor renames or alert
   toggles do not mutate queued emails; recipient snapshots are always the account email
   and are never user-editable.
4. **Cancellation is conditional, not transactional with SMTP.** Pause marks pending/sending
   rows cancelled and clears locks; a worker already sending may still deliver that one
   message, but its result update is ignored once the row is cancelled.
5. **The worker runs detector and outbox loops independently.** A slow or failing SMTP
   server cannot delay missed-deadline detection, and each loop isolates iteration failures
   and honors the shared stop event.
6. **Console backend is development-only and fail-fast guarded.** It prints previews for
   local workflows; production startup refuses it and requires SMTP over TLS.

## Known limitations and follow-ups

- The React dashboard (M6) and production Caddy/Compose edge (M7) are not included yet.
- Execution retention (30 days), expired-session cleanup, and rate-limit row cleanup remain
  M7 worker tasks; notification terminal-row pruning is implemented in M5.
- Metrics/Prometheus exposition and heartbeat rate limiting remain M7 items.
- No per-user monitor cap yet; the proposed default of 100 still needs confirmation.
- SMTP delivery has no bounce/DSN handling and uses a single send attempt per claim; the
  at-least-once duplicate window is accepted for MVP.
- Notification history has no user-facing API yet; rows are visible to operators via the
  database/logs.
