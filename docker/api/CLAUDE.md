# RCF Platform API

FastAPI backend for the RCF-V1 (Remote Call Forwarding) voice platform. Provides provisioning, CDR ingestion, call control, number inventory, and admin search for a multi-tenant VoIP system built on FreeSWITCH + Kamailio.

## Architecture Overview

- **Framework**: FastAPI 0.109+ with ORJSONResponse (10x faster JSON serialization)
- **Runtime**: Python 3.12, uvicorn with 4 workers, uvloop + httptools for performance
- **Database**: PostgreSQL via asyncpg, accessed through PgBouncer (port 6432)
- **Cache**: Redis 5+ (async, via redis-py)
- **Auth**: JWT (HS256) via python-jose, bcrypt password hashing
- **HTTP Client**: httpx (async, for Bandwidth API calls)
- **Container**: Multi-stage Docker build, runs as non-root user `api` (UID 1000)

## Deployment

Runs on VM3 (application services) in the RCF-V1 GCP architecture. Deployed via `docker-compose.services.yml` as the `voip-api` container.

```
Host port 8088 -> Container port 8000
```

The API container uses `host.docker.internal:host-gateway` to reach bare-metal PostgreSQL/PgBouncer on the same VM. Redis runs on VM2 and is reached via `REDIS_URL`.

Resource limits: 2 CPU / 1G RAM (reservation: 0.5 CPU / 256M).

## Dockerfile

Two-stage build:
1. **Builder** (`python:3.12-slim-bookworm`): installs build-essential + libffi-dev, creates a venv at `/opt/venv`, pip-installs requirements.txt
2. **Runtime** (`python:3.12-slim-bookworm`): copies `/opt/venv` from builder, copies `src/` to `/app/`, creates non-root `api` user

CMD: `uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4 --loop uvloop --http httptools`

## Dependencies (requirements.txt)

| Package | Purpose |
|---|---|
| `fastapi>=0.109.0` | Web framework |
| `uvicorn[standard]>=0.27.0` | ASGI server |
| `uvloop>=0.19.0` | Fast event loop |
| `httptools>=0.6.0` | Fast HTTP parsing |
| `asyncpg>=0.29.0` | Async PostgreSQL driver |
| `redis>=5.0.0` | Async Redis client |
| `pydantic>=2.5.0` | Request/response validation (V2 syntax) |
| `orjson>=3.9.0` | Fast JSON serialization |
| `httpx>=0.26.0` | Async HTTP client (Bandwidth API) |
| `python-jose[cryptography]>=3.3.0` | JWT encode/decode |
| `passlib[bcrypt]>=1.7.4` | Password hashing utilities |
| `bcrypt>=4.0.0` | bcrypt implementation |
| `python-multipart>=0.0.6` | Form data parsing (CDR ingest) |

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | _(required — no default)_ | PgBouncer connection string, `postgresql://api:<DB_API_PASSWORD>@host:6432/voip`. User/password may be percent-encoded. |
| `INGEST_SHARED_SECRET` | _(required, ≥ 32 chars)_ | Shared secret FreeSWITCH presents (`X-Ingest-Secret`; HTTP Basic password of user `freeswitch` on `/freeswitch/directory`). Unset/short ⇒ every FS-facing route answers 503 (the directory answers 200 "not found"). Never returned in a REST body. |
| `FS_API_BASE_URL` | `http://127.0.0.1:8088` | Base FreeSWITCH uses to reach this API; written into `api_dids.voice_url` for hosted flows (`<base>/ivr/webhook/<id>`). |
| `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` | _(unset)_ | First admin, created at startup only when no admin exists (password ≥ 12 chars). |
| `BOTS_ENABLED` | `false` | Build-a-Bot. Only exactly `true` enables it; off ⇒ every `/bots` route except `GET /bots/status` (and the FreeSWITCH result ingest) answers 404. |
| `BOTS_TRANSCRIPT_RETENTION_DAYS` | `90` | Build-a-Bot transcripts older than this are deleted (hourly check). |
| `BOTS_OUTBOUND_CONCURRENCY` | `2` | Operations Worker calls at once per customer. |
| `BOTS_COLLECTIONS_EMAIL_TO` | _(empty)_ | Comma list for collection emails; empty = every active platform admin (`role='admin'`, with or without a home customer). |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_FROM` / `SMTP_STARTTLS` | _(empty)_ / `587` / … / `true` | Email transport for Build-a-Bot collections. `SMTP_HOST` unset ⇒ nothing is sent and collections show `not_configured`. Port 465 = implicit TLS. `SMTP_FROM` falls back to `SMTP_USERNAME`. |
| `PAYMENTS_DEMO_MODE` | `false` | Simulated payment rails; mutations are admin / `customers.is_demo` only. |
| `SIPP_SERVICE_URL` | _(empty)_ | SIPp runner base URL; empty ⇒ `GET /sipp/status` → `{configured:false}`, `POST /sipp/run` → 501. |
| `PAYPHONE_URL` | _(empty)_ | Base URL of the x402 demo service as this container reaches it (`http://172.28.0.1:8402`). `http(s)://host[:port]` only: a path, query, fragment or credentials makes it "not configured" (logged once, without the value). Empty ⇒ Payphone is off. |
| `PAYPHONE_ADMIN_TOKEN` | _(empty)_ | The demo's `X402_ADMIN_TOKEN`. Sent only from the API to the demo; never returned, logged or put in an error. Empty or not a plain header value ⇒ "not configured". |
| `PLATFORM_IP_RANGES` | _(empty)_ | Comma list of the platform's own addresses/CIDRs; refused as trunk auth IPs (in addition to the SBC/media/TURN addresses already in the environment). |
| `VOICEMAIL_GREETING_MAX_BYTES` / `FS_UPLOAD_MAX_BYTES` | 10 MB / 50 MB | Upload caps enforced before the body is read. |
| `REDIS_URL` | `redis://redis:6379` | Redis connection |
| `FREESWITCH_ESL_HOST` | _(empty, required)_ | FreeSWITCH ESL IP (VPC IP of FS VM) |
| `FREESWITCH_ESL_PORT` | `8021` | FreeSWITCH ESL port |
| `FREESWITCH_ESL_PASSWORD` | `ClueCon` | FreeSWITCH ESL password |
| `JWT_SECRET_KEY` | _(required, crashes on missing)_ | HMAC secret for JWT signing |
| `JWT_EXPIRE_MINUTES` | `480` (8 hours) | JWT token lifetime |
| `CORS_ORIGINS` | `http://localhost:8080` | Comma-separated allowed origins |
| `SBC_PROXY_IP` | `127.0.0.1` | Kamailio SBC IP for outbound SIP |
| `BANDWIDTH_API_CLIENT_ID` | _(empty)_ | Bandwidth OAuth2 client ID |
| `BANDWIDTH_API_CLIENT_SECRET` | _(empty)_ | Bandwidth OAuth2 client secret |
| `BANDWIDTH_ACCOUNT_ID` | `9900717` | Bandwidth main account ID |
| `BANDWIDTH_SIP_PEER_ID` | `1162116` | Bandwidth SIP Peer (location) ID |
| `TEST_MODE` | `false` | When `true`, ESL uses loopback instead of SBC proxy |
| `ENABLE_DOCS` | `true` | Set `false` to disable Swagger UI / ReDoc |

