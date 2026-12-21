# M4 — Worker detection and incidents

> Status: **Delivered for review.**
> Date: 2026-12-21 (implementation began 2026-12-20)
> Scope: incidents schema/migration, the PostgreSQL-backed polling worker with graceful
> shutdown, due-deadline sweeps using `FOR UPDATE SKIP LOCKED`, late transitions and
> abandonment of running executions, incident open/recovery/pause policy with cooldown,
> heartbeat incident integration, incident history API, and seven-day missed-incident
> statistics. Email delivery is not included; enqueued alerts are recorded on incidents and
> the outbox is added in M5.

## What was implemented

### Schema and migration

Alembic revision `0005_incidents` (revises `0004_heartbeats`):

- Adds the `incidents` table:
  - `id bigint GENERATED ALWAYS AS IDENTITY` primary key, `monitor_id UUID` foreign key to
    `monitors` with `ON DELETE CASCADE`.
  - `kind` check in `missed`, `failure`; `opened_at`, `resolved_at`, `resolution` check in
    `recovered`, `paused`, `alert_enqueued_at`, and `created_at` as UTC `timestamptz`.
  - `(resolved_at IS NULL) = (resolution IS NULL)` and
    `resolved_at IS NULL OR resolved_at >= opened_at` checks.
  - Partial unique index `uq_incidents_open_monitor` on `(monitor_id) WHERE resolved_at IS
    NULL` enforcing at most one open incident per monitor as a database-level safety net.
  - Index `(monitor_id, opened_at DESC, id DESC)` for cursor pagination.
- The model metadata and migration match (`alembic check` reports no drift). The migration
  was upgraded, downgraded to `0004_heartbeats`, and re-upgraded successfully.
- Deleting a monitor cascades its incidents (and, in M5, notifications).

### Worker process

`python -m app.worker` runs a separate process from the API using the same backend image:

- Loads settings, configures structured logging with `service=worker`, builds its own
  PostgreSQL engine/session factory, and installs `SIGINT`/`SIGTERM` handlers that set an
  `asyncio.Event`. The worker finishes the current sweep, closes the pool, and exits; the
  Compose service has `stop_grace_period: 30s`.
- Polls every `WORKER_POLL_INTERVAL_SECONDS` (default 5s, allowed 1–60s). No critical state
  lives in memory: every iteration opens a fresh session/transaction, so a crash rolls back
  the in-flight batch and restarts simply resume from persisted deadlines.
- Unexpected iteration errors are logged with the exception type and do not terminate the
  loop; `asyncio.CancelledError` is re-raised.
- Compose adds a `worker` service that depends on PostgreSQL health and successful
  migrations, restarts unless stopped, and shares the application environment.

### Due sweep and state transitions

`sweep_due_monitors` claims at most `WORKER_BATCH_SIZE` (default 500, max 500) monitors:

```sql
SELECT ... FROM monitors
WHERE status IN ('pending', 'healthy')
  AND paused_at IS NULL
  AND next_due_at IS NOT NULL
  AND next_due_at <= db_now
ORDER BY next_due_at, id
LIMIT batch_size
FOR UPDATE SKIP LOCKED
```

For each claimed monitor it rechecks the due condition under the row lock, then in one
transaction:

1. Abandons every `running` execution on the monitor as `abandoned` with
   `completed_at = sweep_now`, computed `duration_ms`, and `failure_message = 'Missed
   deadline'`.
2. Opens a `missed` incident if none is open (or reuses the existing open incident), applies
   the alert policy/cooldown, and records `alert_enqueued_at` when an alert is due.
3. Marks the monitor `late` with `status_changed_at`/`updated_at = sweep_now`, leaving
   `next_due_at` and `last_heartbeat_at` unchanged, and updates `last_alert_enqueued_at` when
   an alert was enqueued.

Because the status becomes `late`/`failed` and commits, later polls do not rescan it and
cannot re-alert. `late` then reporting `fail` keeps the existing `missed` incident. A
successful heartbeat from `late` or `failed` resolves the open incident as `recovered`.
Paused monitors are never swept; resuming resets `next_due_at` from `pending`.

A second safety net exists at the database layer: even if application logic raced, the
partial unique index permits at most one open incident per monitor.

### Incident policy and cooldown

`ensure_open_incident`/`resolve_open_incident` centralize incident transitions while the
monitor row lock is held, preserving monitor → execution/incident lock ordering:

- **Open:** failure heartbeats open a `failure` incident; the worker opens a `missed`
  incident. If an incident is already open, it is returned unchanged with no new alert.
- **Alert eligibility:** an alert is scheduled only when the monitor has `alerts_enabled`
  and either has never enqueued an alert or
  `now >= last_alert_enqueued_at + ALERT_COOLDOWN_SECONDS` (default 300s; `0` disables
  suppression). Eligible incidents get `alert_enqueued_at = now` and the monitor's
  `last_alert_enqueued_at = now`; ineligible incidents are **silent** and never receive a
  retrospective alert if alerts are later enabled.
- **Recovery:** a terminal `success` on an unpaused monitor closes the open incident with
  `resolution = 'recovered'`. Recovery is eligible only when alerts are enabled at recovery
  time and the incident had `alert_enqueued_at` set. M5 will enqueue the outbox rows using
  these decisions in the same heartbeat transaction.
- **Pause:** closing an open incident records `resolution = 'paused'` with no recovery
  email. Heartbeats while paused are recorded but never open/close incidents.
- **Delete:** cascades incidents and executions immediately.
- Duplicate terminal heartbeats remain no-ops and therefore produce no incident or alert
  side effects.

