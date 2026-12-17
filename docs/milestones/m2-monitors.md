# M2 — Monitors and secrets

> Status: **Delivered for review.**
> Date: 2026-12-17 (implementation began 2026-12-16)
> Scope: monitors schema/migration, monitor CRUD and lifecycle, validation, one-time
> heartbeat URL, SHA-256 secret hashing, tenant-scoped repository, cursor pagination helper,
> and real-PostgreSQL tests. Heartbeat ingestion, executions/incidents, the worker, email
> delivery, and the frontend are not included.

## What was implemented

### Schema

Alembic revision `0003_monitors` adds the `monitors` table:

- UUID primary key and `user_id` foreign key to `users` with `ON DELETE CASCADE`.
- `name` (`varchar(100)`, non-blank check), optional `description` (`varchar(1000)`).
- `interval_seconds` check `10 … 2,592,000` (10s–30d) and `grace_seconds` check
  `0 … 604,800` (0–7d).
- `status` check in `pending`, `healthy`, `late`, `failed`, `paused`.
- `heartbeat_token_hash bytea NOT NULL UNIQUE` (32-byte SHA-256 digest; raw token never
  stored).
- `paused_at`, `next_due_at`, `last_heartbeat_at`, `last_alert_enqueued_at`,
  `status_changed_at`, `created_at`, and `updated_at` as UTC `timestamptz`.
- Consistency checks: `(status = 'paused') = (paused_at IS NOT NULL)` and
  `(status = 'paused') = (next_due_at IS NULL)`.
- Partial due index `ix_monitors_due (next_due_at) WHERE status IN ('pending','healthy') AND
  paused_at IS NULL`, listing index `(user_id, created_at DESC, id DESC)`, and
  `(user_id, status)` index.

The model metadata and migration match: `alembic check` reports no drift. The migration was
upgraded, downgraded to `0002_auth`, and re-upgraded successfully.

### API

| Route | Contract |
|---|---|
| `POST /api/v1/monitors` | Session + CSRF. Accepts `{name, description?, interval_seconds, grace_seconds, alerts_enabled?}`. Creates a `pending` monitor with `next_due_at = db now() + interval + grace` and returns `201` with monitor fields plus `heartbeat_url` once and `Cache-Control: no-store`. |
| `GET /api/v1/monitors` | Session. Filters by `status`; `limit` defaults to 20 (1–100) and accepts an opaque `cursor`. Returns `{items, next_cursor}`, newest first by `(created_at, id)`. Never returns tokens or URLs. |
| `GET /api/v1/monitors/{id}` | Session. Returns monitor fields and stats; never returns tokens or URLs. Missing and foreign IDs both return `404 monitor_not_found`. |
| `PATCH /api/v1/monitors/{id}` | Session + CSRF. Partial edit of `name`, `description` (nullable), `interval_seconds`, `grace_seconds`, `alerts_enabled`; unknown fields and empty bodies are rejected with `422`. Schedule edits reset `next_due_at = db now() + new interval + new grace` only for `pending`/`healthy` monitors. |
| `POST /api/v1/monitors/{id}/pause` | Session + CSRF. Any unpaused state becomes `paused`: `paused_at = db now()`, `next_due_at = NULL`, `status_changed_at = db now()`. Already-paused returns `409 monitor_already_paused`. |
| `POST /api/v1/monitors/{id}/resume` | Session + CSRF. Only `paused` becomes `pending` with `paused_at = NULL` and `next_due_at = db now() + interval + grace`. Non-paused returns `409 monitor_not_paused`. |
| `POST /api/v1/monitors/{id}/rotate-heartbeat` | Session + CSRF. Replaces the stored hash immediately and returns the monitor plus the new `heartbeat_url` once with `Cache-Control: no-store`. |
| `DELETE /api/v1/monitors/{id}` | Session + CSRF. Hard deletes the owned monitor and returns `204`; repeat/foreign/missing IDs return `404 monitor_not_found`. Future child tables cascade from `monitors`. |

All monitor success responses use `Cache-Control: no-store`; errors use the shared envelope
with `request_id`. Validation details omit submitted values, as in M1.

### Heartbeat URL and secret handling

- Tokens are `cp_hb_` plus 32 random bytes encoded as base64url
  (`secrets.token_urlsafe(32)`, 256 bits of entropy).
- The full URL is `{APP_BASE_URL}/api/v1/hb/{token}`; the heartbeat action suffix
  (`/start`, `/success`, `/fail`) is added by the M3 routes.