## PostgreSQL Connection

Uses asyncpg with connection pooling. Critical setting: **`statement_cache_size=0`** is required because PgBouncer runs in transaction-mode pooling. Without this, asyncpg's prepared statement cache causes errors when connections are reassigned between requests.

Pool configuration:
- `min_size=3`, `max_size=25` (with 4 workers = up to 100 total connections for PgBouncer)
- `max_inactive_connection_lifetime=300` (5 min)
- `command_timeout=30`

## Redis Connection

Async redis-py client with retry logic (5 attempts, 2s backoff) at startup. All convenience functions (`cache_get`, `cache_set`, etc.) gracefully return None/no-op when Redis is unavailable, so the API degrades without crashing.

Redis is used for:
- RCF config caching (`rcf:{did}` keys)
- Trunk IP caching (`trunk_ip:{ip}` keys)
- CPS (Calls Per Second) rate limiting via Lua-scripted sorted-set sliding windows (`cps:{type}:{customer_id}`)
- CPS tier limits synced for FreeSWITCH (`account:{customer_id}:limits` hashes)
- Velocity tracking (`vel:{customer_id}:cpm` counters)
- Daily spend tracking (`spend:{customer_id}:{date}` counters)
- Bandwidth TN inventory cache (`bandwidth:tns`, 5 min TTL)

## JWT Authentication

- Middleware (`JWTAuthMiddleware`) runs on every request after CORS
- Extracts `Bearer` token from `Authorization` header
- Decodes JWT claims and stores them on `request.state.user`
- Only a token with `typ: "session"` is a session. Tokens without `typ` and the auxiliary families (`vm_play`, `rec_play`, `cal_state`, `ws`) are rejected as Bearer tokens; each auxiliary family is accepted only by its own endpoint (`auth/security.py`)
- Exempt paths: `/auth/login`, `/v1/auth/login`, `/health`, `/health/detailed`, `/docs`, `/redoc`, `/openapi.json`, `/`
- `GET /recordings/{id}/stream` passes without a Bearer header only when `?t=` (a `rec_play` token) is present
- FreeSWITCH paths exempt: anything starting with `/freeswitch/`, or ending with `/cdrs/ingest` or `/cdrs/ingest/bulk`
- Public onboarding exempt: `POST /v1/onboarding` and `POST /onboarding` (unauthenticated intake form submission). Only the POST method is exempt — GET/approve/reject still require admin.
- WebSocket paths exempt: anything starting with `/ws/`. `/ws/chat` and `/ws/presence` take `?ticket=` from `POST /auth/ws-ticket` (60 s); they accept the socket, then close 4001 (bad ticket) or 4003 (not entitled)
- CORS preflight (`OPTIONS`) always passes through

JWT claims contain: `sub` (user ID), `email`, `role`, `customer_id`, `typ` (`session`).

### Roles and gates (`auth/dependencies.py`, wired in `main.py`)

