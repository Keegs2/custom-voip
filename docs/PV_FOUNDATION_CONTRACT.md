# Programmable Voice foundation — contract and work orders

Date: 2026-12-09. Branch `feat/pv-foundation` (base `unified`). Sandbox.

This is the first build of the Programmable Voice plan the owner approved on
2026-12-09: **make the product safe and correct, and let a developer serve
themselves** (plan steps 2 and 3), plus the written live-call test matrix
(step 1) for the owner to run. The reviews it answers are summarised in
"Findings this build closes" at the end; each work order lists its items.

**Not in this build** (later builds, do not start them): the per-node engine
service, speech input, answering-machine detection, two-way media streams,
TwiML/BXML compatibility mode, SDKs and CLI, test credentials, a payment
rail, self-service sign-up, number purchase, the port to the production
codebase. The current Lua engine (`handlers/api_voice.lua`) stays and is
fixed in place.

## Owner decisions (binding)

1. Safety and correctness fixes are made in the current Lua engine now; the
   engine service comes later.
2. A Programmable Voice customer **sees the price of their own calls**
   (price and billed duration). Carrier cost, margin and routing stay hidden.
3. **911 is not offered** on Programmable Voice: emergency and N11 numbers are
   refused on every path a call can leave, and the docs say so.
4. Fraud and rate limits **fail closed**.
5. Password rule for portal users stays as it is (out of scope here).
6. Sandbox: nothing here is cleared for production.

## Teams (five agents share ONE checkout; edit only what you own)

| Team | Owns |
|---|---|
| **TEL** | `docker/freeswitch/**`, `docker/kamailio/**`, `tests/lua/**`, `tests/twiml/**`, `docker-compose*.yml`, `.env*.example`, `.github/ci.env`, `docs/PV_ENGINE.md` (new), `docs/runbooks/PV_LIVE_TEST_MATRIX.md` (new), root `CLAUDE.md` |
| **API-A** (core) | `docker/postgres/init/49_pv_core.sql`, `docker/api/src/pv/**` except the paths API-B owns, `docker/api/src/main.py`, `middleware/auth.py`, `auth/**`, `routers/calls.py`, `routers/api_dids.py`, `services/esl_client.py`, `tests/test_pv_core*.py`, `tests/test_pv_api*.py`, `docker/api/CLAUDE.md`, `docker/api/src/CLAUDE.md` |
| **API-B** (delivery and money) | `docker/postgres/init/50_pv_delivery.sql`, `docker/api/src/pv/delivery/**`, `pv/signing.py`, `pv/rating.py`, `pv/usage.py`, `pv/recordings.py`, `pv/routes_b.py`, `routers/cdrs.py`, `routers/recordings.py`, `routers/customers.py` (the webhook-secret routes only), `services/tenant_redaction.py`, `services/webhook_signing.py`, `docker/postgres/init/40_payments_ledger.sql` is NOT edited (supersede `rate_cdr` in script 50), `tests/test_pv_delivery*.py`, `tests/test_pv_money*.py`, `tests/fixtures/pv_signature_vectors.json` |
| **UI** | `docker/ui/**` except `pages/docs/**` |
| **DOCS** (starts after API-A and API-B report) | `docker/ui/app/src/pages/docs/**`, `docs/PRODUCTS.md` |

Nobody edits this file. Nobody commits, pushes, runs docker, gcloud or ssh.
No network in tests. Plain professional code: no dead code, no speculative
options, comments only where the reason is not obvious. Every value from a
customer that reaches FreeSWITCH goes through `lib/sanitize.lua`; every value
interpolated into an ESL command goes through the existing validators. If a
contract point cannot be met, or two contracts conflict, **stop and report**;
do not invent a variant.

---

## Part 1 — Contracts

### K1. Identifiers

- **Account SID**: `AC` + 32 lower-case hex, random, stored in
  `customers.account_sid` (unique, created for every customer by script 49 and
  on customer creation). It replaces the integer customer id everywhere a
  customer sees an account identifier.
