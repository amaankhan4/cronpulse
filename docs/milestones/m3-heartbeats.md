# M3 — Heartbeat engine, execution history, and source allowlist

> Status: **Delivered for review.**
> Date: 2026-12-19 (implementation began 2026-12-18)
> Scope: executions schema/migration, optional per-monitor source-CIDR allowlist,
> `start`/`success`/`fail` heartbeat ingestion, monitor row locking, idempotency and
> conflict rules, duration/failure-message handling, execution history cursor pagination,
> and real seven-day run statistics. Worker detection, incidents, email delivery, and the
> dashboard are not included.

## What was implemented

### Schema and migration

Alembic revision `0004_heartbeats`:

- Adds `monitors.allowed_source_cidrs text[] NOT NULL DEFAULT '{}'` with a check
  `cardinality(allowed_source_cidrs) <= 50`. An empty array allows all sources.
- Adds the `executions` table:
  - `id bigint GENERATED ALWAYS AS IDENTITY` primary key, `monitor_id UUID` foreign key to
    `monitors` with `ON DELETE CASCADE`, and public `execution_id UUID`.
  - `status` check in `running`, `succeeded`, `failed`, `abandoned`; `started_at`,
    `completed_at`, `duration_ms`, `failure_message` (`varchar(500)`),
    `last_heartbeat_at`, and `created_at` as UTC `timestamptz`.
  - Unique `(monitor_id, execution_id)`; checks for
    `(status = 'running') = (completed_at IS NULL)`, `completed_at >= started_at`,
    `duration_ms >= 0`, and failure messages only on `failed`/`abandoned` rows.
  - Indexes `(monitor_id, started_at DESC, id DESC)`, partial
    `(monitor_id) WHERE status = 'running'`, and `(started_at)` for future retention cleanup.
- The model metadata and migration match (`alembic check` reports no drift). The migration
  was upgraded, downgraded to `0003_monitors`, and re-upgraded successfully.

### Heartbeat API

Heartbeat routes are under `/api/v1/hb/{token}` and use only the secret token (no session
cookies or CSRF header):

| Route | Body | Behavior |
|---|---|---|
| `POST /api/v1/hb/{token}/start` | optional `{execution_id?: UUID}` | Creates a `running` execution. Duplicate `start` for a running execution returns `200 duplicate` without moving state. `start` on a terminal/abandoned execution returns `409 execution_closed`. |
| `POST /api/v1/hb/{token}/success` | optional `{execution_id?: UUID, duration_ms?: int}` | Completes/creates a succeeded execution, resets `next_due_at = db now() + interval + grace`, and moves an unpaused monitor to `healthy`. |
| `POST /api/v1/hb/{token}/fail` | optional `{execution_id?: UUID, duration_ms?: int, message?: str}` | Completes/creates a failed execution, stores the trimmed failure message, resets the deadline, and moves an unpaused monitor to `failed`. |

Response contract (all `200` responses use `Cache-Control: no-store`):

```json
{
  "execution_id": "uuid",
  "signal": "start | success | fail",
  "result": "accepted | duplicate",
  "monitor_status": "pending | healthy | late | failed | paused"
}
```

- An unknown/rotated token or malformed token shape returns `401 invalid_heartbeat_token`
  with a generic message that does not echo the token.
- Terminal signals on an existing `running` execution complete it; supplied `duration_ms`
  takes precedence, otherwise the duration is `completed_at - started_at`. A terminal signal
  with no known execution creates a completed execution; with `duration_ms` the start is
  backfilled, without it `started_at == completed_at` and `duration_ms` is `null`.
- Duplicate terminal signals with the same signal are no-ops returning `duplicate`; they do
  not reset deadlines, update terminal fields, or emit future alerts. Conflicting terminal
  signals (success then fail or vice versa), any signal on an abandoned run, and `start` on
  a closed run return `409 execution_closed`; stored terminal state is never overwritten.
- `start` records the run and `last_heartbeat_at` but explicitly does not move `next_due_at`
  or change monitor health, so a hung run still becomes overdue.
- Paused monitors accept and record all three signals in history and update
  `last_heartbeat_at`, but leave status, `paused_at`, `status_changed_at`, and
  `next_due_at` unchanged. (Incident/notification side effects for unpaused transitions
  arrive with M4/M5.)
- Bodies are strictly validated: unknown fields are rejected, `start` accepts neither
  `duration_ms` nor `message`, `success` rejects `message`, `duration_ms` is an integer in
  `0 … 604,800,000`, `message` is trimmed to at most 500 characters with NULs rejected, and
  `execution_id` must be a valid UUID string. Validation errors return `422` without
  echoing submitted values.

### Locking and concurrency

Every heartbeat transaction resolves the monitor by `SHA-256(token)` and locks that row
first with `SELECT ... FOR UPDATE`, then reads/inserts the execution. This serializes
signals for a monitor and prevents lost updates, duplicate execution rows, and conflicting
terminal overwrites. Lock order is monitor → execution. Concurrent identical terminal
requests produce one row with one `accepted` and one `duplicate` result; concurrent
success/fail requests produce one accepted result and one `409 execution_closed`.

### Source-CIDR allowlist (approved D15)

- `POST`/`PATCH /api/v1/monitors` accept optional `allowed_source_cidrs` (max 50 entries).
  Entries are trimmed, parsed with Python `ipaddress.ip_network(strict=False)`, normalized
  to canonical CIDR strings, deduplicated, and stored in PostgreSQL; IPv4 and IPv6 are both
  supported. Invalid entries, blank entries, NULs, non-strings, and over-limit lists return
  `422 monitor validation_error`. An empty list clears the restriction and allows all
  sources.