- Roles: `admin`, `user`, `readonly`. Every router is mounted behind `mutations_require_writer`: a `readonly` login gets 403 on any POST/PUT/PATCH/DELETE except the short read-like allowlist (`READONLY_ALLOWED`). `tests/test_remediation_unit.py` sweeps every mutating route.
- Product gates (403 `{"detail":"product_not_enabled"}`, admins exempt): `require_ucaas` (extensions, webrtc, conferences, chat, presence, documents, calendar, recordings, queues, media, `/calls/live`), `require_api_product` (api-dids, calls, ivr), `require_trunk_product`, `require_rcf_product`, `require_voicemail` (voicemail_enabled or UCaaS), `require_bots` (`customers.bots_enabled`; Build-a-Bot, behind `require_bots_switch` = `BOTS_ENABLED`).
- Tenant responses never carry `carrier_cost`, `margin`, `rate_per_min`, `total_cost`, `carrier_used`, `network_addr`, `freeswitch_node`, `fraud_score` (`services/tenant_redaction.py`).
- A number may be used by a product only when `did_inventory.status = 'assigned'` for that customer (`services/number_ownership.py`); a customer's own request makes it `reserved`.
- Customer URLs and anything interpolated into an ESL command are validated at write time and again at use (`services/validators.py`, `services/hosted_flows.py`).

## User management (`routers/auth.py`, `services/user_admin.py`)

Contract: `docs/PORTAL_USERS_CONTRACT.md` (U1, U2). A platform administrator
creates, lists, changes and deletes logins with `POST /auth/register` and
`/auth/users[/{id}]`. Every route is `require_admin`: a tenant or `readonly`
login gets 403, no session 401.

- **Fields:** email = the existing pattern, trimmed and lower-cased, at most
  254 characters, unique whatever the letter case. Name = 1–100 characters
  after trimming, no control characters. Password = 6–72 characters and
  nothing else (sandbox decision), but at most 72 bytes, because bcrypt
  (`auth.security.hash_password`) refuses more. Status = `active` | `disabled`.
- **Role and customer:** `admin` has no customer (`customer_id` null) or an
  existing one, their **home customer** (see "Administrators with a home
  customer" below); `user` / `readonly` need an existing customer. On an
  update the rule is checked on the record as it will be stored: changing a
  user to `admin` keeps their customer as the home customer unless the
  request sends `customer_id: null`, and a stored record that already breaks
  the rule must be put right in the request that changes it. In `PUT`, `null`
  means "not sent" for every field except `customer_id`. For an administrator
  anything but `null` or an existing customer id is 404 `customer_not_found`.
- **A customer change unlinks extensions:** when a user's `customer_id`
  changes to another customer, `extensions.user_id` is cleared on every
  extension of any other customer, in the same transaction (the audit row
  gets `extensions_unlinked: n`). Removing an administrator's home customer
  (`customer_id: null`) keeps their extension.
- **Guards:** an administrator cannot delete their own account or change its
  role or status (409 `cannot_change_self`); the last active administrator
  (`role = 'admin'`, `status = 'active'`) cannot be deleted, disabled or
  demoted (409 `last_admin`).
- **One transaction, one lock:** every write takes
  `pg_advisory_xact_lock` (one key for all user-management writes) before it
  reads anything it decides on, then checks, writes and audits in that
  transaction. Do not move a check outside it: two administrators removing
  each other at the same time must leave one.
- **Errors:** `{"detail": {"code", "message"}}`, plus `"field"` when one field
  is at fault. 422 `invalid_email` / `invalid_name` / `weak_password` /
  `invalid_role` / `invalid_status` / `customer_required` /
  `nothing_to_change`; 404 `user_not_found` /
  `customer_not_found`; 409 `email_taken` / `cannot_change_self` /
  `last_admin` / `user_in_use` (other records name the user as their author,
  so the row cannot be deleted: disable it instead). The request models take
  any JSON type so that these, not FastAPI's type errors, are what a caller
  gets.
- **User shape:** `{id, email, name, role, customer_id, customer_name,
  account_type, status, created_at, last_login}`; the list adds
  `ucaas_enabled` and `has_ucaas`.
- **Audit:** `user_create` / `user_update` / `user_delete` rows in
  `admin_audit_log` (`target_type='user'`, `target_id` = the user id), written
  in the SAME transaction as the change (unlike the best-effort writers: a
  user change is never committed without its row), then an `ADMIN_AUDIT` log
  line. An update records the changed field names and, for everything but the
  password, the old and new value.
- **Passwords:** the plain password and its hash never reach a response, a log
  line or an audit row; a password change is recorded as the field name
  `password` only. Never select `password_hash` in this module.
- **Not covered here:** a session token stays valid until it expires (8 h), so
  a disabled or demoted user keeps the access in their token until then.
  `PUT /auth/me` (own password) has its own, older rule.
- **Tests:** `tests/test_portal_users.py` (real database).

## Administrators with a home customer

Contract: `docs/ADMIN_HOME_CUSTOMER_CONTRACT.md`. A platform administrator MAY
have a home customer: `role = 'admin'` with `users.customer_id` set. The
session token and the WebSocket ticket carry it like any user's customer.

- **Power comes from the role, never from the customer.** `require_admin`,
  `get_customer_filter` (None = every customer), the writer gate and every
  product gate read `role` only. An administrator with a home customer is
  unfiltered and gate-exempt even when the home customer has no product.
  Never write `customer_id is None` (or `customer_id IS NULL` in SQL) to mean
  "is an administrator", and never treat a customer on the token as "is a
  tenant".
- **The home customer is where their own unified-comms life is.** Use
  `get_comms_customer` (a tenant's customer; an administrator's home customer;
  None for an administrator without one) for personal, per-customer features:
  - softphone: `GET /webrtc/credentials` returns the extension linked to them
    **in the home customer** only;
  - chat: they are a member of the home customer (conversations, unread
    count, files and the `/ws/chat` fan-out are scoped to it; nobody outside
    it can be a participant with them);
  - presence: their updates are published to the home customer and
    `/ws/presence` is the home customer's feed;
  - meetings: `POST /conferences` defaults to the home customer, and
    `customer_id` in the body still names any other;
  - documents: the home customer's library;
  - voicemail: a mailbox of the home customer may name them as its user;
  - calendar: per user, no customer involved.
  Lists and detail routes that use `get_customer_filter` (extensions,
  conferences, presence, voicemail, recordings, …) stay "all customers" for
  every administrator.
- **An administrator without a home customer behaves as before:** no presence
  feed (4003), no document library (400), chat by participant membership in
  the first participant's customer, a softphone only through
  `POST /extensions/staff-extension`.
- **Linking an extension to a user:** `PUT /extensions/{id}` with
  `{"user_id": n}` (`null` unlinks) and `POST /extensions` with `user_id`,
  both admin-only for that field. The user must have `users.customer_id` equal
  to the extension's customer: a user of that customer, or an administrator
  whose home customer it is (400 otherwise). `POST /extensions/auto-provision`
  therefore also gives such an administrator an extension.
  `POST /extensions/staff-extension` (the caller's own extension) is limited
  to the home customer for an administrator who has one (409 for any other).
- **Chat events** (`chat:events`, `chat:typing`) carry the CONVERSATION's
  `customer_id`, and `ChatConnectionManager` delivers an event only to a
  participant's connections whose ticket is bound to that customer (or to no
  customer: an administrator without a home). A user who was moved to another
  customer therefore receives nothing from the old one.
- **Not a customer's action:** `POST /numbers/{did}/request` is refused (400)
  to every administrator; they assign with `/assign`.
- **Tests:** `tests/test_admin_home_customer.py` (real database): the user
  rules, a sweep of every GET and every mutating route comparing the two
  kinds of administrator, each comms feature inside the home customer, the
  tenant boundaries, and a guard that lists the files allowed to read the
  caller's customer from the token (`TOKEN_CUSTOMER_READERS`: audit a new
  reader before adding it).