- **Call SID**: `CA` + the FreeSWITCH channel UUID of that leg with dashes
  removed (32 hex). The API chooses the UUID for calls it places
  (`origination_uuid`). A leg created by `<Dial>` is its own call with
  `parent_call_sid`.
- **API key**: `crag_live_<prefix>_<secret>`: `prefix` 12 chars and `secret`
  40 chars from `[A-Za-z0-9]`. Only `prefix` and `sha256(secret)` are stored.
- **Event id**: UUIDv4 string chosen by whoever emits the event.

### K2. Schema (script 49 = API-A, script 50 = API-B; both idempotent, both grant `api` and `freeswitch` what they need, both follow `docker/postgres/CLAUDE.md`)

Script 49:
- `customers.account_sid`.
- `pv_api_keys(id, customer_id, name, prefix UNIQUE, secret_hash, scopes text[], created_by, created_at, last_used_at, expires_at, revoked_at)`.
- `pv_calls`: `call_sid PK, customer_id, parent_call_sid, direction ('inbound'|'outbound-api'|'outbound-dial'), from_number, to_number, status, number_did, voice_url, voice_method, fallback_url, status_callback, status_callback_events text[], ring_timeout_seconds, max_duration_seconds, queued_at, started_at, answered_at, ended_at, duration_seconds, hangup_cause, sip_code, failure_reason, node, price numeric(12,6), price_unit, billed_seconds, rated_at, created_at, updated_at`.
  `status` ∈ `queued, initiated, ringing, in-progress, completed, busy, no-answer, failed, canceled`. Terminal states never change again.
- `pv_call_events(event_id PK, call_sid, customer_id, at, seq bigserial, type, detail jsonb)`.
- `pv_call_commands(id, call_sid, customer_id, command, args jsonb, created_at, taken_at)`.
- `pv_idempotency(customer_id, key, request_hash, status_code, response jsonb, created_at)`, unique `(customer_id, key)`, rows older than 24 h purged.
- Views for the `freeswitch` role (SELECT only; nothing else of these tables):
  - `pv_fs_number`: `did, customer_id, account_sid, enabled, voice_url, voice_method, fallback_url, customer_active, international_enabled, max_concurrent_calls`.
  - `pv_fs_call`: one row per non-terminal `outbound-api` call: `call_uuid` (dashed UUID), `call_sid, customer_id, account_sid, from_number, to_number, voice_url, voice_method, fallback_url, ring_timeout_seconds, max_duration_seconds, customer_active, international_enabled, max_concurrent_calls`.
  - `pv_fs_command`: untaken commands: `id, call_uuid, command, args`. Plus a function `pv_take_command(call_uuid uuid) RETURNS TABLE(id, command, args)` (SECURITY DEFINER, EXECUTE to `freeswitch`) that marks the oldest untaken command taken and returns it.

Script 50:
- `pv_signing_secrets(id, customer_id, secret, created_at, retired_at)`: at most two unretired per customer; existing `customers.webhook_signing_secret` values are copied in as each customer's first secret and the column is no longer read.
- View `pv_fs_signing_secret(customer_id, secret, created_at)` for `freeswitch`: unretired secrets, newest first.
- `pv_webhook_outbox` and `pv_webhook_deliveries` (K7).
- `pv_max_call_seconds(customer_id int, destination text) RETURNS int` (STABLE, EXECUTE to `api` and `freeswitch`): whole seconds the customer's available balance (balance + credit limit, minus the per-call fee) buys to that destination at their outbound rate, clamped to `[0, 14400]`; `0` when the destination has no rate. Inbound legs use the customer's inbound rate via `pv_max_inbound_seconds(customer_id int)`.
- A corrected rating path (K8).

### K3. What FreeSWITCH emits (TEL → API-A): `CUSTOM` events, subclass `pv::event`

