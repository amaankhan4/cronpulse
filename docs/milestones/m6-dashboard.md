# M6 — React dashboard and Compose edge

> Status: **Delivered for review.**
> Date: 2026-12-25 (implementation began 2026-12-24)
> Scope: tenant-scoped dashboard summary API, Vite + React + TypeScript single-page
> dashboard (auth, overview, monitor create/detail/edit, history pagination, lifecycle
> actions, notification settings), responsive hand-written CSS, Vitest + Testing Library
> coverage, frontend CI and container image build, and a Caddy development edge serving the
> SPA and proxying the API in Compose.

## What was implemented

### Dashboard summary API

`GET /api/v1/dashboard/summary` (session auth, `Cache-Control: no-store`) returns:

- `counts`: `total`, `healthy`, `late`, `failed`, `pending`, `paused` — grouped directly from
  the authenticated user's monitors only.
- `active_incidents`: count of unresolved incidents joined through owned monitors.
- `recent_executions`: the latest 20 executions across all owned monitors, ordered by
  `(started_at DESC, id DESC)`, each with `execution_id`, `monitor_id`, `monitor_name`,
  `status`, `started_at`, `completed_at`, `duration_ms`, `failure_message`, and
  `last_heartbeat_at`.

The query joins `executions`/`incidents` to `monitors` with a `user_id` predicate, so foreign
tenants' monitors and history are never counted or returned. Responses contain no heartbeat
tokens, URLs, or account secrets. Tests cover unauthenticated access, empty accounts, all
five monitor statuses with active incidents, abandoned executions, ordering, the 20-row cap,
tenant isolation, and secret non-disclosure.

### Frontend application

A new `frontend/` Vite + React 19 + TypeScript 7 single-page app uses React Router 7, a
native `fetch` wrapper, and hand-written CSS. There is no state management or UI kit
dependency and no secret persistence in browser storage.

Routes and behavior:

- `/login`, `/register`: auth screens; boot calls `GET /auth/me`; authenticated users are
  redirected away from public-only routes, and anonymous users hitting protected routes are
  sent to `/login` with the attempted location preserved. Signing out clears the session.
- `/`: overview with summary count cards (including active incidents), monitor cards
  (status, schedule, seven-day stats, alert state, next due/last heartbeat, description),
  cursor-based "Load more" for monitor cards, recent executions, manual Refresh, and a
  visible empty state. Summary data polls every 20 seconds while the tab is visible and
  refreshes immediately when the tab becomes visible again; overlapping polls are skipped.
- `/monitors/new`: monitor creation form with interval and grace duration inputs (seconds
  through days), schedule constraints, validation feedback, the optional source-CIDR
  allowlist, and a prominent warning that dynamic IPs and shared NAT/proxies can cause
  heartbeats to be rejected with a generic 403. On success the one-time heartbeat URL is
  revealed with a `/start`, `/success`, `/fail` usage hint, copy-to-clipboard action, and
  navigation actions. The URL is kept only in React state and is never written to
  `localStorage`, `sessionStorage`, cookies, or any route URL.
- `/monitors/:monitorId`: monitor detail with status, schedule, seven-day stats, config
  summary, and edit form; rotate-heartbeat and delete confirmations; pause/resume; rotated
  URL reveal that can be hidden; and refreshable, cursor-paginated execution history (with
  status filter) and incident history (with kind filter). A missing or foreign monitor shows
  a not-found state. The monitor polls every 20 seconds while visible.
- `/settings/notifications`: delivery status (console development warning vs SMTP
  configured/missing), account recipient, backend, cooldown, per-monitor alert switches, and
  bulk enable/disable actions with error and success feedback.
- Unknown routes redirect to the overview. React escapes all user-controlled monitor names,
  descriptions, and failure messages as text. Pause/resume/rotate/delete/edit/toggles send
  the CSRF header through the shared API client.

The API client in `src/api/client.ts` sends `credentials: "include"`, reads the CSRF token
from `cronpulse_csrf` or `__Host-cronpulse_csrf`, attaches `X-CSRF-Token` to unsafe methods,
parses the standard error envelope (including validation details and request IDs), maps
network failures to a friendly error, and notifies auth state on unexpected 401s from
non-login/register requests.

Responsive styles target desktop, tablet, and mobile widths: collapsible header navigation,
single-column cards/forms below 640px, two-column summary tiles, horizontally scrollable
data tables with a minimum table width, full-width secret controls, and reduced-motion
support. Focus-visible outlines, labeled form controls, `role="switch"` toggles, live status
messages, and error/retry banners are implemented.

### Caddy edge, Compose, and CI

