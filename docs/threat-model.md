# CronPulse Threat Model and Security Review

> Review date: 2026-12-27 (M7 hardening review)
> Scope: single-host MVP deployment (FastAPI API, Polling worker, PostgreSQL 17, Caddy
> edge, React SPA) including the password reset, monitor cap, heartbeat rate limiting,
> retention, metrics, production Compose, and backup/restore features added in M7.

## 1. System, assets, and trust boundaries

```text
Untrusted Internet
  │  HTTPS (session cookie + CSRF)          │  Heartbeat token URLs (bearer capability)
  ▼                                         ▼
Caddy edge (TLS, HSTS, body cap, timeouts, NO access log, security headers)
  │  /api/*, /health/*  (only Caddy is in TRUSTED_PROXY_CIDRS)
  ▼
FastAPI API (sessions, CSRF, auth throttling, heartbeat limiter, metrics :9100)
  │  SQL (internal Compose network; PostgreSQL port never published in production)
  ▼
PostgreSQL 17  ◄──── Worker (detection, outbox email delivery, retention; metrics :9100)
                         │
                         ▼  SMTP over TLS
                      Email provider  ──►  User inbox (reset / alert emails)
```

Assets and why they matter:

- **User accounts and passwords** — account takeover would expose monitors and enable
  alert suppression. Stored as Argon2id hashes only.
- **Sessions and CSRF tokens** — impersonation or state-changing actions. Session tokens
  are opaque 256-bit values stored only as SHA-256 hashes; CSRF is a signed double-submit
  bound to the server-side session.
- **Heartbeat tokens** (`cp_hb_...`) — anyone holding one can send signals for that
  monitor. Stored only as SHA-256 hashes; returned once at create/rotate.
- **Password reset tokens** (`cp_pw_...`) — anyone holding one can change the account
  password and revoke its sessions. Stored only as SHA-256 hashes; short-lived and
  single-use.
- **Monitor/execution/incident data and alert emails** — tenant-confidential operational
  data; failure messages and monitor names are attacker-controlled text.
- **Operational secrets** — `APP_SECRET_KEY` (CSRF signing, HMAC rate-limit/limiter
  keys), database and SMTP credentials, TLS private keys (managed by Caddy).
- **Email channel and SMTP reputation** — an open relay or header injection would harm
  users and the sending domain.
- **Backups and logs** — diagnostic data that must not leak secrets or allow account
  enumeration.
- **Availability** — the API must stay responsive under heartbeat floods, credential
  stuffing, reset-email flooding, and oversized requests.

Trust boundaries:

1. **Internet ↔ Caddy**: fully untrusted input. Caddy terminates TLS and forwards only
   `/api/*` and `/health/*`; it applies body limits, timeouts, and security headers, and
   discards access logs.
2. **Caddy ↔ API**: Caddy is the only trusted proxy for `X-Forwarded-For` in the shipped
   Compose files (`TRUSTED_PROXY_CIDRS=172.29.0.0/24`, pinned network). Direct access to
   API/worker/PostgreSQL/metrics ports is not published.
3. **API/worker ↔ PostgreSQL**: database is trusted; SQL is parameterized through
   SQLAlchemy. The database is the only shared state.
4. **Worker ↔ SMTP**: outbound authenticated/TLS SMTP; responses and error strings are
   treated as untrusted text (sanitized and redacted before logging/storing).
5. **Operators/host ↔ Compose volumes**: operators control `.env.production`, backups,
   and the host. Compromise of the host or Docker daemon is out of scope.

## 2. Threat catalogue and mitigations