Lua fires one FreeSWITCH event per fact; the API's ESL consumer receives it on
every worker and inserts with `ON CONFLICT (event_id) DO NOTHING`. Event
headers: `PV-Event-Id`, `PV-Call-Sid`, `PV-Customer-Id`, `PV-At` (ISO 8601 UTC,
milliseconds), `PV-Type`; the event body is one JSON object (`detail`), at most
8 KiB, already sanitised (no secrets, no signature values, no credentials;
URLs with their query string cut after 256 chars).

| `PV-Type` | When | `detail` |
|---|---|---|
| `call.initiated` | inbound call accepted for a number, or a `<Dial>` leg launched | `direction, from, to, number_did, parent_call_sid, voice_url, node` |
| `call.ringing` | far end ringing (outbound legs) | `{}` |
| `call.answered` | the leg is answered | `{}` |
| `call.completed` | the leg ended | `status` (K2 terminal state), `hangup_cause, sip_code, duration_seconds, billsec, ended_by ('caller'|'callee'|'api'|'limit'|'error')` |
| `fetch` | every HTTP exchange the engine makes for instructions | `purpose ('voice'|'fallback'|'action'|'redirect'|'wait'), method, url, attempt, signed (bool), status_code, latency_ms, bytes, error` |
| `verb` | each instruction as it starts | `index, name, attrs` (whitelisted attributes only), and on finish a second event `verb.done` with `index, result` |
| `recording` | a recording file is closed | `recording_uuid, seconds, channels, source ('record'|'dial')` |
| `refused` | the engine refused something | `what ('destination'|'concurrency'|'balance'|'url'|'limit'), code, message` |

For calls the API places, `call.initiated` / `ringing` / `answered` /
`completed` are ALSO derived by API-A from the standard channel events it
already consumes, so status never depends on Lua running. Lua still emits
them for inbound and `<Dial>` legs. Duplicates are harmless (state machine is
monotonic, events are keyed).

The CDR ingest (`mod_json_cdr`) remains the authority for completion and
billing: when the CDR of a `product_type=api` leg arrives, API-B finalises
`pv_calls` (status, duration, billed seconds, price) even if no event was
seen. API-A runs a reconciler that closes calls left non-terminal for longer
than their maximum duration plus 5 minutes as `failed` / `unknown`.

### K4. How the API drives FreeSWITCH (API-A → TEL)

- **Placing a call.** API-A inserts the `pv_calls` row (`queued`), then a
  dispatcher sends
  `bgapi originate {origination_uuid=<uuid>,pv_origin=rest,pv_call_sid=<sid>,pv_customer_id=<id>,origination_caller_id_number=<digits>,originate_timeout=<n>,ignore_early_media=true,…}sofia/external/<to>@<sbc> &lua(outbound_api.lua)`
  and does **not** wait for the answer. Only validated digits and ids are
  interpolated; URLs never are. `outbound_api.lua` reads everything else from
  `pv_fs_call` by `call_uuid`, re-validates the destination with
  `lib/outbound_policy`, and refuses (hang-up + `refused` event) on any
  mismatch. TEL may add variables it needs to the dial string by naming them
  in its report; API-A adds them.
- **Commands to a live call.** API-A inserts a `pv_call_commands` row, then
  sends `uuid_transfer <uuid> pv_reenter XML pv_control`. TEL provides the
  `pv_control` dialplan context (reachable only by transfer, never from a
  SIP profile) whose `pv_reenter` extension re-enters the engine; the engine
  calls `pv_take_command` and executes it. Commands: `redirect`
  (`args: {url, method}`; validated by API-A and again by the engine) and
  `hangup` is NOT a command (API-A uses `uuid_kill`). `send_digits` uses the
  existing ESL call. Works for inbound calls, API-placed calls and the parent
  of a `<Dial>`.