## Build-a-Bot (`routers/bots.py`, `services/bots/`)

Contract: `docs/BUILD_A_BOT_CONTRACT.md` (B1–B9). Replaced the retired AI Voice
Agents (the `ai_agents` / `ai_agent_sessions` tables are left in place, unused).

- **Gates:** `BOTS_ENABLED` (404 when off), the writer gate, then `require_bots`
  (403 `product_not_enabled` unless `customers.bots_enabled`; platform admins
  exempt). `GET /bots/status` is outside the switch and never 404s/500s.
  `bots_enabled` is set by an admin with `PUT /customers/{id}` and is on the
  user payload (`/auth/login`, `/auth/me`).
- **Molds** (`services/bots/molds.py`) are the only definition of the five
  guided bots; the UI renders `GET /bots/molds` generically.
- **Plans** are written ONLY by `services/bots/compiler.py` (pure). The draft is
  recompiled on every save (`bots.draft_plan` / `draft_ok`, version 0, what the
  `*268<id>` test code runs). `publish` validates, compiles and stores an
  immutable `bot_versions` row (a DB trigger refuses updates). The system text is
  `services/bots/instructions.py` (`TEMPLATE_VERSION`; change the version with
  any wording and regenerate `tests/fixtures/bab_golden/` with
  `BAB_UPDATE_GOLDEN=1`).
- **Validation** (`services/bots/validation.py`, pure): `PUT` refuses (422
  `{"detail":"validation_failed","issues":[…]}`) only wrong types, unknown keys,
  over-long text, too many items and forbidden characters; everything else is
  kept as a draft and blocks `publish` only. `$ { } \` | [ ]`, CR/LF (in
  single-line text) and control characters are refused, as in `validators.py`.
- **Numbers:** a number is bound to at most one bot (unique index) and only when
  it is `assigned` to the customer and no other product uses it (409
  `number_in_use`). Every other product's gate (`number_ownership.require_assigned`,
  voicemail's dedicated binding) refuses a bot's number. Unassigning the number
  removes the binding.
- **FreeSWITCH** reads only the views `bab_fs_number`, `bab_fs_bot`,
  `bab_fs_outbound_call` (`freeswitch` role: SELECT on the views, nothing else).
- **Ingest** `POST /bots/fs/conversations` (JWT-exempt, `X-Ingest-Secret`):
  idempotent on `call_uuid`; every side effect (transcript, collections, email
  outbox, do-not-call, outbound call + job, usage, completion webhook) in one
  transaction. A database failure parks the raw result in Redis
  (`bab:ingest:spill`, replayed by the worker); 503 only when Redis is down too.