- Enforcement happens after token resolution/lock and before any state change. A request
  from a disallowed source returns the same generic `403 forbidden` ("Request is not
  allowed.") as other forbidden requests and leaves the monitor and execution history
  untouched.
- Client IP resolution reuses the existing trusted-proxy logic: `X-Forwarded-For` is honored
  only when the direct peer is inside `TRUSTED_PROXY_CIDRS`; otherwise the direct peer is
  used. Raw IP addresses are not stored in the database.
- The dashboard will warn users that jobs behind shared NAT or dynamic IPs can be blocked
  by this setting (implemented in M6).

### Execution history and stats

`GET /api/v1/monitors/{id}/executions` (session):

- Owned monitor only; missing or foreign monitor IDs return `404 monitor_not_found`.
- Query parameters: optional `status` (`running|succeeded|failed|abandoned`), `limit`
  default 20 (1–100), and opaque `cursor`. Items are ordered by `(started_at DESC, id DESC)`
  with keyset pagination using a canonical base64url `(timestamp, bigint id)` cursor.
  Malformed cursors return `400 invalid_cursor`; cursor values are never authorization.
- Response items include `execution_id`, `status`, `started_at`, `completed_at`,
  `duration_ms`, `failure_message`, `last_heartbeat_at`, and `created_at`; no heartbeat
  token or URL appears.

`MonitorStats` is now populated by one grouped query for list pages and a single query for
detail responses:

- `succeeded_7d`, `failed_7d`, and `abandoned_7d` count terminal executions whose
  `started_at` is within the last seven days of database time.
- `success_rate_7d = succeeded / (succeeded + failed + abandoned)` rounded to four decimal
  places, or `null` when there are no terminal runs in the window. Running executions are
  not counted as failures.
- `missed_incidents_7d` remains `0` until the incidents table lands in M4; the field shape
  is unchanged and M4 will count missed incidents opened in the same window.

## Verification evidence

Run from `backend/` on Windows with Python 3.14:

```text
uv run ruff format --check .           # 70 files already formatted
uv run ruff check .                    # All checks passed
uv run pytest -q                       # 142 passed in 37.16s
uv run alembic downgrade 0003_monitors # downgrade succeeded
uv run alembic upgrade head            # re-applied successfully
uv run alembic current                 # 0004_heartbeats (head)
uv run alembic check                   # No new upgrade operations detected
```

The suite uses real PostgreSQL 17. M3 adds 32 tests beyond M2's 110, covering:

- start → success and direct terminal flows, supplied vs computed durations, no-body
  terminals, trimmed failure messages, paused heartbeats, and all terminal state
  transitions;
- duplicate starts/terminals, conflicting terminals, terminal-on-abandoned, and start on
  closed executions;
- concurrent identical terminal requests (one row, accepted + duplicate) and concurrent
  conflicting terminals (one accepted, one 409);
- invalid/rotated/malformed tokens, strict body validation with no input echo, and secret
  absence from responses, raw logs, formatted logs, and execution history;
- source-CIDR normalization/update/clear validation, IPv4/IPv6 matching, generic 403 with
  no state changes, and trusted-proxy `X-Forwarded-For` behavior with spoofed headers
  rejected by default;
- execution history pagination across identical timestamps, status filtering, limit/status
  validation, invalid cursors, tenant isolation, and PostgreSQL execution constraints;
- grouped seven-day stats for success/failure/abandoned/running and old executions.

## Important decisions and trade-offs

1. **Monitor row first for serialization.** Expected per-monitor signal rates are low and
   correctness matters more than parallel heartbeats for a single monitor. The row lock
   makes idempotency/conflict decisions deterministic without extra lock tables.
2. **Duplicate no-ops roll back read-only transactions.** Duplicate start/terminal responses
   return stored identifiers/status and release locks immediately; they never reset
   deadlines or produce side effects.
3. **Paused signals are recorded but inert.** History remains accurate while a monitor is
   paused, without reopening incidents or extending deadlines.
4. **Normalized, deduplicated CIDRs with a cap of 50.** Canonical storage avoids duplicate
   match work and prevents oversized per-monitor arrays from bloating reads. The limit is
   applied to the normalized list; this is defense-in-depth around the capability token,
   not proof of job execution origin.
5. **History uses `(started_at, internal id)` keyset pagination.** Internal bigint id breaks
   ties deterministically without exposing internal ids; clients receive only public UUIDs
   and an opaque cursor.
6. **Stats use database time and terminal `started_at` in the last seven days.** This follows
   the agreed uptime definition and avoids mixing application and database clocks.

## Known limitations and follow-ups

- Heartbeat in-process token-bucket/per-IP rate limiting and `429 Retry-After` responses are
  scheduled for M7 production hardening; no rate limiter is active yet.
- Worker deadline detection, incidents, and abandoned-execution transitions arrive in M4;
  until then, `abandoned` rows only appear through direct database state/tests.
- Notification/outbox side effects and cooldown handling arrive in M4/M5.
- `missed_incidents_7d` is always zero until M4 adds the incidents aggregation.
- Per-user monitor cap remains unconfirmed (proposed default 100) and is not enforced.
- Execution retention cleanup is not yet implemented (M7 worker task).