- **Limits the engine enforces** (fail closed): concurrent calls per customer
  with mod_hash `limit` on `pv_<customer_id>` from `max_concurrent_calls`
  (inbound legs, API-placed legs and `<Dial>` legs all count); maximum
  duration from `max_duration_seconds` (API-placed) or `pv_max_call_seconds` /
  `pv_max_inbound_seconds` (inbound and `<Dial>` legs), enforced inside
  FreeSWITCH with a scheduled hang-up; `0` seconds → refuse. One destination
  policy, `lib/outbound_policy`, for every leg that leaves the platform.

### K5. Webhook signing (API-B defines and publishes vectors; TEL implements in Lua; DOCS documents)

Every request the platform sends to a customer URL (instruction fetches from
the engine, callbacks from the API) carries BOTH:

- `X-Revup-Signature`: the existing scheme (`docs/WEBHOOK_SIGNING.md`),
  computed with the newest secret. Unchanged, for existing integrations.
- `X-Crag-Signature: t=<unix seconds>,v1=<hex>[,v1=<hex>]` where each `v1` is
  `HMAC-SHA256(secret, "<t>." + payload)` in lower-case hex, one per unretired
  secret (newest first). `payload` is the exact request body bytes for POST,
  and the exact request URL (as sent) for GET. Receivers should reject a `t`
  more than 300 seconds old.
- `X-Crag-Event-Id` on callbacks (the outbox id) and `X-Crag-Call-Sid`.

API-B writes `tests/fixtures/pv_signature_vectors.json` (secret(s), t, method,
url, body, expected header values, at least 8 cases incl. two secrets, GET,
empty body, non-ASCII, `&`/`=` in values) FIRST, before anything else, so TEL
can build against it. Both sides test against that file. Secrets are read by
the engine from `pv_fs_signing_secret` by customer id; **no secret is ever
placed in a channel variable, an event, a log line or a CDR**. A customer
with no secret gets unsigned requests and a `fetch` event with `signed:false`.

### K6. The public API (API-A builds the app and its conventions; API-B adds its routers)

A separate FastAPI application mounted at `/v2` with its own OpenAPI document
(`/v2/openapi.json`, public) that contains only the routes below. `/v1` and
the unprefixed routes stay the portal's API and are not documented publicly.

**Authentication** (middleware, before any gate): `Authorization: Bearer <api
key>`, or HTTP Basic with the account SID as user and the API key as password,
or the portal session token (so the portal uses the same routes). A key
resolves to the same `request.state.user` shape with `role: "machine"`,
`customer_id`, `scopes`, `key_id`; `last_used_at` is updated at most once a
minute per key. Machine callers pass `get_customer_filter` as that customer
and are refused by `require_admin` and by every route outside `/v2`.
A revoked or expired key is 401 at once. Scopes: `calls:read, calls:write,
numbers:read, numbers:write, recordings:read, webhooks:read, webhooks:write,
usage:read`; a key with no scopes listed has all of them; a session has all.
Product gate: the customer must have the API product (as `require_api_product`).

**Conventions** (every route): JSON; ISO 8601 UTC with `Z`; ids as in K1;
`X-Request-Id` on every response; errors
`{"error": {"code", "message", "request_id", "doc_url"}}` with a stable `code`
catalogue in one module; lists `{"data": [...], "next_cursor": "<opaque>|null"}`
with `?limit=` (1–200, default 50) and `?cursor=`; `Idempotency-Key` honoured
on every POST (same key + same body → the stored response; same key +
different body → 409 `idempotency_key_reused`; stored 24 h); rate limit per
key or session of 600 requests a minute by default with `429` +
`Retry-After` and code `rate_limited`; the limiter and the call limits fail
closed (503 `limits_unavailable`) when Redis is down.

**Routes — API-A**

