# M1 — Auth and tenancy

> Status: **Delivered for review.**
> Date: 2026-12-16
> Scope: users/sessions/rate-limit schema, register/login/logout/me, Argon2id, opaque
> sessions, CSRF, Origin validation, auth throttling, request limits, security headers,
> log redaction, and real-PostgreSQL tests. No monitor, heartbeat, worker, email, or
> frontend code is included.

## What was implemented

### Schema

- `users`: UUID primary key, lower-cased unique email, Argon2id hash, timestamps, and a
  database check that stored email is lowercase.
- `sessions`: UUID primary key, SHA-256 token hash (unique, 32 bytes), expiry, revocation
  timestamp, timestamps, and a cascading user foreign key.
- `rate_limit_events`: identity primary key, HMAC-SHA256 dimension key, occurrence time, and
  a `(key_hash, occurred_at DESC)` index for sliding-window counts.
- Alembic revision `0002_auth` upgrades from the M0 baseline. It was applied, downgraded, and
  re-applied successfully; `alembic check` reports no schema drift.

### API

| Route | Behavior |
|---|---|
| `POST /api/v1/auth/register` | Validates email/password, creates the user and session, returns `201` with the user, and sets session and CSRF cookies. Duplicate email returns `409 email_taken`. |
| `POST /api/v1/auth/login` | Normalizes email, applies login throttling, verifies Argon2id, creates a new session, returns `200`, and replaces both cookies. Unknown email and wrong password both return `401 invalid_credentials` with the same message. |
| `POST /api/v1/auth/logout` | Requires a live session and a valid CSRF cookie/header pair. Revokes the server-side session, clears both cookies, and returns `204`. |
| `GET /api/v1/auth/me` | Requires a live session and returns the current user with `Cache-Control: no-store`. |

All auth responses use `Cache-Control: no-store`, including errors. Error bodies use the
shared envelope with `code`, `message`, `details`, and `request_id`.

### Security controls

1. **Passwords.** Argon2id with `time_cost=3`, `memory_cost=64 MiB`, `parallelism=4`,
   `hash_len=32`, and `salt_len=16`. Hashing and verification run in a thread pool so the
   event loop is not blocked. Passwords are 12–128 characters and may not be all whitespace.
   Unknown-email logins verify against a fixed dummy Argon2id hash so the failure path does
   the same expensive work as a real account.
2. **Sessions.** A 256-bit opaque token is generated with `secrets.token_urlsafe(32)`. Only
   its SHA-256 digest is stored. The cookie is `HttpOnly`, `SameSite=Lax`, `Path=/`, and
   `Secure` in production. Production uses the `__Host-` prefix, which prevents subdomains
   from setting a cookie for the site. Sessions have an absolute 14-day lifetime by default;
   logout sets `revoked_at`.
3. **CSRF.** The CSRF cookie is deliberately readable by the SPA. Its value is a signed,
   session-bound token of the form `v1.<session-uuid>.<nonce>.<HMAC-SHA256>`. Cookie-
   authenticated unsafe routes require an exact `X-CSRF-Token` header match and a valid
   signature for the current server-side session. Missing, mismatched, tampered, oversized,
   or cross-session tokens return `403 csrf_failed`. Unsafe `/api/v1` requests also validate
   `Origin` (falling back to `Referer` when Origin is absent) against `APP_BASE_URL`.
   Register/login are CSRF-exempt but still Origin-validated.
4. **Throttling.** Login failures are counted per HMAC-keyed email and client IP in a
   PostgreSQL sliding window. Registration attempts are counted per HMAC-keyed IP and count
   both successes and failures. Attempt events are committed before the limit check, so
   concurrent requests cannot both pass the check and then both record. A successful login
   deletes only its own attempt events, preserving earlier failure history. `429` responses
   include `Retry-After` and `details.retry_after_seconds`.
5. **Trusted proxies.** `X-Forwarded-For` is ignored unless the direct peer is in
   `TRUSTED_PROXY_CIDRS`. The rightmost untrusted hop is selected, so a client-supplied
   left-hand value cannot spoof its address through a correctly appending proxy. IPv4 and
   IPv6 are supported.