`frontend/Dockerfile` is a multi-stage build: `node:24-alpine` installs the locked npm
dependencies and runs `npm run build`; `caddy:2-alpine` serves the output as a non-root user
(UID/GID 65532) with writable Caddy XDG directories under `/tmp`.

`frontend/Caddyfile`:

- disables the admin API and automatic HTTPS for the development HTTP edge (production
  TLS/HSTS remains M7 work);
- reverse-proxies `/api/*`, `/health/*`, `/docs`, `/redoc`, and `/openapi.json` to
  `api:8000` (streaming/compression enabled);
- serves `/srv` with SPA fallback to `/index.html` for deep links;
- sets CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy`, and removes `Server` on SPA
  responses (API responses keep their own security headers);
- configures no access log, and the API's own heartbeat-path redaction remains active, so
  heartbeat tokens cannot appear in proxy or API request logs.

`docker-compose.yml` now adds a `web` service built from `frontend/`, publishing
`8000:80` (container port 8080) and waiting for the API health check. The `api` service no
longer publishes a host port; all browser traffic goes through Caddy at
`http://localhost:8000`, matching `APP_BASE_URL=http://localhost:8000`. The Compose network
subnet is pinned to `172.29.0.0/24` and `TRUSTED_PROXY_CIDRS` defaults to that subnet so the
API trusts only the bundled Caddy for `X-Forwarded-For` (used by auth throttling and source
CIDR allowlists). The web health check probes `/health/live` through Caddy.

CI adds a `frontend` job (Node 24, npm cache from `frontend/package-lock.json`, `npm ci`,
`npm run typecheck`, `npm test`, `npm run build`). The `docker` job now depends on both
`backend` and `frontend` and builds both the backend and frontend images.

## Verification evidence

### Backend

Run from `backend/` on Windows with Python 3.14:

```text
uv run ruff format --check .             # 99 files already formatted
uv run ruff check .                      # All checks passed
uv run pytest -q                         # 204 passed in 72.48s
uv run alembic current                   # 0006_notifications (head)
uv run alembic check                     # No new upgrade operations detected
```

M6 adds 4 dashboard tests to M5's 200 (total 204). Alembic schema is unchanged by M6.

### Frontend

Run from `frontend/` with Node 24 / npm 11:

```text
npm ci                                   # 104 packages, 0 vulnerabilities
npm run typecheck                        # tsc --noEmit, clean
npm test                                 # 9 files, 26 tests passed
npm run build                            # built in ~0.25s
  dist/index.html                        0.59 kB (gzip 0.36 kB)
  dist/assets/index-3pXkPBg1.css        15.77 kB (gzip 4.16 kB)
  dist/assets/index-BHSS0HQI.js        310.25 kB (gzip 93.63 kB)
```

The 26 Vitest + Testing Library tests cover: API client CSRF cookie/header handling, error
envelope parsing, validation/network/401 behavior; schedule conversion and validation;
heartbeat URL copy/dismiss and usage hint; create-monitor validation and one-time URL
non-persistence; auth boot, route guards, login/register/logout; dashboard counts,
monitor cards, recent executions, text-only rendering of HTML-looking messages, error
retry; execution and incident cursor pagination/filter/retry; monitor detail edit,
rotate, pause/resume, delete, not-found, and CSRF on unsafe requests; notification settings
delivery display plus per-monitor and bulk toggles.

### Compose and browser smoke verification

- `caddy validate` accepted the Caddyfile; `docker compose config --quiet` passed; the
  frontend image built successfully.
- `docker compose up -d --build --remove-orphans` brought up `db` (healthy), `api`
  (healthy), `web` (healthy, uid 65532), and `worker`; migration head remained
  `0006_notifications`.
- HTTP checks through `http://localhost:8000`: `/` returned the SPA with CSP and security
  headers; deep link `/monitors/example` returned the SPA fallback; `/health/ready`,
  `/health/live`, `/docs`, and `/openapi.json` succeeded through Caddy; unauthenticated
  `/api/v1/auth/me` returned the JSON 401 envelope.