| Route | Scope | Behaviour |
|---|---|---|
| `GET /v2/account` | any | `account_sid, name, status, limits {calls_per_second, calls_per_minute, concurrent_calls, max_call_seconds}, pricing {per_call_fee, currency}, features` |
| `POST /v2/calls` | `calls:write` | body `{from, to, url, method?, fallback_url?, status_callback?, status_callback_events?, timeout? (5–120, default 60), time_limit? (seconds)}`. Checks in order: body → `from` is an enabled API number of the customer → destination policy (422 `destination_not_allowed`; emergency → `emergency_not_supported`) → URLs (existing SSRF validators) → rate/concurrency → balance (`402 insufficient_balance` when `pv_max_call_seconds` is 0). Inserts the call `queued`, returns **201** with the call resource at once. The dispatcher places it; failure to place → `failed` with `failure_reason` |
| `GET /v2/calls` | `calls:read` | filters `status, direction, from, to, number, parent_call_sid, started_after, started_before` |
| `GET /v2/calls/{call_sid}` | `calls:read` | the call resource: K2 fields with `price`, `price_unit`, `billed_seconds`, plus `quality` (MOS, loss, jitter per direction from the CDR when present, else null) and `legs` (child call sids) |
| `GET /v2/calls/{call_sid}/events` | `calls:read` | the timeline (K3 events + API-side events such as `command`, `callback`), oldest first |
| `POST /v2/calls/{call_sid}/actions` | `calls:write` | `{action: "hangup"}` · `{action: "redirect", url, method?}` · `{action: "send_digits", digits}`. 409 `call_not_active` when terminal. Works for inbound and API-placed calls |
| `GET /v2/numbers`, `GET /v2/numbers/{did}`, `POST /v2/numbers`, `PATCH /v2/numbers/{did}`, `DELETE /v2/numbers/{did}` | `numbers:*` | the customer's API numbers: `did, enabled, voice_url, voice_method, fallback_url, status_callback, status_callback_events, created_at`. `POST` attaches a number already assigned to the customer (existing ownership rule) |
| `GET /v2/keys`, `POST /v2/keys`, `DELETE /v2/keys/{id}` | session only (a key cannot manage keys) | create returns the full key **once**; list shows `id, name, prefix, scopes, created_at, last_used_at, expires_at, revoked_at` |

`status_callback_events` ⊆ `initiated, ringing, answered, completed`
(default `["completed"]`).

**Routes — API-B** (exported as `pv.routes_b.routers`, a list of `APIRouter`
that API-A includes in the `/v2` app; and `pv.delivery.start()` / `stop()`
coroutines API-A calls from the lifespan)

| Route | Scope | Behaviour |
|---|---|---|
| `GET /v2/signing-secrets`, `POST /v2/signing-secrets`, `DELETE /v2/signing-secrets/{id}` | session only | list shows `id, created_at, retired_at, last4`; create adds a new secret (shown once) while the previous stays valid (max two unretired: 409 `too_many_secrets`); delete retires one (never the last: 409 `last_secret`) |
| `GET /v2/webhooks/deliveries` | `webhooks:read` | filters `call_sid, status, kind`; each: `id, kind ('status'|'recording'), call_sid, url, event, status ('pending'|'delivered'|'failed'), attempts, last_status_code, last_latency_ms, last_error, created_at, next_attempt_at, delivered_at` |
| `GET /v2/webhooks/deliveries/{id}` | `webhooks:read` | plus the request body sent and the first 2 KiB of the last response body |
| `POST /v2/webhooks/deliveries/{id}/replay` | `webhooks:write` | queues the same payload again as a new delivery |
| `GET /v2/recordings`, `GET /v2/recordings/{id}`, `POST /v2/recordings/{id}/media-link`, `DELETE /v2/recordings/{id}` | `recordings:read` (delete: session only) | recordings of the customer's API calls; `media-link` returns the existing short-lived tokenised URL |
| `GET /v2/usage` | `usage:read` | `?from&to&group_by=day` → calls, billed seconds, amount, per day, plus totals |