- **Worker** (`services/bots/worker.py`, started in the lifespan, every 5 s):
  replay, email outbox (stdlib `smtplib` in a thread), completion webhooks
  (signed `X-Revup-Signature` = base64 HMAC-SHA256 of URL + raw body), the
  outbound dialler (`bgapi luarun bab_originate.lua <id>`; claims are atomic, a
  stale `calling` row is closed `failed` and never re-dialled), hourly
  transcript purge.

## Payphone (`routers/payphone.py`, `services/payphone.py`)

Contract: `docs/PAYPHONE_TAB_CONTRACT.md` (P1, P2). The x402 payments demo
(`demos/x402`, its own two containers, test network only) is used from the
portal's Payphone tab. This API is an allow-listed reverse proxy to it and
holds the demo's admin token; the browser never sees the token. Deploy steps:
`demos/x402/DEPLOY.md` section 4.

- **Access:** platform administrators only (`require_admin` on the router),
  mounted behind the writer gate. Tenants get 403. `readonly` is a role of its
  own, not a kind of administrator, so it gets 403 on every route as well.
- **Fixed table:** each route names its upstream method and path in code
  (`services/payphone.py`, `PATH_*` and the three `*_path()` builders). Nothing
  of the caller's path is forwarded; the three path parameters (`address`,
  `call_id`, `run_id`) are matched against their pattern by FastAPI (422) and
  again with `fullmatch` when the path is built. Only `after`/`limit` (events)
  and `limit`/`offset` (calls) are forwarded, as bounded integers. No header of
  the caller is forwarded; redirects are not followed; `trust_env=False`.
- **Answers:** the demo's 2xx / 4xx status and JSON body are returned
  unchanged (its headers are not). The proxy's own errors are
  `{"error", "message"}`: 503 `payphone_not_configured`; 502
  `payphone_unreachable` (connection error, timeout of 10 s / 30 s for the two
  POSTs, 5xx, a redirect, a body that is not JSON); 502
  `payphone_misconfigured` (the demo answered 401: wrong token); 413
  `body_too_large` / 422 `invalid_body` for `POST /demo/agent/run` (a JSON
  object of at most 16 KiB, re-serialised and passed through).
  `GET /payphone/status` never fails for an admin.
- **The token:** transport errors are logged by class name only (their text can
  quote request headers); an upstream body that contains the token is withheld
  (502). Never log `Upstream`, a request or an `httpx` exception here.
- **Client:** one shared `httpx.AsyncClient` per worker, created on first use,
  closed in the lifespan shutdown (`close_client()`).
- **Audit:** `POST /demo/agent/run` and `POST /demo/billing-runs` write an
  `ADMIN_AUDIT` log line and an `admin_audit_log` row (`payphone_agent_run` /
  `payphone_billing_run`, `target_type='payphone'`, `target_id` = the scenario,
  `detail` = scenario + the status answered). Best-effort, like the other audit
  writers. No amounts or call parameters are stored.
- **Tests:** `tests/test_payphone.py` (fake upstream through the
  `services.payphone.transport` seam; one test uses the real database).

## CORS Configuration

`CORS_ORIGINS` env var split by comma. Defaults to `http://localhost:8080`. Middleware added before JWT middleware so preflight requests work.

## Health Check

Docker healthcheck: `curl -sf http://127.0.0.1:8000/health` every 15s.

`GET /health` checks API + DB (via `SELECT 1`) + Redis (via `ping`). Returns `{"status": "healthy"}` or `{"status": "degraded"}` with per-component status.

`GET /health/detailed` returns the same but with error messages when components are unhealthy.

## FreeSWITCH Integration

### ESL Control Plane (`services/esl_client.py`) — Phase 5
ONE persistent, asyncio-native inbound ESL connection (port 8021) that does BOTH
event consumption AND api/bgapi commands. This replaced the old per-command
"open a new socket, auth, send, close" pattern — there is now a single ESL
client pattern across the whole API (grep: one `class ESLClient`, one
`asyncio.open_connection` in esl_client.py; calls.py/trunks.py/conference.py all
route through it via the module wrappers / `_send_esl_command`).

**switchio was rejected** (Decision Log): its only PyPI releases are ancient
alphas using `@asyncio.coroutine` (removed in Python 3.11) + an undeclared `six`
dep — it cannot import on Python 3.12. We own the client instead: zero deps.

- **Persistent consumer** (`ESLClient`): started from the FastAPI lifespan
  (`start_esl_consumer()`). Subscribes to `CHANNEL_CREATE`, `CHANNEL_ANSWER`,
  `CHANNEL_HANGUP`, `CHANNEL_EXECUTE_COMPLETE`, `DTMF`, `PLAYBACK_STOP`,
  `BACKGROUND_JOB`. Maintains an authoritative in-memory **live-call registry**
  (`uuid -> LiveCall{state, customer_id, caller, dest, direction, answered_at,
  hangup_cause, last_app, last_dtmf, ...}`). Supervised reconnect with
  exponential backoff (1→2→4…30s). **Never blocks or crashes API startup when FS
  is unreachable** (it reports `connected:false` and retries) — required for
  correctness AND because on Docker Desktop the bridge API container cannot reach
  host-net FS (EOF). `/health` exposes an informational `esl` field
  (`connected`, `last_event_ts`, `reconnects`, `live_calls`) that is **not** part
  of the health verdict.