- Only `SHA-256(token)` is stored, as a 32-byte digest in `heartbeat_token_hash`.
- The raw URL/token appears only in the create and rotate responses (`heartbeat_url` field).
  `MonitorRead` excludes both the URL and hash, so list, detail, patch, pause, resume, and
  delete responses never expose them.
- Rotation locks the monitor row, writes the new digest, commits, and returns the new URL;
  the old digest is gone immediately, so the old token cannot authenticate in M3.
- Service logs include monitor/user UUIDs only. The existing JSON log formatter already
  redacts `cp_hb_...` patterns; tests verify raw and formatted logs contain neither the old
  nor the new token.

### Tenant-scoped repository and pagination

`app/repositories/monitors.py` contains `MonitorRepository`, bound to the authenticated
`user_id`. Every `SELECT`, `UPDATE`, `DELETE`, and `INSERT` is scoped to that user; foreign
monitor IDs are indistinguishable from missing IDs. State-changing methods first lock the
owned monitor row with `SELECT ... FOR UPDATE` before checking state and updating.

`app/services/cursor.py` encodes `(created_at_microseconds, UUID)` as canonical unpadded
base64url JSON (max 256 characters) and decodes it with strict shape, type, UUID, and
overflow validation. Malformed cursors return `400 invalid_cursor`. The repository applies
keyset pagination using the row-value comparison
`(created_at, id) < (:cursor_created_at, :cursor_id)` in descending order, using the
`(user_id, created_at DESC, id DESC)` index. Cursors are not authorization: `user_id` is
always part of the query, so another user's cursor cannot expose or fetch foreign rows.

### Validation and state details

- Create/update request models forbid unknown fields, trim `name`/`description`, reject
  blank names and NUL characters, reject non-strict integers for durations (strings,
  floats, booleans), and enforce all numeric bounds both in Pydantic and PostgreSQL checks.
- `PATCH` distinguishes omitted fields from explicit `null`: `description: null` clears the
  description, while null for non-nullable fields is rejected. An empty PATCH is rejected.
- Deadline and status timestamps use PostgreSQL `now()` rather than application clocks.
  Schedule edits on `late`/`failed` monitors update the schedule fields but leave
  `next_due_at` unchanged; schedule edits while paused keep `next_due_at` null and take
  effect on resume.
- `MonitorStats` is present in monitor responses with the M3 contract shape. Because
  execution and incident tables do not exist yet, M2 truthfully reports no runs:
  `success_rate_7d: null` and zero counts. M3 will populate the grouped query without
  changing the response shape.

## Verification evidence

Run from `backend/` on Windows with Python 3.14.9:

```text
uv run ruff check .                    # All checks passed
uv run ruff format --check .           # 58 files already formatted
uv run pytest                          # 110 passed in 24.30s
```

The suite uses real PostgreSQL 17, not SQLite. M2 adds 50 tests covering:

- create/list/detail/patch/delete success paths and response headers;
- create and patch validation, strict types, unknown fields, blank/NUL values, bounds;
- DB clock deadline math and state invariants;
- pause/resume transitions, conflict codes, schedule edits across statuses;
- opaque cursor round-trip, malformed cursors, filtering, default limit, multi-page
  ordering, and cursor tenant isolation;
- cross-tenant `404 monitor_not_found` on every route, with owner state/hash unchanged;
- unauthenticated `401`, missing/wrong CSRF `403`, and bad Origin `403`;
- SHA-256 storage (raw token absent from DB rows), one-time URL responses, and rotation
  replacing/removing the old digest;
- old and rotated tokens absent from raw and formatted logs;
- schema constraints (interval range, paused consistency, non-blank name).

Migration evidence:

```text
uv run alembic current                 # 0003_monitors (head)
uv run alembic downgrade 0002_auth     # downgrade succeeded
uv run alembic current                 # 0002_auth
uv run alembic upgrade head            # re-applied successfully
uv run alembic check                   # No new upgrade operations detected
```

Compose and real HTTP verification:

```text
docker compose up -d --build           # db, migrate, api healthy
GET /health/ready                      # 200 {"status":"ok","checks":{"database":"ok","migrations":"ok"}}
docker compose exec -T api alembic current
                                       # 0003_monitors (head)
```

Real HTTP smoke flow against the Compose API (temporary user removed afterward):