**Python seams between API-A and API-B** (exact names):
```python
# pv/delivery/__init__.py  (API-B)
async def enqueue_status_callback(conn, call: Mapping, event: str) -> None   # no-op unless the call wants that event
async def enqueue_recording_callback(conn, call: Mapping, recording: Mapping) -> None
async def start() -> None
async def stop() -> None
# pv/rating.py  (API-B)
async def finalize_call_from_cdr(conn, cdr: Mapping) -> None   # called by the CDR ingest for product_type=api legs
# pv/calls.py  (API-A)
async def apply_event(conn, event: Mapping) -> Mapping | None   # the one writer of pv_calls status; returns the call when status changed
async def get_call(conn, call_sid: str, customer_id: int | None) -> Mapping | None
```
`apply_event` calls `enqueue_status_callback` in the same transaction when a
status changes. The legacy `POST /v1/calls` family stays mounted and becomes
a thin wrapper over the same code (same safety), marked deprecated.

### K7. Callback delivery (API-B)

Status and recording callbacks are delivered by the API from an outbox, never
from the call thread: form-encoded POST (or GET when the method says so) with
`CallSid, AccountSid, From, To, CallStatus, Direction, ApiVersion, Timestamp,
SequenceNumber, ParentCallSid?` and, on `completed`, `CallDuration`, `Duration`
(billed minutes), `HangupCause`, `SipResponseCode`; recording callbacks add
`RecordingSid, RecordingUrl` (a platform URL, never a file path),
`RecordingDuration, RecordingChannels`. Signed per K5. Timeouts 5 s; up to 8
attempts with exponential backoff and jitter over about 24 hours; 2xx is
delivered; anything else retries; then `failed`. Ordered per call
(`SequenceNumber` increases; a later event is not sent before an earlier one
has succeeded or failed finally). SSRF: resolve the host, refuse non-public
addresses, and connect to the checked address. The worker claims rows
atomically so several API workers never double-send.

### K8. Money (API-B)

- Every `product_type=api` leg is rated **automatically** when its CDR is
  ingested: connect fee + per-minute rate in the rate's increments, exactly
  once (keyed by the call), as one ledger `usage` entry in the same
  transaction as the `pv_calls` price. The per-call fee for API-placed calls
  moves into the same step (the old background task is removed).
- No silent defaults: a destination with no rate is not billed at a made-up
  rate; the call is marked `rated_at` null with `failure_reason`-style note
  `unrated` in the timeline and listed for an administrator.
- The update of `cdrs` is bounded by the call's start time (never an unbounded
  scan into compressed chunks).
- Tenant redaction becomes per product: API customers get `price`,
  `price_unit`, `billed_seconds` and their own per-minute sell rate on their
  own calls and in `/v2/usage`; never carrier cost, margin, carrier or node.
  Other products are unchanged.
- Recordings and `GET /calls/live`-style views of a customer's own API calls
  are reachable with the API product (not only UCaaS).

### K9. What the engine must do differently (TEL)

Numbered so the report can tick them. Read the telephony review items in
"Findings" first.

1. Entry: inbound numbers resolve through `pv_fs_number`; API-placed calls
   through `pv_fs_call` (K4). Concurrency, balance and destination limits per
   K4, failing closed, each refusal a `refused` event and the right SIP
   answer.
2. **Fetch before answer** on inbound calls: send ringing, fetch the
   instructions, and answer only when the first instruction needs media.
   `<Reject>` then really rejects (486 / 603). Fetch budget: 3 s per attempt,
   2 attempts on the voice URL, then the fallback URL the same way; never
   more than about 12 s before the caller hears ringback or the result.
3. HTTP fetch hygiene: check the status code (only 2xx is a document), cap
   the body (64 KiB), `--proto =https` unless the dev flag allows http,
   follow no redirects, and **close the run-time SSRF hole**: resolve the
   host, refuse non-public addresses, and pin the fetch to the checked
   address, for every URL including those that arrive inside a document.