- **Command multiplexing:** the single reader loop dispatches command/reply +
  api/response to a FIFO of futures; `originate` uses `bgapi` + `BACKGROUND_JOB`
  correlation so a slow originate never stalls event processing.
- `originate_call()` -- `bgapi originate` of `sofia/external/dest@proxy` with
  channel vars for customer_id/product_type/traffic_grade. `X-Carrier` hardcoded
  to `primary` (Dallas); `traffic_grade` is a channel var only, does NOT select
  the carrier. In `TEST_MODE=true`, uses `loopback/`.
- `get_call_status()` -- reads the **event-derived registry first** (authoritative,
  real-time), falling back to `uuid_dump` when the call is untracked.
- `hangup_call()/transfer_call()/send_dtmf()` -- fire-and-forget `uuid_kill` /
  `uuid_transfer` / `uuid_send_dtmf`.
- `hangup_call_confirmed()/transfer_call_confirmed()/redirect_call_confirmed()/
  send_dtmf_confirmed()` -- issue the command then **wait to observe the
  resulting CHANNEL event** (`wait_for_event`), returning `confirmed: bool`.
  These back the event-confirmed `/v1/calls/{id}/update` actions
  (hangup/transfer/redirect/dtmf). `redirect` sets `voice_url` then transfers the
  call back into the voice engine extension to re-fetch new TwiML.

**Multi-worker note:** uvicorn runs 4 workers → 4 independent consumers, each
with its own registry. FS broadcasts every event to every inbound ESL
connection, so each worker's registry is complete and consistent. A request
served by worker N sees the same events as any other worker.

### CDR Ingest (`routers/cdrs.py`)
FreeSWITCH `mod_json_cdr` POSTs CDRs to `/v1/cdrs/ingest` after each call. The endpoint:
- Accepts `application/json`, `x-www-form-urlencoded` (mod_json_cdr encode-values mode), or raw body
- Extracts ~49 fields from the FreeSWITCH JSON CDR structure including full RTP quality metrics (the INSERT binds 49 positional params, `$1`–`$49`)
- Handles duplicate detection via `WHERE NOT EXISTS (SELECT 1 FROM cdrs WHERE uuid = $1)`
- Always returns 200 to prevent FreeSWITCH retry storms
- No auth required (called over internal Docker network)

Bulk ingest: `/v1/cdrs/ingest/bulk` accepts a JSON array of CDR objects, max 1000 per batch.

## Bandwidth API Integration

OAuth2 client_credentials flow against `https://api.bandwidth.com/api/v1/oauth2/token`. Token cached in-memory with 30s pre-expiry refresh.

The Numbers API returns **XML** (not JSON). The client parses `TelephoneNumbersResponse` XML, extracts `<TelephoneNumber>` elements, and normalizes to E.164.

Paginated: follows `<Links><next>` URLs, page size 500, safety limit 200 pages.

Results cached in Redis (`bandwidth:tns` key, 5 min TTL). Falls back to stale cache if upstream is unreachable.

Three endpoints under `/v1/numbers`:
- `GET /inventory` -- full TN list cross-referenced with internal product tables
- `GET /available` -- only unassigned TNs
- `GET /stats` -- summary counts (total, assigned, available, by product)

## Complete Endpoint List

All endpoints are mounted at both `/v1/<path>` and `/<path>` (backward compatibility). Auth router also at `/auth` and `/v1/auth`.

### Health (no auth)
| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Root -- returns API name + version |
| `GET` | `/health` | Health check (DB + Redis) |
| `GET` | `/health/detailed` | Detailed health with error messages |

### Auth
| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/auth/login` | None | Login, returns JWT |
| `GET` | `/v1/auth/me` | User | Get current user info |
| `PUT` | `/v1/auth/me` | User | Update own name/password |
| `POST` | `/v1/auth/register` | Admin | Create a user (201) |
| `GET` | `/v1/auth/users` | Admin | List users, newest first (`?customer_id=`) |
| `GET` | `/v1/auth/users/{user_id}` | Admin | One user |
| `PUT` | `/v1/auth/users/{user_id}` | Admin | Change email, name, password, role, customer, status |
| `DELETE` | `/v1/auth/users/{user_id}` | Admin | Delete a user (`{"deleted": true, "id": n}`) |

See "User management" above for the rules and error codes.

### Customers
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/customers` | List customers (filterable by status, account_type) |
| `POST` | `/v1/customers` | Create customer |
| `GET` | `/v1/customers/{id}` | Get customer by ID |
| `PUT` | `/v1/customers/{id}` | Update customer |
| `DELETE` | `/v1/customers/{id}` | Delete customer (cascading, transactional) |
| `GET` | `/v1/customers/{id}/balance` | Get balance + credit info |
| `POST` | `/v1/customers/{id}/credit` | Add credit to balance |