6. **Transport and request hardening.** Request bodies are capped at 64 KiB before route
   parsing, with `413 request_too_large` for oversized bodies. Responses set
   `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, and
   `Cross-Origin-Opener-Policy`; API responses also get a restrictive CSP. Production adds
   HSTS. API docs are disabled in production.
7. **Log hygiene.** JSON logs carry request IDs and route templates, not raw paths. Emails,
   Argon2 hashes, heartbeat tokens, and CSRF tokens are redacted from messages and exception
   text. Auth logs identify users only by UUID.

## Verification evidence

Run from `backend/` on Windows with Python 3.14.9 unless noted:

```text
uv run ruff check .                    # All checks passed
uv run ruff format --check .           # 44 files already formatted
uv run pytest                          # 60 passed in 10.78s
```

The suite uses real PostgreSQL 17, not SQLite. It covers registration, duplicate
case-insensitive email, weak/blank passwords, generic login failures, unknown-email timing
path, session expiry, logout revocation, two-user isolation, CSRF missing/mismatched/tampered
tokens, Origin/Referer rejection, cookie attributes, production `__Host-` cookies, login and
registration throttling, successful-login throttle cleanup, body limits, security headers,
trusted-proxy parsing, and secret-free logs.

Migration evidence:

```text
uv run alembic upgrade head            # 0001_baseline -> 0002_auth
uv run alembic downgrade 0001          # downgrade succeeded
uv run alembic upgrade head            # re-applied successfully
uv run alembic current                 # 0002_auth (head)
uv run alembic check                   # No new upgrade operations detected
```

Compose verification:

```text
docker compose up -d --build           # db, migrate, api; api healthy
GET /health/ready                      # 200 database=ok migrations=ok
docker compose exec -T api alembic current
                                       # 0002_auth (head)
```

Real HTTP flow against the Compose API:

```text
GET  /api/v1/auth/me                   # 401 unauthenticated before login
POST /api/v1/auth/register             # 201; HttpOnly session, JS-readable CSRF
GET  /api/v1/auth/me                   # 200 automatic cookie authentication
POST /api/v1/auth/logout (no CSRF)     # 403 csrf_failed
POST /api/v1/auth/logout (with CSRF)   # 204
GET  /api/v1/auth/me                   # 401 after revocation
POST login with 70 KB body             # 413 request_too_large
```

Direct database inspection after the flow showed a `$argon2id$` password hash (97 characters)
and a 32-byte session token digest. The raw password and raw session token are not stored.

## Important decisions and trade-offs

1. **PostgreSQL for throttling.** It avoids adding Redis while giving atomic, shared windows
   across API replicas. The write-before-count ordering is the important correctness property;
   a simple check-then-insert would permit a concurrent burst past the limit.
2. **Double-submit CSRF with a signed token.** The token is bound to the session ID, so a
   token from another session cannot be replayed. The cookie remains readable because the SPA
   must copy it into the header; this is safe only because the signature and session binding
   make arbitrary values invalid.
3. **Generic login failures.** The API does not reveal whether an email exists. Registration
   still returns `409 email_taken` because the approved API contract requires it; that is a
   known account-enumeration trade-off.
4. **Login throttling can lock out a real account.** An attacker who knows an email can spend
   the per-email budget and temporarily block it. This is accepted for brute-force resistance;
   per-IP limits and monitoring are the operational mitigations.
5. **No session/IP binding.** Session theft is mitigated by `HttpOnly`, `Secure`, the
   `__Host-` prefix in production, and an absolute lifetime, not by IP or user-agent binding.
   Mobile networks and proxies make such binding unreliable.
6. **No active sweeper yet.** Expired sessions and untouched rate-limit rows remain until a
   later worker sweep. Indexes and opportunistic cleanup exist; the worker milestone will add
   scheduled deletion.

## Known limitations and follow-ups

- No email verification, password reset, MFA, account deletion, or session management UI.
- No CORS setup; the planned dashboard is same-origin behind Caddy.
- No browser end-to-end test yet; M1 uses TestClient and a real HTTP smoke flow.
- No Caddy/production Compose, TLS termination, or edge rate limits yet (M7).
- GitHub Actions run
  [`49625108378`](https://github.com/amaankhan4/cronpulse/actions/runs/49625108378)
  completed successfully for the initial push, including backend quality/tests and the Docker
  image build.
- M2 (monitors and secrets) and later milestones have not started.

## Review checklist

1. Approve the schema and API contract above.
2. Approve the Argon2id parameters and the 14-day absolute session lifetime.
3. Approve the CSRF/Origin and Postgres-throttling trade-offs.
4. Confirm the `TRUSTED_PROXY_CIDRS` behavior for the eventual reverse proxy.
5. Approve proceeding to **M2 only**: monitor CRUD, one-time heartbeat URL, secret hashing,
   and tenant-scoped repository tests.