4. Signing per K5 on every fetch, inbound and API-placed, secrets read by
   customer id. Remove the secret (and `<Sip>` passwords) from channel
   variables.
5. Events per K3 for calls, fetches, verbs, recordings and refusals.
6. Status callbacks are no longer sent by the engine (K7). Remove the
   invented `/status` URL.
7. `<Play>` of an https URL works (load and configure the right module, with
   a bounded cache), and `waitUrl` with it.
8. `<Gather>`: a key press interrupts the prompt (barge-in); nested `<Say>`
   uses the engine's voice; with no `action` the digits are posted to the
   current document URL; sensible `numDigits` / `timeout` /
   `finishOnKey` defaults; `actionOnEmptyResult`.
9. `<Dial>`: caller hears ringback; `timeLimit`, `hangupOnStar`,
   `answerOnBridge`; the leg is a child call with its own events and CDR
   attribution; maximum duration per K4; a failed `action` fetch ends the
   call cleanly instead of running on.
10. `<Dial><Sip>`: off unless `PV_SIP_DIAL_ENABLED=true` (default false),
    because it leaves from FreeSWITCH directly today; refused with a
    `refused` event otherwise.
11. Live commands per K4 (`pv_control` context, redirect) for inbound and
    API-placed calls.
12. `<Connect><Stream>`: when the WebSocket peer goes away the verb ends and
    the document continues or the call ends; never an open silent call.
13. Recordings: written to a tmpfs spool, uploaded with retries from a queue
    that survives the call, deleted after the API acknowledges, never left in
    plaintext on disk, no internal path ever sent to a customer, long
    recordings handled (say the limit and enforce it with a clean stop);
    `recording` events.
14. Per-leg RTP timer and jitter buffer on legs where the engine plays,
    speaks or records (per leg only; never a fleet-wide setting).
15. The dead "simple bridge" branch in `outbound_api.lua` is removed.
16. Tests: Lua specs for every item above against the fake session; the
    signature vectors of K5; the twiml corpus still green. `docs/PV_ENGINE.md`:
    how the engine works now, every env var, what changed, what is not
    proven without a live call.
17. `docs/runbooks/PV_LIVE_TEST_MATRIX.md`: the numbered live-call checks the
    owner runs on the sandbox after deploy (the 22 questions of the
    telephony review plus the new behaviours), each with single-line
    commands, what to dial, and the expected result. **911 is never dialled;**
    the emergency refusal is tested through the API only and must be shown
    refused before any egress.

### K10. Portal (UI)

Read first: `docker/ui/CLAUDE.md`; the frontend review items in "Findings".
The Programmable Voice area becomes a product home at `/programmable-voice`
with tabs (deep-linkable), built from the portal's primitives and theme
tokens, both themes, for customers with the API product and for
administrators (who pick a customer, as on other product pages; the admin
"View as Customer" preview must work):

1. **Overview**: account SID (copy), limits and per-call fee from
   `/v2/account`, today's calls and spend from `/v2/usage`, recent calls,
   recent failed webhook deliveries, and a **first call** panel: pick one of
   your numbers, enter your own phone, "Call my phone" (`POST /v2/calls` with
   a hosted hello document the API team names in its report; if none is
   provided, a field for the URL), then open the call page while it rings.
2. **Numbers**: a table (not cards) of API numbers with voice URL, method,
   fallback URL, status callback and its events, enabled; edit in a panel;
   attach / detach.
3. **Calls**: list from `/v2/calls` with filters and cursor paging; **call
   page** `/programmable-voice/calls/:callSid`: header (status, from, to,
   direction, duration, **price**, hang-up cause in plain words), live
   **timeline** from `/v2/calls/{sid}/events` (instructions, each fetch with
   URL, status code, latency, signed or not, errors; status changes;
   callbacks with their delivery result), audio quality when present,
   recordings with playback, child legs, and actions (hang up, redirect,
   send digits) while the call is live. Polls while non-terminal.
