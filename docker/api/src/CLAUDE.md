# Source Code Guide

This directory contains the FastAPI application source. The container copies `src/` to `/app/` and uvicorn runs `main:app`.

## Directory Structure

```
src/
  main.py                    # App factory, lifespan, middleware, router mounts
  auth/
    __init__.py
    security.py              # JWT creation/validation, bcrypt password hashing
    dependencies.py          # FastAPI Depends functions: get_current_user, require_admin
  middleware/
    __init__.py
    auth.py                  # JWTAuthMiddleware (Starlette BaseHTTPMiddleware)
  db/
    __init__.py
    database.py              # asyncpg connection pool, query helpers
    redis_client.py          # Async Redis client, caching, CPS rate limiting
  models/
    __init__.py              # Empty -- Pydantic models are defined inline in routers
  routers/
    __init__.py
    auth.py                  # Login, register, user CRUD
    health.py                # /health and /health/detailed
    customers.py             # Customer CRUD + balance/credit
    rcf.py                   # RCF number provisioning
    calls.py                 # API call origination + CPS enforcement
    trunks.py                # SIP trunk management + call path packages
    cdrs.py                  # CDR ingest (from FreeSWITCH) + query endpoints
    search.py                # Admin DID search, user search
    number_inventory.py      # DID lifecycle management (inventory, assign, sync, reconcile)
    carriers.py              # Carrier gateway CRUD + reachability test (admin)
    rates.py                 # Rate table / rate entry CRUD, margins, lookup (admin)
    tiers.py                 # CPS tier CRUD (admin)
    sipp.py                  # SIPp load-test presets + run (admin; runner not yet deployed)
    sbc.py                   # Per-SBC call distribution stats from cdrs.sbc_id (admin)
    homer.py                 # SIP trace search via qryn/ClickHouse (Homer 10) (admin)
    onboarding.py            # New-customer intake pipeline (public POST + admin review)
    bots.py                  # Build-a-Bot REST (status, FS ingest, gated product routes)
    payphone.py              # Payphone: admin-only fixed-table proxy to the x402 demo
  pv/                        # Programmable Voice: the public /v2 application (see below)
  services/
    __init__.py
    esl_client.py            # FreeSWITCH ESL TCP client
    bandwidth_client.py      # Bandwidth Numbers API (OAuth2 + XML parsing)
    bots/                    # Build-a-Bot: molds, validator, instructions, compiler, store,
                             # ingest, outbound dialler, mailer, webhooks, retention, worker
    payphone.py              # Payphone settings, upstream paths, shared client, error mapping, audit
    user_admin.py            # Portal user management: field rules, role/customer rule, guards, audit
```

## main.py -- Application Lifecycle

### Startup (lifespan context manager)
1. `init_db()` -- creates asyncpg connection pool (parses `DATABASE_URL` with regex)
2. `init_redis()` -- creates redis-py async client with retry logic (5 attempts, 2s backoff)

### Shutdown
1. `close_db()` -- closes asyncpg pool
2. `close_redis()` -- closes Redis connection

### Middleware Stack (order matters)
1. **Request timing** (`@app.middleware("http")`) -- adds `X-Response-Time-Ms` header
2. **JWTAuthMiddleware** -- validates Bearer tokens, sets `request.state.user`
3. **CORSMiddleware** -- handles preflight, sets CORS headers

Starlette middleware runs in reverse registration order: CORSMiddleware runs first (registered last), then JWTAuthMiddleware, then the timing middleware. This means CORS preflight passes before JWT validation.

### Router Mounting
Every router is mounted at two prefixes for backward compatibility:
- `/v1/<resource>` (canonical)
- `/<resource>` (legacy/testing)

Auth router is mounted at both `/auth` and `/v1/auth`.

The `ORJSONResponse` is the default response class for the entire app.

## Router Organization

