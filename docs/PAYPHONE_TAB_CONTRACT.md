# Payphone tab — contract and work orders

Date: 2026-12-03. Branch `feat/payphone-tab` (base `unified`). Sandbox only.

The x402 payments demo (`demos/x402`, merged in #187) runs as its own two
containers with its own token-protected page. The owner wants it **inside the
portal instead**: sign in to Granite CRAG as usual, open a **Payphone** tab,
and run the three pay-per-call scenarios there. No separate token, no SSH
tunnel. The demo stays test-network only and places simulated calls.

How: the platform API gets a small, allow-listed reverse proxy to the demo
service and holds the demo's admin token server-side; the portal gets a
Payphone page that talks only to that proxy with the normal session.

Two teams, ONE checkout, edit only what you own. Nobody commits, pushes, runs
docker, gcloud or ssh. If a contract point cannot be met, stop and report.

| Team | Owns |
|---|---|
| **API** | `docker/api/**`, `tests/**`, `docker-compose.yml` (the `api` service environment only), `.env.test.example`, `.github/ci.env`, `demos/x402/DEPLOY.md`, `demos/x402/README.md`, `docs/TEST_VM_DEPLOY.md` |
| **UI** | `docker/ui/**` |

Do not edit anything else under `demos/x402` (the demo's service, agent and
its own page stay as they are), and never this file.

## P1. Settings (platform API)

| Variable | Default | Meaning |
|---|---|---|
| `PAYPHONE_URL` | empty | Base URL of the x402 demo service as the API container reaches it, e.g. `http://172.28.0.1:8402`. Empty = Payphone is off |
| `PAYPHONE_ADMIN_TOKEN` | empty | The demo's `X402_ADMIN_TOKEN`. Sent only from the API to the demo. Never returned, logged or put in an error |

Both are read through the API's existing config pattern, passed in
`docker-compose.yml` like `SIPP_SERVICE_URL`, and documented in the API
CLAUDE.md files. `PAYPHONE_URL` must be `http(s)://host[:port]` with no path,
query or credentials; anything else is treated as not configured (logged once,
without the value).

## P2. Routes (platform API), all under `/payphone`, mounted like every router

Access: **platform administrators only** (`require_admin`) plus the standing
writer gate (a `readonly` admin may read, not run). Tenants get 403.

| Route | Behaviour |
|---|---|
| `GET /payphone/status` | `{"configured": bool, "reachable": bool, "detail": "<plain sentence>"}`. Never 4xx/5xx for an admin. `reachable` = the demo's `GET /health` answered 200 within 3 s |
| `GET /payphone/demo/health` | proxy of `GET /health` |
| `GET /payphone/demo/info` | proxy of `GET /v1/info` |
| `GET /payphone/demo/accounts/{address}` | proxy of `GET /v1/accounts/{address}`; `address` must match `^0x[0-9a-fA-F]{40}$` (422 otherwise) |
| `GET /payphone/demo/events?after=&limit=` | proxy of `GET /v1/admin/events` |
| `GET /payphone/demo/calls?limit=&offset=` , `GET /payphone/demo/calls/{call_id}` | proxy of `/v1/admin/calls…`; `call_id` must match `^call_[0-9a-f]{20}$` |
| `GET /payphone/demo/channels` | proxy of `GET /v1/admin/channels` |
| `GET /payphone/demo/billing-runs` , `POST /payphone/demo/billing-runs` | proxy of `/v1/admin/billing-runs` |
| `GET /payphone/demo/summary` | proxy of `GET /v1/admin/summary` |
| `GET /payphone/demo/agent/status` | proxy of `GET /v1/admin/agent/status` |
| `POST /payphone/demo/agent/run` | proxy of `POST /v1/admin/agent/run` (JSON body ≤ 16 KiB, passed through) |
| `GET /payphone/demo/agent/runs/{run_id}` | proxy of `GET /v1/admin/agent/runs/{run_id}`; `run_id` must match `^run_[0-9a-f]{16}$` |

Rules for every proxied route:
- The upstream path is built from the fixed table above; **no part of the
  caller's path is forwarded unvalidated** and nothing else under the demo is
  reachable. Only the listed query parameters are forwarded, validated as
  integers within the demo's bounds.
- The API adds `Authorization: Bearer <PAYPHONE_ADMIN_TOKEN>` and forwards no
  header of the caller. Redirects are not followed.
- The demo's status code and JSON body are returned unchanged for 2xx, 4xx
  (its body shape is `{"error", "message"}`). A demo 401 means the token is
  wrong: answer 502 `{"error": "payphone_misconfigured", "message": …}`.
- Not configured → 503 `{"error": "payphone_not_configured", "message": …}`.
  Unreachable, timeout (10 s; 30 s for the two POSTs) or 5xx upstream → 502
  `{"error": "payphone_unreachable", "message": …}`.
- One shared `httpx.AsyncClient`, closed at shutdown.
- Each `POST /payphone/demo/agent/run` and `POST …/billing-runs` is written
  to the existing admin audit log (who, what scenario; no amounts needed).

## P3. The demo's shapes

The proxied bodies are exactly the demo's. They are defined in
`demos/x402/CONTRACT.md` C3 (routes, event shape and kinds), C5 (call
record), C6 (agent status, run and scenario params), and typed in
`demos/x402/web/src/api/types.ts`. Money arrives as `<name>_atomic` and
`<name>_usd` strings; show `_usd`, never do float maths on money.

## Work order: API

Read first: `docker/api/CLAUDE.md`, `docker/api/src/CLAUDE.md`,
`docker/api/src/routers/sipp.py` (the nearest existing pattern: an optional
upstream service behind an admin router), `docker/api/src/main.py` (`_mount`),
`docs/UNIFIED_REMEDIATION_CONTRACTS.md` (auth, role and validator rules).

1. `routers/payphone.py` per P1/P2, mounted in `main.py`; config; the shared
   client's lifecycle.
2. `docker-compose.yml`: the two variables on the `api` service;
   `.env.test.example` and `.github/ci.env` entries (empty/dummy).
3. Docs: a Payphone section in the two API CLAUDE.md files. Update
   `demos/x402/DEPLOY.md` so the primary way to use the demo is the portal
   tab: set `X402_BIND=172.28.0.1` in `demos/x402/.env` (the platform bridge's
   host address, so the API container reaches the demo and nothing outside the
   VM does), set `PAYPHONE_URL=http://172.28.0.1:8402` and
   `PAYPHONE_ADMIN_TOKEN` (copied from the demo's `.env` without printing it)
   in `/opt/revup/.env`, recreate the two demo containers and the API
   container only, with single-line `sudo` commands and expected output. Keep
   the SSH-tunnel page as the fallback. Add a short pointer in
   `docs/TEST_VM_DEPLOY.md` and `demos/x402/README.md`.

Tests (required, in `tests/`, offline, following the existing API test
harness): tenant 403 and anonymous 401 on every route; readonly admin can
GET and cannot POST; not configured (503 and status `configured:false`);
unreachable and timeout (502); upstream 401 → 502 misconfigured; every route
maps to exactly the upstream method+path in P2 with the bearer token and no
caller header (assert with a fake upstream via `httpx.MockTransport`); path
parameters that fail their pattern never reach the upstream; a path-traversal
attempt (`..`, encoded slashes, extra segments) never reaches the upstream;
the token never appears in any response or log record; audit rows written.
Run: `TEDOS_HOLDER=api tedos lock run test-run --wait -- env TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rs -p no:cacheprovider`
(create a virtualenv with `tests/requirements.txt` and the API requirements
if you need one; say what you did). A skipped test did not run: report it.

## Work order: UI

Read first: `docker/ui/CLAUDE.md` (hooks order §13, the design system and
theming sections: theme tokens only, both themes, existing primitives), how
Build-a-Bot was added (`src/pages/bots/`, `src/api/bots.ts`,
`components/auth/entitlements.ts`, `App.tsx`, `Sidebar.tsx`), and the demo's
own page as the functional reference: `demos/x402/web/src/` (components,
hooks, `api/types.ts`, `lib/format.ts`). Port it; do not import from it.

1. **Navigation**: "Payphone" in the sidebar's Products group, platform
   administrators only (one predicate in `entitlements.ts`, a route guard
   using it), route `/payphone`.
2. **Page** (`src/pages/payphone/`), built from the portal's own primitives
   and theme tokens so it looks native in both themes, with the same content
   as the demo page: the always-visible "Base Sepolia test network · no real
   money moves" notice; the strip (network, call driver, seller, agent
   address and test-USDC balance, health); the three scenario cards (Top up ·
   Capped call · Open-ended call) with their inputs, defaults, "stop paying"
   option and "Close channel"; the live timeline grouped by call with wire
   detail on demand; the calls table with the rating drawer; the billing
   panel with "Run billing now" and past runs. Transaction hashes link to
   `https://sepolia.basescan.org/tx/<hash>` (new tab, `rel="noreferrer"`).
   `stop_paying_after` is a number of extra blocks (0 = only the first
   block), not seconds.
3. **API client** (`src/api/payphone.ts`, types in `src/types/`): P2 only,
   through the portal's existing HTTP client and session. No token prompt.
4. **States**: `GET /payphone/status` first. Not configured → a clear
   explanation (what it is, that an administrator sets it up, pointer to
   `demos/x402/DEPLOY.md`) instead of an error; not reachable → a quiet
   retrying notice; 409 `busy`, 502 and network errors each with a plain
   message; empty and loading states everywhere. Polling stops while the tab
   is hidden and never overlaps.
5. A short Payphone entry in the docs/guides registry if admin-only guides
   exist there; otherwise skip and say so.

Report `npm run build` (`tsc -b && vite build`, from `docker/ui/app`) and
eslint results (0 errors, no new warnings) run under
`TEDOS_HOLDER=ui tedos lock run heavy --wait -- …`, each item done / not done,
every assumption, and anything in the contract you could not meet.

## Reporting (both)

Work in the foreground and report once, when done or truly blocked: files,
the exact last lines of the test/build run, each item done / not done, every
assumption, anything you could not meet.