| # | Threat / asset | Risk | Mitigations (current implementation) |
|---|---|---|---|
| T1 | Password brute force / offline cracking | Account takeover; credential reuse | Argon2id hashes; password length 12–128 with non-whitespace check; generic login errors; dummy hash verification for unknown emails; Postgres-backed per-email (5) and per-IP (20) rolling-window throttling with `Retry-After`; no password logging; reset also re-hashes with Argon2id. |
| T2 | Session theft, fixation, CSRF, replay after logout/reset | Impersonation, state changes | 256-bit opaque tokens; SHA-256 at rest; `HttpOnly`, `SameSite=Lax`, `Secure` in production; `__Host-` cookie prefix in production; fresh session on login; absolute expiry; revocation on logout and on **every** password reset; signed double-submit CSRF + `X-CSRF-Token`; `Origin`/`Referer` validation; CSP; no tokens in browser storage. |
| T3 | Heartbeat token leakage | Forged or suppressed run signals | 256-bit token returned once at create/rotate with `Cache-Control: no-store`; SHA-256 hash at rest; immediate rotation invalidation; API logs route templates and redacts `cp_hb_*` and heartbeat paths; Caddy discards access logs; tokens never in list/detail responses, emails, or metrics; server headers/date headers disabled at uvicorn (`proxy_headers=False`). Residual: capability URL can be copied by its holder. |
| T4 | Tenant isolation / IDOR | Cross-user data access or health manipulation | UUID identifiers; every management query scoped by `user_id`; foreign IDs return 404; child resources joined through owned monitors; cross-tenant integration tests across routes including history, dashboard, settings, and notification targets. Password reset tokens resolve only their owning user. |
| T5 | Heartbeat abuse / flood | DB/CPU exhaustion, alert spam, limiter memory growth | Per-token and per-IP token buckets checked **before** DB work; bounded LRU eviction (`HEARTBEAT_RATE_LIMIT_MAX_KEYS`, default 10,000 per map); keyed by SHA-256(token) and HMAC-SHA256(IP, `heartbeat_ip` domain) so raw tokens/IPs are not held in limiter state; 429 `rate_limited` with `Retry-After` and `no-store`; per-user monitor cap default 100 (row-locked create, race-safe) limits per-account surface; 64 KB request cap; execution/message limits. |
| T6 | Password reset abuse and account enumeration | Reset-email bombing, account discovery, token guessing/replay | Forgot endpoint always returns identical `202` JSON/generic message with `no-store` for known and unknown emails (unknown emails still consume throttle slots); rate limits per email (3) and IP (10) for forgot, IP (10) for reset; tokens are 256-bit random values (`cp_pw_` + 43 URL-safe chars), hashed SHA-256 at rest, validated by strict format; 45-minute default TTL (30–60 allowed); single-use with user-row lock ordering (user → token) to prevent races and deadlocks; requesting a new reset deletes previous unused tokens and cancels/scrubs pending reset emails; successful reset marks all unused tokens used, revokes all sessions, clears cookies; invalid/expired/reused/superseded/malformed tokens share the same `400 invalid_reset_token` error; reset links are never written to API logs (and Caddy access logs are discarded); reset email bodies are scrubbed on sent/failed/cancelled/stale-lock failure; error text and logs redact emails and `cp_pw_*`; reset target is constrained by DB check (`kind='password_reset'` has null monitor/incident). |
| T7 | Reset link interception or leakage | Account takeover | Link requires TLS in production (`APP_BASE_URL` must be `https://`; HSTS); reset SPA page strips `?token=` from the URL via `history.replaceState` on mount and `Referrer-Policy: no-referrer` is set; token usable once and expires; never persisted in browser storage; only in the queued email body until sent/cancelled/failed, then scrubbed. Residual: inbox compromise or shoulder surfing before use is out of scope. |
| T8 | Alert spam / email relay abuse | Inbox flooding; sending-domain reputation | Recipient is always the account email (no user-supplied recipient/headers); per-incident unique dedupe keys; one open incident per monitor (partial unique index); cooldown default 300 s; retry cap/backoff; permanent failure classification; CR/LF and control characters stripped from subjects; plain-text/HTML escaping; reset-email rate limits; optional authenticated SMTP. |
| T9 | SQL injection | Data theft or modification | SQLAlchemy ORM/Core parameterized expressions only; whitelisted filter/enum values; strict Pydantic validation; no raw SQL string interpolation (retention/notification queries are expression-based). |
| T10 | Stored XSS / HTML or header injection | Session theft, defacement, phishing | React escapes monitor names/descriptions/failure messages; no `dangerouslySetInnerHTML`; email templates escape HTML and sanitize subjects; API returns JSON with `Content-Security-Policy` default-deny for non-doc routes; Caddy applies tight CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`, etc.) to the SPA; `X-Content-Type-Options: nosniff`. |
| T11 | CSRF on reset/forgot endpoints | Forced reset-email sending or reset completion | Public auth endpoints are CSRF-exempt (no session needed) but unsafe requests still pass `Origin`/`Referer` validation when present (`validate_origin`); reset requires possession of the emailed token; responses set `Cache-Control: no-store`. |
| T12 | DoS on API / resource exhaustion | Outage, DB pool exhaustion | `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`, connect/pool timeouts; bounded pool sizes documented against PostgreSQL `max_connections`; cursor pagination caps; worker batches (`FOR UPDATE SKIP LOCKED`); 64 KB body cap at both API middleware (buffered even for chunked bodies) and Caddy (`request_body max_size 64KB`); Caddy reverse-proxy dial/response/read/write timeouts; bounded in-process limiter maps; metrics header/request limits; `graceful_shutdown_seconds` drain. Residual: no global edge rate limit in CI reference; single host has no horizontal capacity. |
| T13 | Metrics information disclosure / cardinality bomb | Secret leak, memory exhaustion | Metrics server binds only to container metrics port `9100`, never published by Compose or proxied by Caddy; supports only `GET`/`HEAD /metrics`; fixed metric names and bounded label domains (`method` normalized with `OTHER`, `route` from FastAPI route templates or `unmatched`, fixed signal/result/status/kind/resource/params values); no user/monitor IDs, emails, tokens, raw paths, or query strings in labels; tests assert sensitive values are excluded and unmatched routes collapse to bounded labels; 8 KB header cap, 64 header lines, 5 s request timeout, `no-store`. |
| T14 | Config/secret leakage | Full compromise via repo or logs | `.env` and `.env.*` gitignored (only sanitized `.env.example`); production Compose uses required `${VAR:?}` interpolation and fails fast; production settings reject non-HTTPS base URL, console email backend, `SMTP_SECURITY=none`, insecure session cookie override, short secrets, missing SMTP host/from; API/worker JSON logs redact emails, Argon2 hashes, `cp_hb_*`, `cp_pw_*`, CSRF tokens, and exception text; worker error strings sanitized/redacted; Caddy access log discarded; SQLAlchemy/pydantic hide internals; production docs/OpenAPI disabled. |
| T15 | Forged proxy headers | Bypassing throttling/CIDR or spoofing logs | `X-Forwarded-For` honored only when the direct peer is in `TRUSTED_PROXY_CIDRS`; production Compose pins subnet `172.29.0.0/24` and trusts it, publishing only Caddy; uvicorn's own proxy-header handling disabled (`proxy_headers=False`); no forwarded headers are logged. |
| T16 | Worker crash / SMTP failure / shutdown loss | Lost or stuck alerts; duplicate email | Durable PostgreSQL outbox; claim with `SKIP LOCKED`; retry backoff with jitter; permanent error classification; stale `sending` lock recovery (scrubbing reset bodies if max attempts exhausted); graceful shutdown releases claimed-but-unsent rows back to pending and decrements attempts; pause cancels unsent; monitor delete cascades; readiness flips to 503 before API drain. Residual: at-least-once email delivery (duplicate possible only after SMTP acceptance before DB commit). |
| T17 | Retention cleanup blast radius | Long locks, accidental data loss | Deletes only policy-aged rows; selects bounded ID batches (5,000) and commits each batch separately (max 20 batches per resource per run); indexed predicates (`executions.started_at`, `sessions.expires_at`, `rate_limit_events.occurred_at`, `password_reset_tokens.expires_at`); notifications pruned separately by outbox loop; incidents/monitors kept until explicit user delete; deletions counted in logs/metrics only. |
| T18 | Migration / schema drift / failed deploy | Data loss or downtime | Alembic-only migrations run transactionally by one-shot `migrate` with `service_completed_successfully` gating API/worker; readiness requires schema revision = code head; CI runs `alembic upgrade head` + `alembic check`; backup before migrations, documented downgrade with data-loss warning for `0007_password_reset` reset-notification rows. |
| T19 | Backup theft, tampering, or failed restore | Data breach or unrecoverable outage | Dumps written mode `600` (`chmod` best-effort on Windows), checksum sidecar verified on restore, archive readability verified before publishing/restoring; restore refuses to overwrite the live DB without `CONFIRM_RESTORE=yes`; `--single-transaction --clean --if-exists`; runbook instructs stopping writers, rehearsal into scratch DB, and off-host encrypted storage. Residual: scripts do not encrypt archives themselves; operator must encrypt off-host copies. Backups contain account emails, alert bodies, hashed credentials/tokens/sessions, and — for queued or in-flight reset emails — a short-lived single-use reset link until that row reaches `sent`/`cancelled`/`failed` (terminal reset bodies are scrubbed); no plaintext passwords or heartbeat tokens. |
| T20 | Supply chain / container compromise | Vulnerable dependency or root escape | Locked `uv.lock` / `package-lock.json`; pinned minimal images (Python 3.14-slim, Node 24-alpine, Caddy 2-alpine, PostgreSQL 17-alpine); non-root backend/frontend containers; minimal npm deps; no new backend dependency for M7 metrics (stdlib implementation); CI builds both images and validates configs. |
| T21 | Clock skew / DST | False late or expiry behavior | All deadlines, token expiries, and retention cutoffs use database `now()` and UTC `timestamptz`; client timestamps ignored; NTP assumed on host. |

## 3. M7 change-specific review notes

### Password reset

- **Token design**: 256 bits of entropy; SHA-256 (not Argon2) is appropriate for storage
  because the token is unguessable random data, avoiding per-request Argon2 cost while
  letting lookups hash the presented value. The strict `cp_pw_` regex prevents arbitrary
  token strings from reaching queries.
- **Race safety**: reset issuance locks the user row before deleting old tokens and
  cancelling old pending reset notifications; confirmation locks the user row and then the
  token row (`FOR UPDATE`). Concurrent confirmations of the same token serialize: only one
  sees `used_at IS NULL`/unexpired, and the password/session updates commit atomically.
  Lock order matches other flows (user first).
- **Outbox coupling**: `notifications.monitor_id`/`incident_id` became nullable with a new
  check constraint ensuring reset emails have no monitor/incident and incident emails have
  both. Existing incident dedupe/queries are unaffected; reset emails use their own
  `password_reset:{token_hash_hex}` dedupe key. Downgrade deletes reset-email rows because
  they cannot satisfy the old non-null columns (documented operationally).
- **Minimising token lifetime in DB**: the plaintext token exists only in the queued email
  body; on `sent`, `failed`, `cancelled`, or stale-lock terminal failure the body columns
  are cleared. A `sending` row cancelled concurrently may have been sent or not; the
  database cancellation wins for future retries, and the worker's conditional status
  updates prevent a cancelled row from being resurrected.
- **Enumeration**: response payload, status code, and timing are dominated by the same
  throttle writes and Argon2 only runs on confirmation, not on forgot; unknown emails are
  still counted in throttling and return the same response. Admin/API errors never echo
  whether an account exists.
- **Frontend**: reset page reads the token once into React state and immediately removes
  the query string via `history.replaceState` (limits history/referrer exposure); it is
  accessible while signed in or out so a reset link still works in a browser with an old
  session; the generic `401` auth handler does not trigger on forgot/reset paths.

### Monitor cap

- `MAX_MONITORS_PER_USER` default **100** (range 1–10,000). Creation first locks the
  owner's `users` row with `FOR UPDATE`, then counts monitors in the same transaction.
  Concurrent create requests for one user serialize on the user row, so the cap cannot be
  overshot; integration test launches concurrent creations at the boundary and asserts
  exactly the allowed count. Deletion frees capacity immediately; lowering the cap below
  an account's existing count blocks new creation but does not delete or stop existing
  monitors.

### Heartbeat rate limiter

- Buckets are checked before any database transaction; both token and IP buckets must
  allow a request. Denied calls do not consume tokens (no starvation of healthy traffic
  from a rejected attempt) and report whole-second `Retry-After` (minimum 1) plus
  `details.retry_after_seconds`.
- Limiter state is intentionally **process-local** (no Redis dependency). With N API
  replicas the effective burst is at most N × configured burst and LRU eviction can give
  an idle key a fresh bucket. Accepted for the single-host reference deployment (one API
  replica), documented in README/runbook/milestone M7. A shared limiter is a future
  measured need.
- IP keys use HMAC-SHA256 with `APP_SECRET_KEY` and action `heartbeat_ip`; client IP uses
  the same trusted-proxy-aware resolver as auth throttling. Rotating `APP_SECRET_KEY`
  changes limiter key digests (buckets reset, harmless ephemeral state).
- Access logs still record only route templates (`/hb/{token}/success` maps to the
  FastAPI route template in normal routing; pre-routing/unmatched requests redact any
  `/api/v1/hb/` or `/hb/` path prefix in `_safe_path`), and metrics use templates.

### Retention

- Bounded per-batch transactions avoid long locks/bloat. A very large backlog may need
  multiple hourly runs (up to 100,000 rows per resource per run); this is intentional so a
  retention run does not monopolise the database.
- Multiple worker replicas may run retention concurrently; deletes select IDs with a
  subquery and each batch is idempotent/committed separately, so the worst case is
  redundant no-op work, not data corruption. No advisory lock is used (keeps single-host
  simple); documented for future scale.
- Notification retention was already in M5 and remains in the outbox loop; password reset
  tokens are removed after expiry or 24 hours past `used_at` (limits table growth while
  preserving recent audit-ish rows without secrets).

### Metrics

- Hand-rolled registry (stdlib only) avoids adding a runtime dependency and keeps output
  format deterministic for tests. Trade-off: no process CPU/memory or Python GC metrics
  built in — deploy standard container-level monitoring alongside.
- Separate minimal HTTP server on the internal port keeps `/metrics` off the public API
  and out of Caddy routing. It is visible only to other containers/scrapers attached to
  the internal Compose network; production Compose never publishes 9100.
- Counters are in-memory per process (API and worker separately) and reset on restart, as
  Prometheus clients normally behave; use Prometheus `rate()`/`increase()`. Tests reset
  the global registry and assert bounded labels and absence of secrets/IDs.

### Production edge and Compose

- Caddy terminates TLS with automatic ACME for `CRONPULSE_DOMAIN`, redirects HTTP to
  HTTPS, sets HSTS one year with `includeSubDomains`, strips `Server`, applies
  `request_body max_size 64KB` and proxy/transport timeouts, and explicitly discards
  access logs so reset query tokens and heartbeat URLs never hit proxy logs. Caddy's own
  error/startup logs remain for troubleshooting.
- Only `web` publishes ports (80/tcp, 443/tcp, optional 443/udp). PostgreSQL, API, worker,
  and metrics have no published host ports; `api` and `worker` merely `expose: 9100` for
  network-internal scraping. A loopback-only Caddy listener (`127.0.0.1:8081`) backs the
  container healthcheck without exposing a new port.
- Production values are required at Compose interpolation time; the production settings
  validator additionally rejects insecure runtime combinations. The production image
  intentionally does not mount the development test-database init script.
- `deploy/backup.sh`/`deploy/restore.sh` rely on the `db` container's tools and env; they
  validate dump readability and checksums, require explicit confirmation for overwriting
  the live DB, and support non-destructive scratch restore rehearsal. They do not provide
  scheduling, encryption, or off-host shipping (runbook provides cron + expectations).

## 4. Residual risks accepted for MVP

- No MFA, email verification, account deletion, or team roles (single-user accounts);
  password reset now exists but trusts the user's email inbox.
- Password reset and login do not reveal whether an email exists, but SMTP/provider
  timing or delivery differences are outside application control.
- Heartbeat rate limiting is per API process (N replicas → up to N × bursts; LRU
  eviction resets idle keys). Auth and reset throttling remain PostgreSQL-backed and
  shared across replicas.
- Email delivery is at-least-once (possible duplicate after SMTP acceptance before DB
  commit); alert/reset outbox rows dedupe within the database.
- Metrics are process-local and unauthenticated on the internal network; rely on network
  isolation, never publish 9100.
- The production reference is a single Docker host: no HA, no zero-downtime restarts, and
  a host/disk failure affects service and volumes. Backups are logical dumps that the
  operator must encrypt and copy off-host; restore is manual per runbook.
- No application-level field encryption at rest; TLS protects transport. Secrets live in
  `.env.production`/Compose env and must be protected on the host.
- Automatic HTTPS depends on public DNS pointing at the host and reachable ports 80/443;
  the local smoke test validated Caddy with a localhost issuer, not public ACME issuance.
- Load-test evidence is limited to one development laptop (see
  [`docs/load-testing.md`](load-testing.md)): the single API process saturates at ~83 req/s,
  multi-replica behavior and 500/1,000 req/s targets are unmeasured, retention at
  multi-million-row scale was not exercised, and k6 ran on the same host as the API.

## 5. Review outcome

No unresolved high-severity design issues were found for the single-host MVP scope. The
items above are documented and covered by tests where automatable (auth/CSRF, tenant
isolation, token hashing/redaction, reset single-use/expiry/rate limits/session
revocation, reset outbox scrubbing, monitor cap race safety, heartbeat limiter burst/LRU/
429, retention batching/cutoffs, metrics label exclusion/exposure, config fail-fast,
backup/restore rehearsal). Load behavior and multi-replica concerns remain for Phase 5.