4. **Developers**: API keys (create with name and scopes, shown once with
   copy; revoke; last used), signing secrets (add, see both during rotation,
   retire; the verification recipe for `X-Crag-Signature`), webhook
   deliveries (list, detail with request and response, replay), and a link to
   the API reference (`/v2/openapi.json` rendered by the docs team) .
5. Remove or fix what the review found false or broken: the old empty state
   and secret panel copy, the per-number cards, `window.confirm`, the Live
   Calls field-name and response bugs (fold call control into the call page
   for this product), the wrong status-callback hint.
6. Recordings reachable for API customers.

No secret is kept in a query cache, the URL, storage or a log. Hooks above
every early return; no `any`; accessible; laptop width. Build and lint under
the lock: `npm run build`, `npx eslint src` (0 errors, no new warnings).

### K11. Documentation (DOCS, after the API teams report)

Rewrite the Programmable Voice guide and add a reference, all generated from
or checked against the real `/v2` API and the engine's verb list: quickstart
(curl, Node, Python) that works as written; authentication and keys; every
route with request and response; every instruction with the attributes the
engine really honours (and those it ignores, listed honestly); what is sent
on each webhook; signature verification with working samples (Node, Python)
checked against the K5 vectors; status callbacks and retries; errors
catalogue; limits; pricing as the account shows it; "not supported yet"
(speech input, answering-machine detection, two-way media streams, emergency
calls) stated plainly. Remove every claim the review found false.
`docs/PRODUCTS.md` updated to match.

---

## Findings this build closes (from the 2026-12-09 reviews)

Money and safety: per-minute usage never billed automatically; no balance
protection or maximum duration during a call; API-placed calls skip the
premium / non-US NANP / N11 policy and `+911` is accepted; no concurrency
limit; limits fail open without Redis; silent default rates; fee bugs
(`0` fee treated as unset, fire-and-forget fee task, read-then-act balance).

Broken on a live call: `<Play>` of a URL; live redirect (transfers to an
extension that does not exist); `<Reject>` (call already answered); no
barge-in; `<Connect><Stream>` leaves a silent call; status callbacks go to an
invented `/status` URL once with no retry and the configured URL is ignored;
webhooks on API-placed calls are unsigned; signing has no timestamp; the
signing secret and `<Sip>` passwords sit in channel variables; `POST /calls`
blocks until answer and returns a generic 500 on busy / no-answer;
`active_calls` rows are never updated so a finished call never shows
completed; live control only for API-placed calls; up to 31 s of dead air
when a webhook is down; run-time URLs are not checked for private addresses;
recordings accumulate in plaintext on the media VM, upload once with no
retry, and can leak an internal path; no RTP timer or jitter buffer on media
legs; `<Dial><Sip>` bypasses the SBC.

Missing for a developer: API keys; an opaque account id; a call list; a
correct call resource; idempotency; consistent errors; rate limiting; a
curated public API reference; self-service signing secrets with overlap on
rotation; a webhook log with replay; recordings and call views for API
customers; per-call price; a product home with numbers, calls, developers;
correct documentation.

## Reporting (all teams)

Work in the foreground and report once, when done or truly blocked: files;
the exact last lines of your test / build / lint run; each numbered item
done / not done; every assumption; every place you chose between this
contract and existing behaviour; what the other teams need to know (names,
variables, routes); and what only a live call on the sandbox can prove.

API tests: `TEDOS_HOLDER=<team> tedos lock run test-run --wait -- env TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin /private/tmp/claude-501/s/799222525731/scratchpad/venv/bin/python -m pytest tests -q -rs -p no:cacheprovider`
(run your own files while working and the whole directory at the end; a
skipped test did not run, none of yours may skip). Lua:
`TEDOS_HOLDER=tel tedos lock run test-run --wait -- make test` or the narrower
target the Makefile offers for the Lua specs and the twiml corpus.