### auth.py
Handles authentication and user management. Contains inline Pydantic models:
- `LoginRequest`, `RegisterRequest`, `UpdateMeRequest`, `UserUpdate`, `UserOut` (`RegisterRequest` and `UserUpdate` are untyped on purpose: `user_admin` checks the fields)
- Login queries the `users` table with a JOIN to `customers` for account_type/ucaas info
- JWT claims: `sub` (user ID as string), `email`, `role`, `customer_id`, `typ: "session"`
- Login: unknown email, wrong password and a disabled account all answer the same 401; 10 failures per client address + email per 5 minutes → 429 (Redis; fails open without Redis)
- `PUT /me` with a wrong current password → 400 (a 401 would sign the user out)
- `POST /ws-ticket` → `{ticket, expires_in: 60}` for `/ws/chat` and `/ws/presence`
- User management (`POST /register`, `GET|PUT|DELETE /users[/{id}]`) is admin-only (`require_admin`). The handlers only pass the request to `services/user_admin.py`; see "User management" below
- Roles: `admin`, `user`, `readonly`
- Statuses: `active`, `disabled`
- UCaaS access computed from `account_type` + `ucaas_enabled` flag

### health.py
Two endpoints, no auth. Both check DB (`SELECT 1`) and Redis (`ping`). Returns `healthy` or `degraded`.

### customers.py
CRUD for the `customers` table. Account types: `rcf`, `api`, `trunk`, `hybrid`, `ucaas`.
- Delete is transactional: wraps cascading deletes of `rcf_numbers`, `api_dids`, `trunk_dids`, `trunk_auth_ips`, `sip_trunks`, `api_credentials` in a single `conn.transaction()`.
- Balance operations: `GET /{id}/balance` computes `available = balance + credit_limit`, `POST /{id}/credit` adds to balance.

### rcf.py
RCF (Remote Call Forwarding) number provisioning. The core RCF product.
- E.164 validation for DIDs, flexible validation for forward destinations (E.164 or 3-6 digit local extensions for PBX/Zoiper testing)
- `ring_timeout` validated between 5-120 seconds
- Update/Delete accept both numeric ID and E.164 DID string as the `{identifier}` path param
- On update, invalidates the Redis `rcf:{did}` cache so FreeSWITCH picks up changes immediately
- PATCH is an alias for PUT (both call `update_rcf`)

### calls.py
The legacy `/v1/calls` routes, deprecated: thin wrappers over `pv.calls` (the
public API is `/v2/calls`). `POST` queues a call and answers at once; `GET`
reads `pv_calls` (older calls: `active_calls` / `cdrs`); `POST …/update` maps
hangup / redirect / dtmf to the `/v2` code and keeps `transfer`. No per-call
fee is charged here: rating happens once, at CDR ingest (`pv/rating.py`).
`GET /calls/live` is the UCaaS live-call view.

### trunks.py
SIP trunk management with call path packages.
- Trunk auth types: `ip`, `credential`, `both`
- Call path packages: predefined capacity tiers stored in `call_path_packages` table, assigned via `PUT /{trunk_id}/call-paths`
- Sub-resources: `/{trunk_id}/ips` for IP ACL management, `/{trunk_id}/dids` for DID assignment
- `GET /{trunk_id}/stats`: real-time channel count via ESL `show channels as json`, plus last-hour CDR aggregates (ASR, avg duration, cost)
- Cache invalidation on IP delete (`trunk_ip:{ip}`)

### cdrs.py
CDR ingestion and querying. The largest router file.
- **Ingest**: Parses FreeSWITCH JSON CDR format with robust field extraction:
  - Resolves fields from multiple locations: `variables` dict, `callflow[0].caller_profile`, top-level `core-uuid`
  - Cleans caller_id_number (handles SIP `"Display" <+1234>` format)
  - Computes R-factor from MOS using piecewise linear approximation
  - Extracts ~49 columns including full RTP quality metrics (jitter, packet loss, MOS, codec info)
  - Explicit `::type` casts on all INSERT parameters for asyncpg/PgBouncer compatibility (the INSERT binds 49 positional params, `$1`–`$49`)
  - Duplicate detection via `WHERE NOT EXISTS` (the cdrs table uses a composite PK for TimescaleDB)
  - Always returns 200 to prevent FreeSWITCH retry storms
- **Query**: `GET /v1/cdrs` with filters (customer, trunk, product_type, direction, destination, date range, rated_only). Defaults to last 24 hours.
- **Summary**: `GET /v1/cdrs/summary` grouped by day, hour, or destination prefix.
- **Rating**: `POST /v1/cdrs/{uuid}/rate` calls a PostgreSQL function `rate_cdr()`.