### RCF (Remote Call Forwarding)
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/rcf` | List RCF numbers (filter by customer_id, enabled) |
| `POST` | `/v1/rcf` | Create RCF number |
| `GET` | `/v1/rcf/{did}` | Get RCF config by DID |
| `PUT` | `/v1/rcf/{identifier}` | Update RCF (by ID or DID) |
| `PATCH` | `/v1/rcf/{identifier}` | Partial update (alias for PUT) |
| `DELETE` | `/v1/rcf/{identifier}` | Delete RCF number (by ID or DID) |

### Calls (API Calling)
| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/calls` | Originate outbound call via ESL (CPS-limited) |
| `GET` | `/v1/calls/{call_id}` | Get call status (active or completed CDR) |
| `POST` | `/v1/calls/{call_id}/update` | Control live call (hangup, transfer) |

### SIP Trunks
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/trunks` | List trunks (filter by customer_id, enabled) |
| `POST` | `/v1/trunks` | Create trunk |
| `GET` | `/v1/trunks/call-paths` | List call path packages |
| `GET` | `/v1/trunks/{id}` | Get trunk detail |
| `PUT` | `/v1/trunks/{id}` | Update trunk |
| `PUT` | `/v1/trunks/{id}/call-paths` | Assign call path package |
| `POST` | `/v1/trunks/{id}/ips` | Add auth IP |
| `GET` | `/v1/trunks/{id}/ips` | List auth IPs |
| `DELETE` | `/v1/trunks/{id}/ips/{ip_id}` | Remove auth IP |
| `POST` | `/v1/trunks/{id}/dids` | Assign DID to trunk |
| `GET` | `/v1/trunks/{id}/dids` | List trunk DIDs |
| `GET` | `/v1/trunks/{id}/stats` | Real-time trunk stats (ESL + DB) |

### CDRs
| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/cdrs/ingest` | None | FreeSWITCH CDR webhook |
| `POST` | `/v1/cdrs/ingest/bulk` | None | Bulk CDR re-ingest |
| `GET` | `/v1/cdrs` | User | Query CDRs with filters |
| `GET` | `/v1/cdrs/summary` | User | CDR summary stats (by day/hour/destination) |
| `GET` | `/v1/cdrs/{uuid}` | User | Get single CDR with full RTP metrics |
| `POST` | `/v1/cdrs/{uuid}/rate` | User | Manually trigger CDR rating |

### Search (Admin only)
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/search/did` | Search DIDs across RCF, API, Trunk products |
| `GET` | `/v1/search/did/{did}/calls` | Call history for a specific DID |
| `GET` | `/v1/search/user` | Search users by name/email |
| `GET` | `/v1/search/user/by-customer/{id}` | List users for a customer |

### Number Inventory (DID Lifecycle Management)
| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/numbers/inventory` | Admin | Full DID inventory with filters and pagination |
| `GET` | `/v1/numbers/stats` | Admin | Inventory summary stats (by status/product/state) |
| `POST` | `/v1/numbers/sync` | Admin | Sync Bandwidth TN inventory into did_inventory table (also reconciles product tables) |
| `POST` | `/v1/numbers/reconcile` | Admin | Reconcile did_inventory against product tables (rcf/api/trunk) without hitting Bandwidth |
| `POST` | `/v1/numbers/{did}/assign` | Admin | Assign DID to customer (creates product record) |
| `POST` | `/v1/numbers/{did}/unassign` | Admin | Unassign DID (removes product record) |
| `GET` | `/v1/numbers/available` | User | Browse available DIDs with filters |
| `GET` | `/v1/numbers/my` | User | Customer's assigned numbers |
| `POST` | `/v1/numbers/{did}/request` | User | Reserve a number for admin review |

### Carriers (Admin only)
Carrier gateway management — backed by `carrier_gateways` (Bandwidth Dallas/LA).
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/carriers` | List carrier gateways |
| `POST` | `/v1/carriers` | Create carrier gateway |
| `GET` | `/v1/carriers/{carrier_id}` | Get carrier detail |
| `PATCH` | `/v1/carriers/{carrier_id}` | Update carrier |
| `DELETE` | `/v1/carriers/{carrier_id}` | Delete carrier |
| `POST` | `/v1/carriers/{carrier_id}/test` | Probe carrier reachability |

### Rates (Admin only)
Rate table / rate entry management — backed by `rate_tables`, `rates`.
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/rates` | List rate entries (filterable) |
| `POST` | `/v1/rates` | Create rate entry |
| `GET` | `/v1/rates/margins` | Margin analysis (rate vs cost) |
| `GET` | `/v1/rates/lookup` | Longest-prefix rate lookup for a destination |
| `GET` | `/v1/rates/{rate_id}` | Get rate entry |
| `PATCH` | `/v1/rates/{rate_id}` | Update rate entry |
| `DELETE` | `/v1/rates/{rate_id}` | Delete rate entry |

### Tiers (Admin only)
CPS tier management — backed by `cps_tiers`.
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/tiers` | List all tiers |
| `GET` | `/v1/tiers/trunk` | List trunk-type tiers |
| `GET` | `/v1/tiers/api` | List api-type tiers |
| `GET` | `/v1/tiers/{tier_id}` | Get tier |
| `POST` | `/v1/tiers` | Create tier |
| `PATCH` | `/v1/tiers/{tier_id}` | Update tier |
| `DELETE` | `/v1/tiers/{tier_id}` | Delete tier |

### SIPp (Admin only)
SIPp load-test control. The runner service is not yet deployed — `POST /run` returns a mock result or 503.
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/sipp/presets` | List load-test presets |
| `POST` | `/v1/sipp/run` | Trigger a SIPp load test (mock/503 until runner deployed) |