- A real-browser smoke journey (Playwright Core driving installed Chrome headless against
  the Compose stack, 11 steps, 1280x900 then 390x844) passed with 0 uncaught page errors
  and 1 expected console 401 from deliberately calling the invalidated old heartbeat URL
  after rotation:
  1. Registered through the browser form; verified `cronpulse_session` is `HttpOnly` and
     `SameSite=Lax`, and `cronpulse_csrf` is JS-readable.
  2. Created a monitor, verified the dynamic-IP/shared-NAT CIDR warning, copied the
     one-time heartbeat URL to the clipboard, verified the `/success` curl hint, and
     confirmed the token was absent from `localStorage`, `sessionStorage`, cookies, and
     the detail page.
  3. Sent success, failure with an HTML-looking message (`<b>disk full</b>`), and a
     start/success pair; confirmed dashboard/detail rendered the message as literal text,
     showed open/recovered incidents and alert enqueue state, and updated health.
  4. Verified dashboard counts (total 1, healthy 1, failed 0, active incidents 0), monitor
     cards, and recent executions including the escaped failure message.
  5. Edited the monitor name, rotated the heartbeat URL: old URL returned 401, new URL
     returned 200, new URL was shown once, then dismissed and absent from the DOM.
  6. Sent 21 additional heartbeats; verified execution history initially showed 20 rows and
     "Load more" appended the next cursor page until the button disappeared.
  7. Paused the monitor, verified a paused heartbeat returned 200 without changing the
     paused status, then resumed and observed the pending status.
  8. Toggled a per-monitor alert switch off and used "Enable all alerts"; verified delivery
     information (console development warning) and update confirmation.
  9. At 390x844, verified no horizontal document overflow on dashboard, monitor detail,
     and new-monitor pages, and reviewed full-page screenshots.
  10. Refreshed a deep link `/monitors/:id` directly, deleted the monitor with confirmation,
      and verified the redirect to the empty dashboard.
  11. Signed out, signed back in, verified the account and empty notification settings,
      signed out again, and confirmed the session cookie was cleared.
- After the journey, `docker compose logs` for `api`, `web`, and `worker` contained 0
  occurrences of the heartbeat token prefix `cp_hb_`.

## Important decisions and trade-offs

1. **Same-origin SPA and API through Caddy.** Serving the SPA and proxying `/api/*` on one
   origin avoids CORS configuration and keeps existing `HttpOnly` session cookies, signed
   CSRF cookies, and `Origin`/`Referer` validation working unchanged.
2. **Dedicated summary endpoint instead of many client-side aggregate calls.** One
   tenant-scoped query set returns counts, active incidents, and the latest 20 executions,
   keeping the dashboard fast and consistent; monitor cards still use the existing
   cursor-paginated list endpoint.
3. **Polling is visibility-aware and bounded.** Summary and monitor-detail data refresh
   every 20 seconds only while the tab is visible, with immediate refresh on visibility
   return, skipped overlaps, and non-fatal polling errors. Manual Refresh reloads both
   summary and monitor cards. This avoids WebSockets while keeping the dashboard fresh.
4. **Heartbeat secrets stay ephemeral in React state.** The one-time URL is never stored in
   web storage, cookies, URLs, or list/detail API responses. It can still be copied to the
   clipboard or captured in a screenshot by design; the URL is a bearer capability and the
   UI warns users not to commit or paste it.
5. **React's default escaping is the XSS defense.** No `dangerouslySetInnerHTML` is used;
   server-rendered email templates remain separately escaped in M5. Tests include
   HTML-looking monitor names and failure messages.
6. **Caddy is a development HTTP edge in M6.** Automatic HTTPS/admin are disabled and no
   access log is configured; production TLS, HSTS, edge limits, and a production Compose
   file remain M7. This shape already verifies the same-origin proxy/SPA-fallback contract.
7. **Proxy trust is scoped to the bundled network.** Pinning the Compose subnet and
   trusting only that CIDR for `X-Forwarded-For` avoids trusting broad Docker bridge ranges.
   A host with a conflicting `172.29.0.0/24` allocation must override the Compose network
   or `TRUSTED_PROXY_CIDRS`.
8. **Mobile tables scroll instead of hiding data.** History tables keep their columns and
   scroll horizontally inside `.table-scroll`, while forms, cards, stats, and navigation
   reflow to one/two columns so the page itself never overflows.

## Known limitations and follow-ups

- No per-user monitor cap yet; the proposed default of 100 still needs confirmation.
- Production TLS/HSTS, production Compose, backup/restore, heartbeat rate limiting,
  Prometheus metrics, and execution/session/rate-limit cleanup remain M7 work.
- Full browser E2E is a manual smoke check per the plan; CI runs typecheck, Vitest,
  production build, and both Docker image builds. The Playwright smoke script is not
  committed.
- Dashboard updates are polled, not real-time; changes can take up to 20 seconds unless
  Refresh is used.
- The monitor card list updates on initial load, explicit Refresh, or Load more; only the
  summary cards and recent executions poll automatically on the overview.
- There is no notification delivery-history UI, email verification, password reset, or MFA.
- No frontend code-splitting or dedicated linter is configured; the production bundle is
  ~310 kB JS (~94 kB gzip), which is acceptable for the MVP.