### search.py
Admin-only search tools. Uses `require_admin` dependency on all endpoints.
- **DID search**: `GET /v1/search/did?q=617` -- UNION across `rcf_numbers`, `api_dids`, `trunk_dids` with LIKE matching on normalized digits. Returns product type, customer info, and product-specific details as JSONB.
- **DID call history**: `GET /v1/search/did/{did}/calls` -- matches CDRs where the DID appears as caller or callee.
- **User search**: `GET /v1/search/user?q=john` -- ILIKE on name/email, optionally scoped to a customer_id.
- **Users by customer**: `GET /v1/search/user/by-customer/{id}` -- all users for a customer.
- All search endpoints use `COUNT(*) OVER()` window function for total count with pagination.

### number_inventory.py
Complete DID lifecycle management backed by the `did_inventory` table.
- **Admin endpoints**: `GET /inventory` (paginated, filterable), `GET /stats` (counts by status/product/state), `POST /sync` (upsert from Bandwidth API, then reconciles product tables), `POST /reconcile` (reconcile `did_inventory` against rcf/api/trunk product tables without calling Bandwidth — internal `_reconcile_product_tables()`), `POST /{did}/assign`, `POST /{did}/unassign`
- **Customer endpoints**: `GET /available` (browse available DIDs), `GET /my` (customer's assigned numbers), `POST /{did}/request` (reserve a number for admin review)
- Assign creates the product record (e.g., `rcf_numbers` row for RCF) inside a transaction
- Unassign removes the product record and resets status to 'available'
- Sync is idempotent: inserts new TNs as 'available', updates metadata on existing, flags removed TNs
- All assignment changes invalidate relevant Redis caches and are logged

### carriers.py
Admin-only CRUD for `carrier_gateways` (Bandwidth Dallas/LA). `POST /{carrier_id}/test` probes carrier reachability.

### rates.py
Admin-only management of `rate_tables` / `rates`. Plus `GET /margins` (rate vs cost analysis) and `GET /lookup` (longest-prefix rate match for a destination).

### tiers.py
Admin-only CRUD for `cps_tiers`. Convenience filters `GET /trunk` and `GET /api` return tiers of that type.

### sipp.py
Admin-only SIPp load-test control. `GET /presets` lists scenarios; `POST /run` triggers a test. The SIPp runner service is not yet deployed, so `POST /run` returns a mock result or 503.

### sbc.py
Admin-only `GET /stats`: per-SBC call distribution over the last N minutes, aggregated from `cdrs.sbc_id` (the column added in `18_sbc_id_column.sql`). Used to monitor SBC failover/load-balancing health.

### homer.py
Admin-only SIP trace search for Homer 10. Queries qryn (Loki-compatible API over ClickHouse) — there is no Homer 7 JWT flow. `GET /aliases` returns a static IP-to-name map for ladder diagrams. `POST /search` runs a phone-number search and A/B-leg correlation; correlation (Step 3) queries ClickHouse directly via `IN (...)` because qryn's RE2 engine 500s on large Call-ID regex alternations.

### onboarding.py
New-RCF-customer intake pipeline (`pending → billing_verified → approve → active`, or `rejected`). Backed by `onboarding_requests`. `POST ""` is the **public, unauthenticated** intake form (exempted in middleware). All other endpoints (`GET`, `verify-billing`, `approve`, `reject`) require admin. Approve provisions customer/user/RCF records.

## Database Module (db/)

### database.py
Module-level `pool` variable (asyncpg.Pool). Initialized lazily or via `init_db()` at startup.

The `DATABASE_URL` is parsed with a regex into user/password/host/port/database components because asyncpg does not accept URL strings directly.

**Query helper functions** -- all acquire a connection from the pool, execute, and release:
- `fetch_one(query, *args)` -- returns a single `asyncpg.Record` or None
- `fetch_all(query, *args)` -- returns list of `asyncpg.Record`
- `execute(query, *args)` -- for INSERT/UPDATE/DELETE, returns status string
- `execute_many(query, args_list)` -- batch operations
- `get_pool()` -- returns the raw pool for manual `async with pool.acquire()` patterns (used for transactions in `customers.py`)

**Query patterns used throughout**: positional parameters (`$1`, `$2`, ...), dynamic WHERE/SET clause building with an incrementing `idx` counter.

### redis_client.py
Module-level `client` variable. All convenience functions check `if not client: return None/0/False` so the app never crashes on Redis unavailability.

**Convenience functions**:
- `cache_get/set/delete` -- basic string caching with TTL
- `incr_with_ttl` -- atomic increment + expire (velocity tracking)
- `get_velocity(customer_id)` -- reads CPM and daily spend from Redis
- `invalidate_rcf_cache(did)` -- deletes `rcf:{did}`
- `invalidate_trunk_cache(ip)` -- deletes `trunk_ip:{ip}`

**CPS tier functions**:
- `sync_cps_tier_to_redis()` -- writes `account:{customer_id}:limits` hash (read by FreeSWITCH Lua scripts)
- `get_cps_tier_from_redis()` -- reads the limits hash
- `check_cps_limit()` -- **Lua-scripted sorted-set sliding window** for atomic CPS enforcement. Uses ZRANGEBYSCORE to clean old entries, ZCARD to count, ZADD to record. Returns `(allowed, current_cps)`. Fails open when Redis is down.
- `get_current_cps()` -- read-only CPS count for monitoring
- `record_cps_hit()` -- track without enforcing

## Auth Module (auth/)

### security.py
- `JWT_SECRET_KEY` is **required** (raises `RuntimeError` at import time if missing)
- `JWT_ALGORITHM = "HS256"`, `JWT_EXPIRE_MINUTES = 480` (8 hours)
- `verify_password()` / `hash_password()` -- direct bcrypt usage
- `create_access_token(data)` -- adds `exp` + `typ: "session"` and signs
- `decode_access_token(token)` -- validates and returns claims; rejects any token whose `typ` is not `"session"` (including tokens with no `typ`)
- `create_typed_token(typ, data, ttl)` / `decode_typed_token(token, typ)` -- the auxiliary families `vm_play`, `rec_play`, `cal_state`, `ws`; each is accepted only by its own endpoint

### ingest.py
- `ingest_secret_ok(request)` / `ingest_auth_error()` / `require_ingest_secret` -- FreeSWITCH → API shared secret (`X-Ingest-Secret`). **Fail closed:** `INGEST_SHARED_SECRET` unset or shorter than 32 chars ⇒ 503; wrong/missing header ⇒ 401. Never log or return the secret.

### dependencies.py
FastAPI `Depends` functions:
- `get_current_user(request)` -- reads `request.state.user` (set by middleware), raises 401 if missing
- `require_admin(request)` -- calls `get_current_user`, checks `role == "admin"`, raises 403 if not
- `customer_scope_of(user)` -- the sync core of `get_customer_filter`, for code that holds a principal and no request (the `/v2` application). An API key (`role: "machine"`) is scoped to its customer; it is never an administrator
- `get_customer_filter(request)` -- returns `customer_id` for row-level filtering (None for admins, decided by `role` only: an administrator with a home customer is still unfiltered)
- `get_comms_customer(request)` -- the customer the caller's own softphone / chat / presence / documents are in: a tenant's customer, an administrator's home customer, or None for an administrator without one. Not an authorisation filter (see `docker/api/CLAUDE.md` → Administrators with a home customer)
- `require_writer(request)` / `mutations_require_writer(request)` -- 403 for `readonly` on mutations (the second is mounted on every router in `main.py`; `READONLY_ALLOWED` lists the read-like POSTs a readonly login may call)
- `require_ucaas` / `require_api_product` / `require_trunk_product` / `require_rcf_product` / `require_voicemail` / `require_bots` -- product gates, 403 `product_not_enabled`, admins exempt. Mounted per router in `main.py`; a new router must be mounted with `_mount(router, prefix, tag, WRITER, <gate>)`
- `require_bots_switch` -- Build-a-Bot kill switch: 404 unless `BOTS_ENABLED` is exactly `true`

## Middleware Module (middleware/)

### auth.py (JWTAuthMiddleware)
Starlette `BaseHTTPMiddleware`. Exempt paths are hardcoded in `EXEMPT_PATHS` set. Also exempts:
- `OPTIONS` requests (CORS preflight)
- `/freeswitch/*` paths (FreeSWITCH internal endpoints)
- `POST /v1/onboarding` and `POST /onboarding` (public intake form; GET/approve/reject still require admin)
- Paths ending with `/cdrs/ingest` or `/cdrs/ingest/bulk`
- `/ws/*` paths (WebSocket auth handled via query params)

- `/v2` and `/v2/*` (the public API authenticates itself in `pv/gateway.py`)

Only a session token is a credential here: an API key is 401 on every path this middleware guards.

On auth failure, returns a `JSONResponse(status_code=401)` directly (never raises HTTPException from middleware).

## Services Module (services/)

### esl_client.py — Phase 5 (single persistent connection)
ONE asyncio-native, persistent inbound ESL connection (no third-party library;
switchio rejected — see api/CLAUDE.md). The `ESLClient` class multiplexes:
- **events** → an authoritative in-memory live-call registry (`uuid -> LiveCall`)
- **commands** (`api`/`bgapi`) → originate/hangup/transfer/dtmf/status

Lifecycle: `start_esl_consumer()` (from main.py lifespan) spawns a supervised
task that connects, authenticates, subscribes to events, and runs a single
reader loop. On any failure it reconnects with exponential backoff (1→2→4…30s).
**Never blocks/crashes API startup when FS is unreachable** (reports
`connected:false`). A FIFO of futures correlates command/reply + api/response;
`originate` uses `bgapi` + `BACKGROUND_JOB` so it doesn't stall the reader.

**Module-level singleton + wrappers** (every caller uses these — one pattern):
- `get_esl_client()` / `start_esl_consumer()` / `stop_esl_consumer()`
- `_send_esl_command(cmd)` -- blocking `api` over the shared connection (used by
  trunks.py `show channels`, conference.py `conference ...`)
- `originate_call(...)` -- `bgapi originate` via `sofia/external/{to}@{sbc}:5060`
  (Kamailio applies `ext-sip-ip`); `X-Carrier` hardcoded `primary`;
  `traffic_grade` is a channel var only. `TEST_MODE` → `loopback/`.
- `get_call_status(call_id)` -- registry FIRST (event-derived), `uuid_dump` fallback
- `hangup_call` / `transfer_call` / `send_dtmf` -- fire-and-forget
- `hangup_call_confirmed` / `transfer_call_confirmed` / `redirect_call_confirmed`
  / `send_dtmf_confirmed` -- event-confirmed (wait for the resulting CHANNEL
  event); back the `/v1/calls/{id}/update` actions.
- `ESLClient.health()` -- connected/last_event_ts/reconnects/live_calls (for /health)

### bandwidth_client.py
Bandwidth Numbers API client. The upstream API returns **XML**, not JSON.

**OAuth2 flow**: `client_credentials` grant to `https://api.bandwidth.com/api/v1/oauth2/token`. Token cached in module-level `_token` / `_token_expires_at` with 30s pre-expiry refresh. Automatic retry on 401.

**XML parsing**: Uses `xml.etree.ElementTree` to parse `<TelephoneNumbersResponse>`. Each `<TelephoneNumber>` is converted to a dict with `fullNumber` normalized to E.164 (+1NPANXXXXXX).

**Pagination**: follows `<Links><next>` URLs. Page size 500, safety limit 200 pages.

**Caching**: Results stored in Redis (`bandwidth:tns`, 5 min TTL) via orjson serialization. On upstream failure, serves stale cached data if available.

**Public functions**:
- `list_tns(page, size)` -- single page fetch
- `get_all_tns()` -- full paginated fetch with caching
- `invalidate_cache()` -- force-expire Redis cache
- `_credentials_configured()` -- checks if env vars are set (used by router to return 503)

## Softphone: add a person (`routers/softphone_calls.py`, `services/softphone_conference.py`)

Rules: `docker/api/CLAUDE.md` -> "Softphone: add a person to a call". The
router does identity (`_own_leg`), target lookup, the rate limit and the
response shape; the service holds the pure rules (`build_originate`,
`party_of`, `movable`, `failure_from_job`, `parse_members`) and the flow
(`add_person` -> `_ring` -> `_move_into_room`, `cancel_invite`,
`member_control`). Test seam: `services.esl_client.get_esl_client` (the
service calls it on every use).

## Build-a-Bot (`services/bots/`)

Contract: `docs/BUILD_A_BOT_CONTRACT.md`. Pure modules first, DB modules on top:

| Module | Role |
|---|---|
| `settings.py` | env (`BOTS_*`, `SMTP_*`); empty = unset; read on every use |
| `voices.py`, `molds.py` | registries (B2, B4). `molds.py` is the only place a mold's fields exist |
| `speech.py` | spoken forms (times, hours, phone numbers digit by digit) |
| `validation.py` | pure `validate_bot(draft, ctx) -> [Issue]`; `SAVE_BLOCKING_CODES` decide what a `PUT` refuses |
| `instructions.py` | the system text: fixed ground rules, how to speak, tools generated from the plan, the mold's flow, fenced customer facts, reminder. `TEMPLATE_VERSION` |
| `compiler.py` | pure `compile_plan(draft, ctx, bot_id=, version=) -> plan` (B5) — the only plan writer; `content_hash` decides "unpublished changes" |
| `store.py` | bots, versions, numbers; `Caller` scoping (tenant = own customer, 404 otherwise; admin = any, names `customer_id`) |
| `conversations.py` | B6 ingest (idempotent, one transaction, Redis spill) and the conversation / collection / usage / do-not-call reads |
| `outbound.py` | B7 jobs; the dialler (`claim_calls` under a per-customer advisory lock + `SKIP LOCKED`; `send_originate` = `bgapi luarun bab_originate.lua <id>`) |
| `outbox.py`, `mailer.py`, `webhooks.py` | delivery queue; SMTP in a thread; signed completion webhook |
| `retention.py`, `engine.py`, `worker.py` | transcript purge; `engine_ready` (`global_getvar bab_enabled`); the 5 s background loop |

Test seams (replace in tests, never in code): `mailer.transport`,
`webhooks.post`, `outbound.send_originate`, `engine.read_global`.
Tests: `tests/test_bots_unit.py` (pure + gates + golden plans in
`tests/fixtures/bab_golden/`), `tests/test_bots_db.py` (real database).

## Programmable Voice (`pv/`)

Contract: `docs/PV_FOUNDATION_CONTRACT.md`. Rules: `docker/api/CLAUDE.md` →
"Programmable Voice: the public API".

| Module | Role |
|---|---|
| `app.py` | the `/v2` FastAPI application (mounted in `main.py`); the curated OpenAPI document |
| `gateway.py` | the one ASGI middleware: request id, authentication, request rate limit, body cap, `Idempotency-Key` |
| `errors.py` | `PVError`, the code `CATALOGUE`, `declare()`, the envelope handlers |
| `auth.py` | `authenticate()`, `Caller`, `caller()` / `require_scope()` / `any_caller` / `session_caller`, `gate` |
| `ids.py` | account SID, call SID ↔ channel UUID, API key format and hash, derived event ids |
| `keys.py` | create / list / revoke / authenticate API keys |
| `limits.py`, `idempotency.py`, `pagination.py` | the conventions' stores |
| `policy.py` | destination policy (twin of `lib/outbound_policy.lua`; change both) |
| `urls.py` | customer URL checks at write time |
| `calls.py` | `apply_event` (the one writer of `pv_calls.status`), `get_call`, `create_call`, lists, `hangup` / `redirect` / `send_digits` |
| `events.py` | ESL listener → queue → `apply_event` (engine events and derived channel events) |
| `dispatcher.py` | `run_once`, `recover`, `reconcile`, `kick` |
| `worker.py` | `start()` / `stop()` from the lifespan: the event consumer and the dispatcher loop |
| `numbers.py`, `schemas.py`, `routes_a.py`, `hello.py` | numbers store, response models, API-A routes, the hello document |
| `delivery/`, `signing.py`, `rating.py`, `usage.py`, `recordings.py`, `routes_b.py` | callbacks, signing, rating, usage, recordings and their routes |

- A new `/v2` route: add it to a router included by `pv/app.py`, take the
  caller from `require_scope(...)`, raise `PVError(code)` with a code in the
  catalogue, return a `response_model`. Authentication, the request id, the
  rate limit, idempotency and the product / read-only gate are already applied.
- A new fact about a call is an event through `calls.apply_event` (or
  `calls.emit`); never `UPDATE pv_calls SET status`.
- Test seams (replace in tests, never in code): `services.esl_client`
  `get_esl_client` / `submit_originate` / `channel_exists` / `kill_channel` /
  `reenter_call` / `send_digits`; `db.redis_client.client`;
  `pv.delivery.enqueue_status_callback`.

## Programmable Voice flows (`pv/flows/`)

Contract: `docs/PV_FLOWS_CONTRACT.md`. Rules: `docker/api/CLAUDE.md` →
"Programmable Voice flows". Pure modules first, the database on top:

| Module | Role |
|---|---|
| `graph.py` | the graph's shape and `validate(graph, Context) -> Result` (issues + cleaned blocks + wiring); `SAVE_BLOCKING_CODES`; `HANDLES` (block type → handles); `public_https_url`; `check_name` |
| `templates.py` | `blank`, `greeting_menu`, `forward`, `take_message` (real graphs) |
| `compiler.py` | pure `compile_plan(Result) -> plan` (the only plan writer), `content_hash`, `COMPILER_VERSION` |
| `render.py` | pure `document(plan, block, Report, action_url) -> XML`; `RenderError`; `SAFE_FAILURE` |
| `urls.py` | flow id, `signature`, `number_url` / `call_url` / `action_url`, `is_flow_document_url` |
| `store.py` | flows and versions (`create` / `save` / `publish` / `duplicate` / `restore` / `delete`), `FlowInvalid`, `for_number` / `for_call` / `plan_for_document`, `rebuild_voice_urls`, the audit rows |
| `routes.py` | the `/v2/flows` routes (session-only) and the 422 `flow_invalid` handler |
| `documents.py` | the `/v2/flow-doc/…` route the engine fetches |

- A new block type: `HANDLES` and a `_clean_*` in `graph.py`, its plan form in
  `compiler.py`, its instructions in `render.py` (only what the engine
  honours, `docs/PV_ENGINE.md`), bump `COMPILER_VERSION`, regenerate the
  golden files, and tell the UI and engine owners (the contract's F2 / F4).
- A plan is never edited by hand and never accepted from a request. A change
  to what an existing graph compiles to is a new `COMPILER_VERSION`; published
  versions keep the plan they were published with.
- Anything that shows a stored voice URL to a customer goes through
  `schemas.customer_url` (or shows the flow).
- Raise `store.FlowInvalid(issues)` for a 422 with `issues`; `PVError` for
  everything else.

## User management (`services/user_admin.py`)

Contract: `docs/PORTAL_USERS_CONTRACT.md`. Rules and error codes:
`docker/api/CLAUDE.md` → User management.

- Pure field rules: `clean_email`, `clean_name`, `check_password`,
  `check_role`, `check_status`. They raise `problem(status, code, message,
  field)`, an `HTTPException` with the contract's detail.
- `create_user` / `update_user` / `delete_user` each run one transaction:
  `_lock` (advisory, transaction-scoped) → read the row `FOR UPDATE` → guards
  (own account, last active administrator) → `_check_role_and_customer` on the
  resulting record → `_check_email_free` → the write → `_audit` (same
  transaction). The `ADMIN_AUDIT` log line follows the commit. A unique or
  foreign-key violation from a writer outside this module (onboarding, a
  customer delete) is mapped to `email_taken` / `customer_not_found`.
- The password is checked and hashed before the transaction, so bcrypt never
  runs while the lock is held. Only the hash is bound, only to
  `password_hash`; `_USER_SELECT` (the one read shape) does not select it.
- `update_user` receives only the fields the request carried
  (`UserUpdate.sent()`); a request whose values equal the stored ones writes
  nothing and no audit row.
- A new field on a user: add it to `UPDATE_FIELDS`, `_USER_SELECT` /
  `_user_out`, the rule, and `tests/test_portal_users.py`.
- `_check_role_and_customer`: an `admin` may have an existing customer as
  their home customer (`docs/ADMIN_HOME_CUSTOMER_CONTRACT.md`).
  `_unlink_foreign_extensions` runs in the update transaction when the
  customer changes to another customer.

## Payphone (`routers/payphone.py` + `services/payphone.py`)

Contract: `docs/PAYPHONE_TAB_CONTRACT.md`. An admin-only reverse proxy to the
x402 demo service (`PAYPHONE_URL`), which holds the demo's admin token
(`PAYPHONE_ADMIN_TOKEN`) so the portal needs none.

- `routers/payphone.py` is the fixed table: one small handler per P2 route.
  `require_admin` is a router-level dependency, so a route added later is
  covered. Handlers read only their declared path / query parameters and never
  touch the caller's headers. `POST /demo/agent/run` reads its body from the
  stream with a 16 KiB cap; `POST /demo/billing-runs` reads no body.
- `services/payphone.py` is everything else:
  - `read_settings()` (read on every use; empty = off; a URL that is not
    `http(s)://host[:port]` or a token that is not a plain header value = not
    configured, warned once without the value);
  - the upstream paths (`PATH_*`, `account_path()` / `call_path()` /
    `agent_run_path()`, which refuse a segment that does not `fullmatch` its
    pattern) — **the only place an upstream path is written**;
  - `send()`: adds the bearer token, bounds the whole exchange
    (`asyncio.timeout`), maps the outcome (see `docker/api/CLAUDE.md` →
    Payphone) and returns the demo's status + raw JSON body;
  - `status()` for `GET /payphone/status` (never raises);
  - `record_audit()` for the two POSTs;
  - the shared client and `close_client()` (called in the lifespan shutdown).
- To expose another demo route: add its `PATH_*` (or builder) to the service,
  a handler to the router, a row to `ROUTES` in `tests/test_payphone.py`, and
  the row to the contract's P2 table. Never add a catch-all path parameter.
- Never log or return the token: log `type(exc).__name__`, not the exception.
- Test seam: `services.payphone.transport` (an `httpx.MockTransport`); tests
  call `close_client()` around each use.

## Key Patterns

### Adding a New Endpoint

1. Create or edit a router file in `routers/`
2. Define Pydantic request/response models inline (this codebase does not use a separate models package)
3. Use `@field_validator` (Pydantic V2) for validation
4. Import `db` module: `from db import database as db`
5. Use `db.fetch_one()`, `db.fetch_all()`, `db.execute()` for queries
6. Use positional params (`$1`, `$2`) and dynamic `idx` counter for building queries
7. Mount the router in `main.py` at both `/v1/<prefix>` and `/<prefix>`
8. If the endpoint should be admin-only, add `admin: dict = Depends(require_admin)` as a parameter
9. If the endpoint should be auth-exempt, add the path to `EXEMPT_PATHS` in `middleware/auth.py`

### Database Query Pattern

All queries use asyncpg positional parameters. Dynamic filters are built with an incrementing index:

```python
query = "SELECT * FROM table WHERE 1=1"
values = []
idx = 1

if some_filter is not None:
    query += f" AND column = ${idx}"
    values.append(some_filter)
    idx += 1

query += f" ORDER BY id LIMIT ${idx} OFFSET ${idx + 1}"
values.extend([limit, offset])

results = await db.fetch_all(query, *values)
```

For transactions, acquire a connection directly from the pool:

```python
pool = await db.get_pool()
async with pool.acquire() as conn:
    async with conn.transaction():
        await conn.execute(...)
        await conn.execute(...)
```

### Sending ESL Commands to FreeSWITCH

```python
from services.esl_client import originate_call, hangup_call, _send_esl_command

# High-level: originate a call
success = await originate_call(
    uuid=call_uuid,
    from_did="+15087282017",
    to="+15551234567",
    customer_id=1,
    traffic_grade="standard"
)

# Low-level: any FreeSWITCH API command
response = await _send_esl_command("show channels as json")
```

### Cache Invalidation Pattern

When a provisioning change is made (RCF forward_to update, trunk IP removal), the corresponding Redis cache key is invalidated so FreeSWITCH reads the new value on the next call:

```python
from db import redis_client as cache

# After updating RCF config
await cache.invalidate_rcf_cache(did)

# After removing a trunk IP
await cache.invalidate_trunk_cache(ip_address)
```

### Authorization Pattern

"Is an administrator" is `role == "admin"` and nothing else: an administrator
may have a home customer on the token. Take the scope from the dependencies
below instead of reading `user["customer_id"]` in a handler
(`tests/test_admin_home_customer.py` lists the files allowed to).

Three levels of access enforced by FastAPI dependencies:

```python
# Any authenticated user
async def some_endpoint(user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])

# Admin only
async def admin_endpoint(admin: dict = Depends(require_admin)):
    pass

# Row-level filtering (admin sees all, user sees own customer)
async def filtered_endpoint(customer_filter: int | None = Depends(get_customer_filter)):
    if customer_filter is not None:
        query += " AND customer_id = $1"

# The caller's own per-customer feature (my chat, my softphone): a tenant's
# customer, an administrator's home customer, None for an administrator
# without one
async def personal_endpoint(customer_id: int | None = Depends(get_comms_customer)):
    ...
```

### Pydantic V2 Conventions

All models use Pydantic V2 syntax:
- `@field_validator("field_name")` instead of `@validator`
- `@classmethod` decorator required on validators
- `model_dump(exclude_none=True)` for building dynamic UPDATE queries
- `BaseModel` with `Optional[type] = None` for partial update models