### SBC (Admin only)
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/sbc/stats` | Per-SBC call distribution over last N minutes (reads `cdrs.sbc_id`) |

### Homer (Admin only)
SIP trace search via qryn (Loki-compatible API over ClickHouse). Homer 10 — no JWT flow to Homer itself; these endpoints require platform admin auth.
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/homer/aliases` | Static IP-to-name alias map for ladder diagrams |
| `POST` | `/v1/homer/search` | Search SIP traces with A/B-leg correlation (qryn LogQL + direct ClickHouse) |

### Onboarding
New-RCF-customer intake pipeline (`pending → billing_verified → approve → active`, or `rejected`). Backed by `onboarding_requests`.
| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/onboarding` | None | Public intake form submission |
| `GET` | `/v1/onboarding` | Admin | List onboarding requests |
| `GET` | `/v1/onboarding/{request_id}` | Admin | Get request detail |
| `POST` | `/v1/onboarding/{request_id}/verify-billing` | Admin | Mark billing verified |
| `POST` | `/v1/onboarding/{request_id}/approve` | Admin | Approve + provision (creates customer/user/RCF) |
| `POST` | `/v1/onboarding/{request_id}/reject` | Admin | Reject request |

### Build-a-Bot
All under `/v1/bots` and `/bots`; see `docs/BUILD_A_BOT_CONTRACT.md` B4 for shapes.
| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/bots/status` | Product / entitlement / write / engine / email flags (never 404) |
| `GET` | `/v1/bots/molds`, `/v1/bots/voices` | Registry |
| `GET` / `POST` | `/v1/bots` | List (B3 without answers/developer, plus `last_7_days`) / create |
| `GET` / `PUT` / `DELETE` | `/v1/bots/{id}` | Full record / save draft / soft delete (number released) |
| `POST` | `/v1/bots/{id}/validate`, `/publish`, `/pause`, `/resume` | Lifecycle |
| `GET` | `/v1/bots/{id}/versions`, `/test`, `/conversations`, `/jobs` | Per-bot reads |
| `PUT` | `/v1/bots/{id}/number` | Bind / unbind a number (409 `number_in_use`) |
| `POST` | `/v1/bots/{id}/jobs` | Operations Worker job |
| `GET` | `/v1/bots/numbers/available`, `/collections`, `/usage`, `/do-not-call` | Customer-wide reads |
| `GET` | `/v1/bots/conversations/{id}`, `/v1/bots/jobs/{id}` | Detail |
| `POST` | `/v1/bots/jobs/{id}/cancel` | Cancel queued calls of a job |
| `DELETE` | `/v1/bots/do-not-call/{id}` | Remove a do-not-call entry |
| `POST` | `/v1/bots/fs/conversations` | FreeSWITCH result ingest (ingest secret) |

### Payphone (Admin only)
Proxy to the x402 demo; all under `/v1/payphone` and `/payphone`. Bodies are the demo's (`demos/x402/CONTRACT.md` C3, C5, C6).
| Method | Path | Upstream (demo) |
|---|---|---|
| `GET` | `/v1/payphone/status` | `{configured, reachable, detail}`; probes `GET /health` (3 s) |
| `GET` | `/v1/payphone/demo/health` | `GET /health` |
| `GET` | `/v1/payphone/demo/info` | `GET /v1/info` |
| `GET` | `/v1/payphone/demo/accounts/{address}` | `GET /v1/accounts/{address}` |
| `GET` | `/v1/payphone/demo/events?after=&limit=` | `GET /v1/admin/events` (`limit` 1–500) |
| `GET` | `/v1/payphone/demo/calls?limit=&offset=` | `GET /v1/admin/calls` (`limit` 1–200) |
| `GET` | `/v1/payphone/demo/calls/{call_id}` | `GET /v1/admin/calls/{call_id}` |
| `GET` | `/v1/payphone/demo/channels` | `GET /v1/admin/channels` |
| `GET` / `POST` | `/v1/payphone/demo/billing-runs` | `GET` / `POST /v1/admin/billing-runs` (POST audited, no body) |
| `GET` | `/v1/payphone/demo/summary` | `GET /v1/admin/summary` |
| `GET` | `/v1/payphone/demo/agent/status` | `GET /v1/admin/agent/status` |
| `POST` | `/v1/payphone/demo/agent/run` | `POST /v1/admin/agent/run` (audited, JSON object ≤ 16 KiB) |
| `GET` | `/v1/payphone/demo/agent/runs/{run_id}` | `GET /v1/admin/agent/runs/{run_id}` |

### Docs (when ENABLE_DOCS=true)
| Method | Path | Description |
|---|---|---|
| `GET` | `/docs` | Custom dark-themed Swagger UI |
| `GET` | `/redoc` | Custom dark-themed ReDoc |

## Custom Documentation UI

Swagger UI and ReDoc are served via custom HTML with a dark theme matching the dashboard design (background #0f1117, text #e2e8f0, blue accent #3b82f6). The default FastAPI docs are disabled (`docs_url=None, redoc_url=None`) and replaced with these custom routes.

## Request Timing

Every HTTP response includes an `X-Response-Time-Ms` header with the request duration in milliseconds.