### Heartbeat integration and stats

- `POST /hb/{token}/fail` opens/reuses a `failure` incident and applies the cooldown policy
  inside the monitor-locked transaction; `POST /hb/{token}/success` resolves any open
  incident as recovered and computes recovery eligibility. `start` leaves incidents alone.
- `MonitorStats.missed_incidents_7d` now counts `missed` incidents opened within the last
  seven days (database time), computed in the same grouped query set as execution stats for
  lists and details. `failed_7d` continues to count failed executions.

### Incident history API

`GET /api/v1/monitors/{id}/incidents` (session):

- Owned monitor only; missing or foreign IDs return `404 monitor_not_found`.
- Query parameters: `limit` default 20 (1–100) and opaque `cursor`; items are ordered by
  `(opened_at DESC, id DESC)` with keyset pagination using the same `TimeIntCursor` codec as
  executions. Malformed cursors return `400 invalid_cursor`.
- Response items include `id` (incident identifier), `kind`, `opened_at`, `resolved_at`,
  `resolution`, `alert_enqueued_at`, and `created_at`. Open incidents have `resolved_at` and
  `resolution` null; silent incidents have `alert_enqueued_at` null.
- Responses use `Cache-Control: no-store` and never contain heartbeat tokens or URLs.

## Verification evidence

Run from `backend/` on Windows with Python 3.14:

```text
uv run ruff format --check .           # 83 files already formatted
uv run ruff check .                    # All checks passed
uv run pytest -q                       # 159 passed in 50.18s
uv run alembic downgrade 0004_heartbeats # downgrade succeeded
uv run alembic upgrade head            # re-applied successfully
uv run alembic current                 # 0005_incidents (head)
uv run alembic check                   # No new upgrade operations detected
```

M4 adds 17 tests beyond M3's 142 (total 159):

- **Incident policy:** cooldown boundary decisions, first failure alert/silent cooldown
  suppression for flapping incidents, alerts disabled, enabling alerts mid-incident does not
  backfill an alert, cooldown `0` queues each new incident, pause resolves as `paused` with no
  state change from later heartbeats, delete cascades incidents.
- **Incident history:** cursor pagination across multiple incidents, response shape and
  no-store/token-free output, invalid cursors/limits, unauthenticated/foreign/missing
  monitor access, and PostgreSQL open-incident/check constraints.
- **Worker detection:** due sweep marks late, abandons running executions, opens one missed
  incident with cooldown state, repeated sweep is a no-op, failed monitors and paused monitors
  are skipped, late→fail keeps the original missed incident, success recovers, worker
  pre-cooldown/alerts-disabled suppression, batch limit drains remaining monitors across
  polls.
- **Boundaries and races:** deadline boundary (`deadline - 1µs` not late, exact deadline
  late), schedule/grace calculation and start not moving the deadline, success before deadline
  avoids incidents, missed incident recovery, recovery eligibility only for alerted incidents
  with alerts enabled, `FOR UPDATE SKIP LOCKED` skip and two-worker race (one logical
  late/incident), concurrent heartbeat success vs due worker (both safe outcomes converge to
  healthy with at most one recovered missed incident), and restart simulation plus graceful
  runner stop.

## Important decisions and trade-offs

1. **Detection is polling-based with absolute deadlines.** No in-memory timers or job state:
   restarts and multiple replicas are safe by construction, at the cost of detection latency
   up to one poll interval beyond the deadline.
2. **One transaction per batch.** Claiming and transitioning a batch commits together. A
   crash rolls back the batch and the next poll retries; PostgreSQL row locks prevent duplicate
   transitions across workers. Batch size 500 keeps transactions bounded.
3. **Incident state lives with monitor locking.** Heartbeats and the worker serialize through
   the monitor row before touching executions/incidents. This avoids deadlocks and makes
   one-open-incident/cooldown behavior deterministic; the partial unique index is retained as
   a hard backstop.
4. **Cooldown is evaluated at incident open.** Suppressed incidents are permanently silent;
   alerts toggled on mid-incident do not generate retrospective notifications. Recovery
   eligibility is decided at resolution because alert delivery will happen in M5.
5. **Alert state is recorded as timestamps.** `incident.alert_enqueued_at` and
   `monitor.last_alert_enqueued_at` capture when an alert was selected; M5 ties these decisions
   to actual outbox rows in the same transaction.
6. **`start` and deadlines stay independent.** A started/hung execution does not extend
   `next_due_at`, so the monitor still becomes late and the running execution is abandoned.
7. **Missed incidents count separately from run success.** `success_rate_7d` remains based on
   terminal executions; `missed_incidents_7d` reports worker-detected missed deadlines without
   conflating them.

## Known limitations and follow-ups

- **No email delivery yet.** Alert/recovery decisions are persisted, but the transactional
  outbox, SMTP/console transport, retries, cancellation, and notification settings arrive in
  M5.
- **Pause does not yet cancel outbox notifications** (no outbox table exists until M5).
- **Retention cleanup** (executions older than 30 days, notifications, expired sessions/rate
  limit rows) is not yet implemented; scheduled for M5/M7 worker tasks.
- **Metrics endpoint and heartbeat rate limiting** remain M7 items.
- **Per-user monitor cap** remains unconfirmed (proposed default 100) and is not enforced.
- **Clock skew:** the worker relies on database `now()` and host NTP; backward clock jumps
  delay alerts and forward jumps can mark jobs late early. This is documented operationally.
- The dashboard (M6) is not included yet.