```text
create=201 status=pending hash_len=64 no_store=no-store
list+detail=200 secret_absent=true
patch=200 name=Smoke renamed deadline_delta=660
pause=200 status=paused next_due_at=null
resume=200 status=pending deadline_delta=660
rotate=200 new_token=true old_hash_removed=true
delete=204 followup=404 row_removed=true
api_logs secret_absent=true
```

Direct database checks confirmed the stored 64-hex-character digest matches the SHA-256
of the raw token, the raw token does not appear in the JSON row representation, rotation
replaces the digest, and deletion removes the row.

GitHub Actions:

- The Node 20 deprecation annotations were resolved by updating `actions/checkout` to `v7`
  and `astral-sh/setup-uv` to its Node 24 major tag `v7` (`1d25a9d`, `6e5219e`). Run
  [`49847266651`](https://github.com/amaankhan4/cronpulse/actions/runs/49847266651) on
  `6e5219e` succeeded with zero annotations after that action fix.
- M2 run
  [`49850360134`](https://github.com/amaankhan4/cronpulse/actions/runs/49850360134) for
  `4bd9263` completed successfully: both **Backend quality and tests** and **Backend image
  build** passed, and the annotations API returned `[]` for both checks.

## Important decisions and trade-offs

1. **Database clock for deadlines.** All deadline and lifecycle timestamps are computed by
   PostgreSQL in the same statement/transaction as the state change, so responses and tests
   use one authoritative clock and avoid client clock trust.
2. **Row locks around lifecycle/rotation edits.** `SELECT ... FOR UPDATE` serializes pause,
   resume, schedule edits, and rotation per monitor, preventing lost updates and
   check-constraint races. Create and delete use single atomic statements.
3. **Schedule edits only reset active deadlines.** Pending/healthy monitors get a fresh
   deadline to avoid surprise instant-late behavior. Late/failed monitors keep their
   existing deadline because the outage is already represented by state; paused monitors
   keep a null deadline and get a fresh one on resume.
4. **Explicit state-conflict codes.** `monitor_already_paused` and `monitor_not_paused`
   make 409 responses actionable without exposing ownership information. Foreign and
   missing IDs share `404 monitor_not_found`.
5. **Strict, minimal PATCH semantics.** Unknown fields (including attempts to set
   `status`, `heartbeat_url`, or hashes) are rejected; `description: null` clears the field.
6. **Cursor is opaque, not authorization.** Cursor contents are validated canonical
   base64url keyset positions, not encrypted or signed. They contain no secret, and tenant
   scoping is enforced independently on every query. This avoids adding cursor state or
   signing keys while keeping keyset pagination index-friendly.
7. **Empty stats shape in M2.** The contract lists stats on monitor list/detail responses;
   M2 returns the final field names with no-run values until M3 adds execution/incident
   aggregation. The alternative—omitting the field now—would force a breaking client
   shape change later.

## Known limitations and follow-ups

- Heartbeat ingestion routes (`POST /api/v1/hb/{token}/start|success|fail`) do not exist
  yet; generated URLs cannot be called until M3. Rotation invalidation is verified at the
  stored-hash level now and will be enforced by token lookup in M3.
- Executions/incidents/notifications tables and execution/incident history endpoints are M3+
  work. M2 delete relies on the `monitors` table's foreign-key contract that those future
  child tables will declare `ON DELETE CASCADE`.
- Stats aggregation is a truthful empty placeholder until M3.
- Per-user monitor cap (`100` proposed in the threat model) is not implemented yet; the
  draft plan left the cap as an open question. Confirm whether to add it in M3/M7.
- Optional per-monitor source-CIDR allowlist remains scheduled for M3 as recorded in
  `docs/phase-1-plan.md`; it is defense-in-depth, not execution proof.
- No frontend, worker, email, or Caddy/TLS yet.

## Review checklist

1. Approve the `monitors` schema, constraints, indexes, and migration `0003_monitors`.
2. Approve the lifecycle semantics, especially schedule edits for late/failed monitors and
   the pause/resume conflict codes.
3. Approve the heartbeat URL format/base path and SHA-256-only storage with one-time
   create/rotate responses.
4. Approve cursor encoding/keyset pagination, default limit 20/max 100, and explicit error
   codes.
5. Confirm the empty M2 `stats` shape is acceptable until M3 completes the grouped query.
6. Approve proceeding to **M3 only**: executions migration, heartbeat `start`/`success`/
   `fail` with idempotency/conflict rules, monitor row locking, execution history, stats
   query, and the approved optional source-CIDR allowlist.
