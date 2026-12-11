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
| `FS_API_BASE_URL` | `http://127.0.0.1:8088` | Base FreeSWITCH uses to reach this API; written into `api_dids.voice_url` for hosted flows (`<base>/ivr/webhook/<id>`) and Programmable Voice flows (`<base>/v2/flow-doc/<FL…>?sig=`, rebuilt at startup). |
| `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` | _(unset)_ | First admin, created at startup only when no admin exists (password ≥ 12 chars). |
| `BOTS_ENABLED` | `false` | Build-a-Bot. Only exactly `true` enables it; off ⇒ every `/bots` route except `GET /bots/status` (and the FreeSWITCH result ingest) answers 404. |
| `BOTS_TRANSCRIPT_RETENTION_DAYS` | `90` | Build-a-Bot transcripts older than this are deleted (hourly check). |
| `BOTS_OUTBOUND_CONCURRENCY` | `2` | Operations Worker calls at once per customer. |
| `BOTS_COLLECTIONS_EMAIL_TO` | _(empty)_ | Comma list for collection emails; empty = every active platform admin (`role='admin'`, with or without a home customer). |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_FROM` / `SMTP_STARTTLS` | _(empty)_ / `587` / … / `true` | Email transport for Build-a-Bot collections. `SMTP_HOST` unset ⇒ nothing is sent and collections show `not_configured`. Port 465 = implicit TLS. `SMTP_FROM` falls back to `SMTP_USERNAME`. |
| `PV_RATE_LIMIT_PER_MINUTE` | `600` | `/v2` requests a minute per API key or session. Redis down ⇒ every `/v2` request is 503 (fails closed). |
| `PV_PUBLIC_BASE_URL` | _(empty)_ | Public origin of the API, no trailing slash. Prefixes `RecordingUrl` in recording callbacks and the `/v2` recording media links. |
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
- Exempt paths: `/auth/login`, `/v1/auth/login`, `/health`, `/health/detailed`, `/docs`, `/redoc`, `/openapi.json`, `/` (`/openapi.json` is the public `/v2` document, not the portal's routes)
- `/v2` and `/v2/*` pass through: the public API authenticates itself (API key, HTTP Basic or session; see "Programmable Voice: the public API"). An API key is never a credential on any other path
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

## Programmable Voice: the public API (`/v2`, `pv/`)

Contract: `docs/PV_FOUNDATION_CONTRACT.md` (K1–K8). `/v2` is a FastAPI
application of its own (`pv/app.py`), mounted in `main.py`. `/v1` and the
unprefixed routes stay the portal's API. Sandbox: not cleared for production.

- **Public reference:** `GET /v2/openapi.json` (no credential) lists the `/v2`
  routes and nothing else, with typed responses and the error envelope on
  every route. The portal application has `openapi_url=None`; its
  `/openapi.json` (and so `/docs`, `/redoc`) serves that same public document.
  `app.openapi()` still describes every portal route, for the test sweeps.
- **Credentials (`pv/auth.py`, `pv/keys.py`):** `Authorization: Bearer <API
  key>`, HTTP Basic (account SID : API key), or the portal session token. A
  key is `crag_live_<prefix 12>_<secret 40>`; `pv_api_keys` holds the prefix
  and `sha256(secret)` only. The key is returned once by `POST /v2/keys` and is
  never logged, audited or stored for an idempotent replay. Each request reads
  the key's row, so revocation and expiry apply to the next request. Every
  authentication failure is the same 401. `last_used_at` is written at most
  once a minute per key.
- **A key never leaves `/v2`:** `JWTAuthMiddleware` passes `/v2` through
  untouched and accepts only a session token everywhere else, so a key is 401
  on every portal route (`tests/test_pv_api.py` walks the whole route table).
  A key resolves to `role: "machine"`; a session token claiming that role is
  refused. `require_admin` and the writer gate refuse the role as well.
- **Who a request acts for:** `pv.auth.caller(scope, session_only=)` returns a
  `Caller(customer_id, is_admin, is_machine, user_id, key_id)`. A tenant or a
  key is its own customer (a `?customer_id=` they send is ignored); a platform
  administrator must name one with `?customer_id=` (400 `customer_required`).
  Take the caller from `require_scope("…")`, `any_caller` or `session_caller`;
  never read the customer from the token (`customer_scope_of` in
  `auth/dependencies.py` is the one reader).
- **Scopes:** `calls:read`, `calls:write`, `numbers:read`, `numbers:write`,
  `recordings:read`, `webhooks:read`, `webhooks:write`, `usage:read`. A key
  with none listed has all; a session has all. `/v2/keys` and
  `/v2/signing-secrets` are session-only (403 `session_required`).
- **Gates (`pv.auth.gate`, on every route):** the customer must have the API
  product (403 `product_not_enabled`, administrators exempt); a `readonly`
  login may not use a mutating method (403 `read_only`) except
  `POST /v2/recordings/{id}/media-link`.
- **Conventions (`pv/gateway.py`, one ASGI middleware, so a route added later
  gets them):** request id (`X-Request-Id`, `req_…`) on every answer;
  authentication; the request rate limit; body cap 256 KiB; `Idempotency-Key`
  on POST. Errors are `{"error": {"code", "message", "request_id",
  "doc_url"}}`; every code is in `pv/errors.py` `CATALOGUE` (other route
  modules add theirs with `declare()`); an unexpected exception is a 500
  `internal_error` envelope, never a trace. Lists are `{"data", "next_cursor"}`
  (`pv/pagination.py`, `?limit=` 1–200, default 50).
- **Idempotency (`pv/idempotency.py`, table `pv_idempotency`):** unique per
  `(customer_id, key)`, 24 hours. Same key + same request replays the stored
  2xx (`Idempotent-Replayed: true`); another request is 409
  `idempotency_key_reused`; a request still running is 409
  `request_in_progress`. A 4xx / 429 / 503 releases the key (nothing was
  done). A 500 keeps it claimed: the request may have had an effect and is
  never run twice. `POST /v2/keys` and `POST /v2/signing-secrets` are
  de-duplicated but their response (a secret) is not stored: a repeat is 409
  `response_not_stored`.
- **Limits fail closed (`pv/limits.py`):** 600 requests a minute per key or
  session (`PV_RATE_LIMIT_PER_MINUTE`), calls per second (the API tier) and
  per minute (`customers.cpm_limit`). Redis down or slow ⇒ 503
  `limits_unavailable`, for every `/v2` request. Concurrency is counted in
  `pv_calls` under a per-customer advisory lock (429
  `concurrency_limit_reached`).
- **Placing a call (`pv/calls.py` `create_call`):** checks in this order: body →
  `from` is an enabled number of the customer → destination policy
  (`pv/policy.py`, the twin of `lib/outbound_policy.lua`: N11 / 933 / 988 →
  `emergency_not_supported`; premium, non-US NANP and international without
  the flag → `destination_not_allowed`) → URLs (`pv/urls.py`) → call rate and
  concurrency → balance (`pv_max_call_seconds` = 0 → 402). It inserts the call
  `queued` and answers 201 at once. It never talks to FreeSWITCH.
- **Dispatcher (`pv/dispatcher.py`, every worker):** claims a queued call with
  one `UPDATE … SKIP LOCKED` (`pv_calls.dispatched_at`) and sends `bgapi
  originate` without waiting. Only ids and digits are in the command; the
  engine reads the URLs from the view `pv_fs_call`. A claimed call is never
  sent again unless FreeSWITCH says the channel does not exist and nothing of
  the call was ever seen. A call still queued after 60 s is failed. Failure
  reasons: `switch_unavailable`, `originate_rejected`, `originate_failed`,
  `invalid_call`, `dispatch_lost`, and `unknown` (the reconciler: non-terminal
  longer than its maximum duration + 5 minutes).
- **State machine (`pv.calls.apply_event`, the one writer of
  `pv_calls.status`):** `queued → initiated → ringing → in-progress →
  completed | busy | no-answer | failed | canceled`. Monotonic, terminal is
  final (also a database trigger), events keyed by `event_id`
  (`pv_call_events`), one call's events serialised by its row lock (an
  advisory lock while it has no row), early events applied when the call
  appears. A status change queues the status callback in the same transaction
  (`pv.delivery.enqueue_status_callback`). `duration_seconds` is talk time.
- **Events from FreeSWITCH (`pv/events.py`):** `CUSTOM pv::event` (the engine)
  and, for calls the API placed, the standard channel events
  (`CHANNEL_CREATE/PROGRESS/ANSWER/HANGUP_COMPLETE`), turned into events with
  ids derived from the call and the fact so all four workers derive the same.
- **Commands:** `hangup` = `uuid_kill` (a call still in the queue is cancelled
  without reaching FreeSWITCH); `redirect` = a `pv_call_commands` row, then
  `uuid_transfer <uuid> pv_reenter XML pv_control` (the engine takes the row
  with `pv_take_command`); `send_digits` = `uuid_send_dtmf`. `redirect` and
  `send_digits` need a call that is `in-progress` (409
  `call_not_in_progress`); a finished call is 409 `call_not_active`.
- **Hello document:** `GET /v2/account` returns `hello_url`
  (`<FS_API_BASE_URL>/v2/hello?account=<AC…>&sig=<hmac>`), a fixed document
  (`<Say>` + `<Hangup>`) the engine can fetch; `POST /v2/calls` accepts exactly
  the caller's own. The route checks the signature and nothing else.
- **Legacy `/v1/calls`** (`routers/calls.py`, deprecated): thin wrappers over
  `pv.calls` with the same checks. `POST` queues and answers at once
  (`caller_id` other than `from_did` is refused); `GET` reads `pv_calls` (rows
  from before it: the old `active_calls` / `cdrs` read); `POST …/update` maps
  `hangup` / `redirect` / `dtmf` to the same code, and keeps `transfer`.
- **Schema:** script `49_pv_core.sql` (`customers.account_sid`, `pv_api_keys`,
  `pv_calls`, `pv_call_events`, `pv_call_commands`, `pv_idempotency`,
  `api_dids.status_callback_events`, the views `pv_fs_number` / `pv_fs_call` /
  `pv_fs_command` and `pv_take_command()`: the `freeswitch` role has the views
  and the function, nothing else) and script `50_pv_delivery.sql`
  (`pv_signing_secrets`, `pv_fs_signing_secret`, `pv_webhook_outbox`,
  `pv_webhook_deliveries`, `pv_max_call_seconds`, `pv_max_inbound_seconds`,
  `pv_rate_call`). Both idempotent.
- **Delivery and money** (`pv/delivery/`, `pv/signing.py`, `pv/rating.py`,
  `pv/usage.py`, `pv/recordings.py`, `pv/routes_b.py`): callbacks from an
  outbox, `X-Crag-Signature`, rating at CDR ingest (one usage entry, ledger key
  `pv_usage:<call_sid>`, per-call fee included).
- **Tests:** `tests/test_pv_core.py`, `tests/test_pv_api.py` (real database,
  fake FreeSWITCH and Redis), `tests/test_pv_delivery*.py`,
  `tests/test_pv_money.py`.

## Programmable Voice flows (`pv/flows/`)

Contract: `docs/PV_FLOWS_CONTRACT.md` (F1–F9). A customer draws how a call is
handled, publishes it, attaches it to numbers and places calls with it.
Sandbox: not cleared for production.

- **The server is the only writer of what a call runs.** The browser sends the
  graph (F2); `pv/flows/graph.py` validates it, `pv/flows/compiler.py` (pure,
  `COMPILER_VERSION`) turns it into a plan. The draft is recompiled on every
  save (`pv_flows.draft_plan` / `draft_ok` / `draft_hash`, version 0); publish
  validates again with what is true of the customer now and writes an
  immutable `pv_flow_versions` row (a trigger refuses every update). A
  publish of a draft whose plan hash equals the live one writes nothing.
  `has_unpublished_changes` compares plan hashes, so moving or renaming a
  block is not a change.
- **Validation:** every code of F2 plus `out_of_range` and `invalid_value`.
  A save refuses (422 `flow_invalid`, the envelope plus top-level `issues`)
  only `bad_shape`, `too_large`, `unknown_type` and `forbidden_characters`;
  everything else is stored and returned in `issues`, and stops a publish.
  The text rule (no control characters, none of `$ { } \ \` | [ ] < >`) is
  applied to EVERY string in the graph, known key or not. Forward numbers
  get `pv/policy.py` with the customer's international flag; `caller_id` must
  be in `number_ownership.owned_numbers`; URLs must be public https and never
  the platform's own address. Issues are computed when read, never stored.
- **Routes (`pv/flows/routes.py`):** `/v2/flows…`, session-only (an API key is
  403 `session_required`), `include_in_schema=False`, tenant-scoped through
  `session_caller`; another customer's flow is 404 `flow_not_found`. Codes:
  `flow_not_found`, `flow_invalid`, `flow_in_use`, `flow_not_published`,
  `flow_version_not_found`, `too_many_flows` (50 a customer),
  `unknown_template`. Delete is soft and refused while a number uses the flow.
  `published_by` in the version list is the user's name when they belong to
  the customer, otherwise null (platform staff are not named).
- **Documents (`pv/flows/documents.py`, `render.py`, `urls.py`):** the engine
  never learns what a flow is; it fetches documents from
  `<FS_API_BASE_URL>/v2/flow-doc/<FL…>` (a number: the live version is chosen
  when it is fetched) and `…/<FL…>/<version>/<block>?e=&a=&sig=` (everything
  after: the version the call started on; a placed call starts at
  `…/<version>/start`). The route has no API credential (`gateway.py`
  `PUBLIC_PREFIXES`); it requires `X-Ingest-Secret`, the signature
  (HMAC-SHA256 over account SID, flow id, version, block; key derived from the
  JWT secret with its own label) and the request's `AccountSid` to be the
  flow's customer (the form body of a POST, the query of a GET). Any failure
  is the same 404. Once trusted, a document that cannot be built is the
  safe-failure document (200), never an error.
- **What is emitted:** exactly the instructions and attributes of F4, all
  XML-escaped. `hours` and `caller` are decided by the server. A menu with
  nothing wired for "no key" / "wrong key" is asked again with the attempt
  counter `a`, at most `repeat` times. `<Record>` is followed by a
  `<Redirect>` to the same continuation, because the engine reports to a
  record action only when something was recorded. `DialCallStatus`
  `completed` ends the call; anything else (missing or unknown included)
  follows `unanswered`. Play / hand-off addresses and forward numbers are
  checked again at render.
- **Numbers and calls:** `flow_id` on `POST` / `PATCH /v2/numbers` and
  `POST /v2/calls` instead of the URL (both = 422; the flow must be the
  customer's and live, else 404 / 409 `flow_not_published`); `flow_draft:
  true` (session only) runs the draft. The server writes the document URL
  into `api_dids.voice_url` / `pv_calls.voice_url` and the flow into
  `flow_id` (+ `flow_version` on a call). Representations carry `flow` and a
  null `voice_url`; neither `flow`, `flow_id` nor `flow_draft` is in the
  public reference. A database trigger clears `api_dids.flow_id` when any
  other writer changes the voice URL.
- **No platform address in what a customer reads:** `schemas.customer_url`
  (numbers, calls), `calls.event_out` (timeline: the URL becomes null and the
  event names the flow), `routers/api_dids.py` `_shown`. `pv/urls.py` refuses
  a `/v2/flow-doc/` URL from anyone, administrators included.
- **Startup:** `store.rebuild_voice_urls()` rewrites the stored URLs of
  numbers and of calls still in the queue from the flow id, so a changed
  `FS_API_BASE_URL` strands nothing.
- **Audit:** `pv_flow_publish`, `pv_flow_attach`, `pv_flow_detach`,
  `pv_flow_delete` rows in `admin_audit_log` (`target_type='pv_flow'`,
  `target_id` = the flow id), in the transaction of the change.
- **Security fixes to the legacy hosted flows (F6):** a customer-authored URL
  in `services/hosted_flows.py` is absolute, public and never on the platform
  base (save and render); `is_internal_url` compares the parsed scheme, host
  and port; `hosted_flow_id` accepts only the exact
  `<base>/ivr/webhook/<digits>`; `/ivr/webhook/{id}` requires the request's
  `AccountSid` to be the flow's customer (404); legacy dial targets get
  `pv/policy.py` at save (emergency numbers also at render); numeric
  attributes are typed and bounded (`NUMERIC_ATTRS`).
- **Schema:** script `51_pv_flows.sql` (idempotent).
- **Tests:** `tests/test_pv_flows_unit.py` (pure; golden plans and documents
  in `tests/fixtures/pv_flows_golden/`, regenerate with
  `PV_FLOWS_UPDATE_GOLDEN=1` and read the diff), `tests/test_pv_flows.py`
  (real database).

## Meeting rooms: size and who is in the picture (`routers/conference.py`, `services/conference_rooms.py`)

- **`MEETING_MAX_MEMBERS = 50`** is the platform's room limit; create / update
  refuse `max_members` outside 2..50 and every read returns
  `effective_max_members()` (an older row may hold more). The same number is
  the media server's `max-members`, `MEETING_MAX_MEMBERS` in
  `scripts/lib/outbound_policy.lua` and in the UI; the largest video grid has
  more tiles than that. `tests/test_conference_meeting_room.py` checks they
  agree.
- **`GET /conferences/{id}/live`** adds `max_members` and `is_full`; the lobby
  does not dial into a full room (FreeSWITCH would refuse the call silently).
- **`on_canvas` is inferred** (camera on, or the sharer while a screen is
  shared): FreeSWITCH has no read-only command that says who has a tile. It
  is correct only because every member has a tile to go to. Do not raise the
  limit without a larger grid.

## Softphone: add a person to a call (`routers/softphone_calls.py`, `services/softphone_conference.py`)

Three-way / ad-hoc conference from the browser softphone. Mounted at
`/softphone` behind the writer gate and `require_ucaas`; the three mutating
routes are in `READONLY_ALLOWED` (a read-only login's own call).

- **Authorisation:** `call_id` is the softphone's Verto call id = the
  FreeSWITCH channel UUID. It is never trusted alone: `_own_leg` reads
  `uuid_dump <id> json` and requires `variable_verto_user` to equal the
  caller's own login (`<their extension>@customer_<id>.voiceplatform.local`,
  the extension linked to them, the row `GET /webrtc/credentials` uses).
  mod_verto sets that variable from the authenticated socket; a client's own
  variables arrive as `verto_dvar_*`. Not theirs / no such call = the same 404.
  The customer comes from the extension row (`get_comms_customer`), never from
  a channel variable.
- **Who can be added:** an active extension of the same customer (not the
  caller, not somebody already on the call). No outside phone number: that
  would need the softphone's toll-fraud gate, caller-ID rule and a billed CDR
  (`default_outbound.lua`), which an API-originated leg does not pass through.
- **Mechanism (order matters):** ring the new person first
  (`bgapi originate {…}verto.rtc/<ext>@<domain> <room> XML softphone_conf`);
  only when they answered, `uuid_setvar_multi` both live legs
  (`park_after_bridge=true`, `softphone_party`, and `process_cdr=false` on a
  leg that posted no CDR before), then ONE `uuid_transfer <partner> -both
  <room> XML softphone_conf`. A failed invitation (busy, no answer, declined,
  not signed in, cancelled) changes nothing on the live call. Room =
  `call_<customer_id>_<16 hex>`, generated server-side; profile
  `softphone_call`, member flag `mintwo` (ends when one member is left).
- **Only a plain softphone call is moved:** both legs must have `product_type`
  empty or `ucaas` and no Programmable Voice / bot / queue marker (409
  `not_a_two_party_call`). A call already in its add-a-person room takes more
  people (up to `MAX_MEMBERS` = the profile's `max-members`) with no transfer.
- **State lives in FreeSWITCH**, so any worker can serve any request: the
  ringing invitation is the channel variable `softphone_conf_invite` on the
  inviter's leg; who a member is, is `softphone_party` (`ext:<n>` /
  `pstn:<number>` / `unknown`) on each leg.
- **Bounds:** one invitation at a time per call, 10 a minute per user (Redis;
  fails open), ring time `RING_SECONDS` = 20 (the request is held open until
  the outcome is known and the portal proxy allows an API request 30 s).
- **Command safety:** every value in an ESL command is generated here or
  matched against a strict pattern first; the only user text is the caller's
  display name reduced to `[A-Za-z0-9 .-]` (≤ 32 chars). `build_originate`
  raises instead of sending anything else.
- **CDRs:** the call still stores ONE row, with the content it would have had
  without the conference. The caller's leg posts as before; the ingest
  (`_get_callflow_caller_profile`) skips callflow entries of context
  `softphone_conf`, so destination and caller are the pre-conference ones.
  The callee's leg (never posted: `log-b-leg=false`) is kept unposted with
  `process_cdr=false`, because a transferred leg loses its originator profile
  and would otherwise post a second row. The added person's leg posts none.
  Consequences: an invitation is not in anybody's `/cdrs/my-history`, and the
  row's talk time ends when the original caller leaves, even if the others
  talk on.
- **Errors:** `{"detail": {"code", "message"}}`; an invitation that simply
  failed is a 200 `{"status": "failed", "reason", "message"}`.
- **Tests:** `tests/test_softphone_conference.py` (fake FreeSWITCH behind
  `services.esl_client.get_esl_client`; real database).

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
- `build_pv_originate()` + `submit_originate()` -- what places an API call
  (`pv/dispatcher.py`): `bgapi originate` of `sofia/external/<digits>@<sbc>`
  with ids and digits only (`origination_uuid`, `pv_origin=rest`, `pv_call_sid`,
  `pv_customer_id`, caller id, `originate_timeout`, `ignore_early_media`,
  `customer_id`, `product_type=api`, `direction`, `traffic_grade`,
  `sip_h_X-Carrier=primary`, `rtp_timer_name=soft`, `jitterbuffer_msec=60:200`);
  no URL. `bgapi_submit()` does not wait for the job and says whether the
  command was accepted, not sent, rejected or unknown. `TEST_MODE=true` uses
  `loopback/`.
- `kill_channel()` / `reenter_call()` / `send_digits()` / `channel_exists()` --
  live-call commands for `/v2`; they answer True, False (no such channel) or
  None (FreeSWITCH could not be asked).
- `add_listener()` -- every event (except BACKGROUND_JOB) with its body; the
  consumer also subscribes to `CHANNEL_PROGRESS[_MEDIA]`,
  `CHANNEL_HANGUP_COMPLETE` and `CUSTOM pv::event`.
- `originate_call()` and `redirect_call_confirmed()` -- the pre-`/v2` forms. No
  route calls them any more; `tests/test_remediation_unit.py` and
  `tests/test_esl_consumer.py` still exercise their argument checks.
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

### Public API (`/v2`)
Its own application and reference (`GET /v2/openapi.json`). API key, HTTP Basic or session.
| Method | Path | Scope |
|---|---|---|
| `GET` | `/v2/account` | any |
| `POST` / `GET` | `/v2/calls` | `calls:write` / `calls:read` |
| `GET` | `/v2/calls/{call_sid}`, `/v2/calls/{call_sid}/events` | `calls:read` |
| `POST` | `/v2/calls/{call_sid}/actions` | `calls:write` |
| `GET` / `POST` | `/v2/numbers` | `numbers:read` / `numbers:write` |
| `GET` | `/v2/numbers/attachable` | `numbers:read` |
| `GET` / `PATCH` / `DELETE` | `/v2/numbers/{did}` | `numbers:read` / `numbers:write` |
| `GET` / `POST` / `DELETE` | `/v2/keys[/{id}]` | session only |
| `GET` / `POST` / `DELETE` | `/v2/signing-secrets[/{id}]` | session only |
| `GET` / `POST` | `/v2/webhooks/deliveries[/{id}[/replay]]` | `webhooks:read` / `webhooks:write` |
| `GET` / `POST` / `DELETE` | `/v2/recordings[/{id}[/media-link]]` | `recordings:read` (delete: session only) |
| `GET` | `/v2/usage` | `usage:read` |
| `GET` / `POST` | `/v2/hello` | signature in the URL (the hosted hello document; not in the reference) |
| `GET` / `POST` / `PUT` / `DELETE` | `/v2/flows[/templates]`, `/v2/flows/{id}[/publish\|/duplicate\|/versions[/{n}/restore]]` | session only; not in the reference |
| `GET` / `POST` | `/v2/flow-doc/{id}[/{version}/{block}]` | the engine: ingest secret + signature + `AccountSid` (not in the reference) |

### Calls (legacy, deprecated: wrappers over `/v2`)
| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/calls` | Queue an outbound call (answers at once) |
| `GET` | `/v1/calls/{call_id}` | Call status from `pv_calls` |
| `POST` | `/v1/calls/{call_id}/update` | hangup, redirect, dtmf, transfer |
| `GET` | `/v1/calls/live` | UCaaS live-call view (not part of the public API) |

### Softphone calls (the caller's own call; UCaaS)
| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/softphone/calls/{call_id}/participants` | Add an extension of the caller's customer to their call (`{"target": "<ext>"}`); answers `joined` or `failed` + why |
| `DELETE` | `/v1/softphone/calls/{call_id}/participants/pending` | Stop ringing the person being added |
| `GET` | `/v1/softphone/calls/{call_id}/conference` | Whether the call is a conference, who is on it, `can_add` |
| `PUT` | `/v1/softphone/calls/{call_id}/conference/me` | Own `{"muted", "held"}` inside a conference |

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
| `GET` | `/v1/cdrs/my-history` | User | The caller's own softphone calls, from their side: `direction` (placed = outbound, received = inbound), `missed`, the other party. Derived at read time (`services/call_history.py`); `cdrs.direction` (the platform's direction) is never changed |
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
