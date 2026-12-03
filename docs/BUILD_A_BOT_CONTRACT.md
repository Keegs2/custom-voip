# Build-a-Bot — product contract and work orders

Date: 2026-12-03. Branch: `feat/build-a-bot` (base `unified`). Sandbox product.

Build-a-Bot is a **standalone product**: a customer picks a ready-made bot
("mold"), fills in a few blanks, picks a voice and a phone number, tries it,
and switches it on. A developer mode allows a custom bot. The bot talks to
callers in real time and can route calls, collect details, take messages,
reach an on-call person and place outbound calls.

Three teams work in parallel in ONE checkout. Each edits ONLY the paths it
owns. Where two sides meet, both code to Part 1 exactly; if a contract cannot
be met, stop and report instead of inventing a variant.

| Team | Owns (may edit) |
|---|---|
| **API** | `docker/api/**`, `docker/postgres/**`, `tests/**` (except `tests/lua/**`), `Makefile`, `scripts/sandbox/**` |
| **TEL** | `docker/freeswitch/**`, `docker/kamailio/**`, `docker-compose*.yml`, `.env*.example`, `.github/ci.env`, `tests/lua/**`, `docs/TEST_VM_DEPLOY.md`, `docs/BUILD_A_BOT_ENGINE.md` (new), root `CLAUDE.md` |
| **UI** | `docker/ui/**` |

Nobody edits this file. Nobody commits, pushes, runs docker, gcloud, ssh or
tofu. Brand: **Granite CRAG**; the product is written **Build-a-Bot**.

## Owner decisions (binding, 2026-12-03)

1. Standalone product, not a step inside the IVR builder.
2. Engine: the same Google-hosted live voice service Granite AiVR uses —
   Gemini Live on Vertex AI, reached from the media host with the VM's own
   service account (no API key). The rule against naming the model vendor in
   this repository is relaxed for this product. TED hostnames and secrets are
   still never written here.
3. Five molds: **Receptionist**, **After hours**, **On call**, **FAQ
   answerer**, **Operations Worker** (outbound). Plus a developer (custom) mode.
4. A bot may do everything in this document: route, collect, take messages,
   reach on-call people, place outbound calls.
5. Collections are **emailed to the platform administrator account(s)** for
   now (and always kept in the product so nothing depends on email).
6. Transcripts are stored and kept **90 days**. **No** "you are speaking with
   an automated assistant" announcement is played.
7. **No usage limits**. Usage is metered per customer from day one.
8. A per-customer entitlement plus kill switches.
9. The older three-engine "AI Voice Agents" pipeline is **retired** and
   replaced by this product.
10. These are test bots on the sandbox; nothing here is cleared for production.

---

## Part 1 — Contracts

### B1. Switches

| Switch | Where | Default | Off means |
|---|---|---|---|
| `BOTS_ENABLED` | API env | `false` (only exactly `true` enables) | every `/bots` route except `GET /bots/status` answers 404 |
| `BAB_ENABLED` | FreeSWITCH env | `false` | a bot number answers `CALL_REJECTED`; the audio module is not loaded |
| `customers.bots_enabled` | DB, set by a platform admin | `false` | tenant gets 403 `{"detail":"product_not_enabled"}`; FS rejects the customer's bot calls |

`bots_enabled` is on the customer row, accepted by `PUT /customers/{id}`
(admin only), and returned on the user payload (`/auth/login`, `/auth/me`) as
`bots_enabled: bool`. Platform admins are exempt from the tenant gate.
`readonly` users may read and never write (`require_writer`).

### B2. Molds (API owns the registry; UI renders it; nobody else hard-codes it)

`GET /bots/molds` →
```json
[{ "id": "receptionist", "name": "Receptionist", "tagline": "...", "description": "...",
   "direction": "inbound", "default_voice": "Kore",
   "capabilities": ["route", "collect"],
   "steps": [{ "id": "business", "title": "About your business",
               "fields": [{ "id": "business_name", "label": "Business name", "help": "...",
                            "type": "text", "required": true, "max_length": 80,
                            "default": null, "options": null, "item": null,
                            "min_items": null, "max_items": null }] }],
   "sample_dialogue": [{ "speaker": "caller", "text": "..." }, { "speaker": "bot", "text": "..." }] }]
```
Mold ids: `receptionist`, `after_hours`, `on_call`, `faq`, `operations_worker`.
Field `type` is one of: `text`, `long_text`, `phone`, `email`, `choice`
(`options: [{value,label}]`), `yes_no`, `time_zone`, `hours` (weekly opening
hours), `holidays` (list of dates), `routes` (list of destinations, B3),
`faq_list` (list of `{question, answer}`), `collect_fields` (list of fields to
ask the caller for, B3), `on_call_roster` (B3), `list` (`item` is a nested
field definition). The UI renders every field from this description alone; it
never knows a mold's fields in advance.

What each mold does (the API team writes the instructions; the customer never
sees or edits them in guided mode):

| Mold | Behaviour | Actions it may use |
|---|---|---|
| Receptionist | Greets, finds out what the caller needs, sends them to the right person or department, takes a message if nobody answers | route, collect |
| After hours | During opening hours the call goes straight to the daytime destination without the bot. Outside them the bot answers, handles what it can, takes a message, and can reach an urgent contact when the caller says it is urgent | route, collect |
| On call | Takes the details of an incident, decides urgency from the customer's own rules, rings the on-call people in order until one answers, and records the incident whatever happens | route (on-call), collect |
| FAQ answerer | Answers from the customer's own questions and answers only; says so when it does not know; offers a person or a message | route, collect |
| Operations Worker | Places an outbound call to a contact for a stated purpose (confirm, remind, notify, gather an answer), records the outcome, honours "do not call me" | collect, end |

### B3. The bot record (REST) — what the UI reads and writes

```json
{ "id": 12, "customer_id": 1, "name": "Front desk", "mold": "receptionist",
  "mode": "guided",                     // "guided" | "developer"
  "status": "draft",                    // "draft" | "live" | "paused"
  "voice": "Kore", "language": "en-US",
  "answers": { "business_name": "Acme", "...": "..." },   // keyed by mold field id
  "developer": null,                    // developer mode only, see below
  "number": "+16175550100",             // E.164 or null
  "published_version": 3,               // null until first publish
  "has_unpublished_changes": true,
  "created_at": "...", "updated_at": "..." }
```
Shared value shapes (used inside `answers` and `developer`):
- **route**: `{ "id": "sales", "label": "Sales", "kind": "extension" | "number", "target": "101" | "+16175550123", "ring_seconds": 25 }`.
  `id` is `[a-z0-9_]{1,24}`, unique in the bot. An `extension` target must be an
  active extension of the customer. A `number` target must be a valid NANP
  number (international only when the customer has
  `international_calling_enabled`).
- **collect field**: `{ "id": "caller_name", "label": "Caller's name", "type": "text" | "phone" | "email" | "date" | "time" | "number" | "choice" | "yes_no", "required": true, "choices": ["..."] }`.
- **hours**: `{ "time_zone": "America/New_York", "weekly": [{ "day": 1, "open": "09:00", "close": "17:00" }], "holidays": ["2026-12-25"] }` (`day` 1 = Monday … 7 = Sunday; several rows a day allowed).
- **on-call roster**: `{ "time_zone": "...", "tiers": [{ "label": "Primary", "route_ids": ["oncall_a"], "ring_seconds": 25 }], "shifts": [{ "days": [1,2,3,4,5], "start": "17:00", "end": "08:00", "tier_route_ids": [["oncall_a"], ["oncall_b"]] }] }`.
  With no matching shift the `tiers` order applies.
- **developer** (mode `developer`, mold `custom`): `{ "instructions": "≤ 8000 chars", "greeting": "≤ 300 chars", "routes": [route], "collect": [{ "id", "label", "fields": [collect field] }], "confirm_before_routing": true, "allow_interrupt": true, "hand_off_phrases": ["..."], "temperature": null, "completion_webhook_url": "https://… or null" }`.
  The completion webhook receives the conversation result (B6 shape, without
  the transcript unless `include_transcript` is set on the bot) signed with the
  customer's existing webhook signing secret (`X-Revup-Signature`).

Limits: name ≤ 80; 20 routes; 10 collect groups of ≤ 15 fields; 60 FAQ entries
(question ≤ 200, answer ≤ 800); 30 hand-off phrases; instructions as above.
Every customer-supplied string is validated server-side for the character
rules of the existing validators; no customer text ever becomes a dial string.

### B4. REST routes (all under `/bots`, Bearer session, tenant-scoped; admins pass `customer_id`)

| Route | Purpose |
|---|---|
| `GET /bots/status` | `{ "product_enabled": bool, "entitled": bool, "can_write": bool, "engine_ready": bool, "email_configured": bool }` — never 404/500 for a signed-in user |
| `GET /bots/molds`, `GET /bots/voices` | registry (B2); voices `[{ "id": "Kore", "name": "Kore", "gender": "female", "character": "Firm", "recommended": true }]` (the 30 names of the live voice service) |
| `GET /bots?customer_id=` | list (B3 records, no `answers`/`developer`) |
| `POST /bots` | `{ customer_id?, name, mold, mode }` → B3 (draft, answers = mold defaults) |
| `GET /bots/{id}`, `PUT /bots/{id}`, `DELETE /bots/{id}` | full record; `PUT` accepts `name, voice, answers, developer, include_transcript` and validates; `DELETE` unbinds the number |
| `POST /bots/{id}/validate` | `{ "ok": bool, "issues": [{ "field": "answers.routes[0].target", "code": "...", "message": "..." }] }` — never changes anything |
| `POST /bots/{id}/publish` | validates, compiles, stores an immutable version, sets `status: "live"` when a number is bound (else stays `draft` with a published version); 422 with `issues` when invalid |
| `POST /bots/{id}/pause`, `POST /bots/{id}/resume` | `status` paused ⇄ live |
| `GET /bots/{id}/versions` | `[{ version, published_at, published_by }]` |
| `GET /bots/numbers/available?customer_id=` | numbers the customer may bind: inventory status `assigned` to the customer and used by no other product or bot → `[{ "did": "+1…", "label": "…" }]` |
| `PUT /bots/{id}/number` | `{ "did": "+1…" | null }` → B3; 409 when the number is in use |
| `GET /bots/{id}/test` | `{ "dial": "*268<id>", "requires_softphone": true }` — the star code that runs this bot's CURRENT DRAFT from a softphone of the same customer |
| `GET /bots/{id}/conversations?from&to&outcome&limit&offset` | `{ items: [conversation summary], total }` |
| `GET /bots/conversations/{conversation_id}` | summary + `collections` + `transcript` (or `null` once purged) |
| `GET /bots/collections?customer_id&bot_id&limit&offset` | `{ items: [{ id, bot_id, bot_name, conversation_id, collect_id, label, fields: {..}, caller, created_at, emailed: "sent"|"pending"|"not_configured"|"failed" }], total }` |
| `GET /bots/usage?customer_id&from&to` | `{ "days": [{ "day": "2026-12-03", "conversations": 4, "talk_seconds": 512, "outbound_calls": 2 }], "totals": {…} }` |
| `POST /bots/{id}/jobs` | Operations Worker job (B7) |
| `GET /bots/{id}/jobs`, `GET /bots/jobs/{job_id}`, `POST /bots/jobs/{job_id}/cancel` | job list / detail with per-contact results / cancel |
| `GET /bots/do-not-call?customer_id=`, `DELETE /bots/do-not-call/{id}` | numbers that asked not to be called |
| `POST /bots/fs/conversations` | FS → API result ingest (B6), ingest-secret auth, JWT-exempt |

Conversation summary: `{ id, bot_id, bot_version, direction, test, caller, called, started_at, ended_at, talk_seconds, outcome, routed_to, route_result, caller_mood, collections_count, has_transcript }`.

### B5. What FreeSWITCH reads (API ⇄ TEL) — three read-only views for the `freeswitch` role

`bab_fs_number` — one row per bound number that may take calls:
`did` (E.164), `bot_id`, `customer_id`, `status` (`live`|`paused`),
`customer_active` (bool), `bots_enabled` (bool).

`bab_fs_bot` — one row per bot:
`bot_id`, `customer_id`, `customer_active`, `bots_enabled`, `status`,
`published_version` (int or null), `published_plan` (jsonb or null),
`draft_plan` (jsonb, the current draft compiled; null when the draft is
invalid), `draft_ok` (bool).

`bab_fs_outbound_call` — one row per queued outbound call:
`id`, `bot_id`, `customer_id`, `job_id`, `destination` (E.164), `caller_id`
(E.164, an assigned number of the customer), `status`, `contact` (jsonb: name
and the per-contact notes the plan may speak).

**The plan** (`published_plan` / `draft_plan`), written ONLY by the API compiler:
```json
{ "plan_version": 1, "bot_id": 12, "version": 3, "customer_id": 1,
  "mold": "receptionist", "direction": "inbound",
  "language": "en-US", "voice": "Kore", "model": null, "temperature": null,
  "instructions": "…the whole system text, already assembled…",
  "greeting": "Thanks for calling Acme, how can I help?",
  "confirm_before_routing": true, "allow_interrupt": true,
  "hand_off_phrases": ["representative", "operator"],
  "routes": [{ "id": "sales", "label": "Sales", "kind": "extension", "target": "101", "ring_seconds": 25 }],
  "fallback_route": "front_desk",
  "collect": [{ "id": "message", "label": "Take a message",
                "fields": [{ "id": "caller_name", "label": "Caller's name", "type": "text", "required": true, "choices": null }] }],
  "hours": null,
  "open_route": null,
  "on_call": null,
  "outbound": null }
```
- `model` / `temperature` null = the engine's defaults (`BAB_MODEL`).
- `hours` + `open_route` (After hours): when the call arrives inside opening
  hours and `open_route` is set, FS sends it straight to that route and no
  conversation starts. Outside hours the bot answers.
- `on_call`: the roster of B3 with `tier_route_ids` resolved against `routes`.
  The special route id `on_call` means "ring the people on call now, tier by
  tier". FS resolves who that is at call time from the roster and the clock.
- `outbound`: `{ "purpose": "…", "leave_voicemail": false }` for the
  Operations Worker; the contact's own details come from `bab_fs_outbound_call.contact`.
- Unknown `plan_version`, or a route `kind` the engine does not know → the
  engine refuses the plan (the call gets the failure behaviour below). The
  engine never guesses.

**The three actions the model may call** (the engine declares exactly these,
with enums built from the plan; nothing a caller or the model says can become
a destination):
- `route_call(route_id, caller_mood)` — `route_id` ∈ the plan's route ids
  (+ `on_call` when the plan has a roster). With `confirm_before_routing` the
  first call for a route is held until the caller has confirmed, as in the
  Granite IVR engine.
- `save_details(collect_id, fields, caller_mood)` — `collect_id` ∈ the plan's
  collect ids; `fields` only the declared field ids; required fields enforced
  by the engine before it accepts.
- `end_conversation(reason, caller_mood)` — `reason` ∈ `done`, `caller_asked`,
  `do_not_call`, `voicemail_reached`, `cannot_help`.
`caller_mood` ∈ `positive`, `neutral`, `negative`, `frustrated`.

**Call behaviour (TEL)**
- An inbound number found in `bab_fs_number` is product `bot`. It is looked up
  FIRST in the DID cascade. Paused bot, customer not active, `bots_enabled`
  false, `BAB_ENABLED` off or no published plan → `CALL_REJECTED` (603), never
  a carrier fallback.
- A route that fails (no answer, busy, error) returns the caller to a new
  conversation segment whose context says which route failed, so the bot can
  offer another destination or take a message. At most two such returns; then
  the fallback route, then a courteous hang-up.
- Any engine failure (service not ready in time, lost heartbeat, error,
  silence owed) → `fallback_route` when set, else hang up with
  `NORMAL_TEMPORARY_FAILURE`. Pressing `0` at any time → `fallback_route`.
- There is no conversation time limit; the engine renews the service
  connection as the Granite IVR engine does.
- Call audio is never written to disk. The transcript exists in memory and in
  the result only.
- **Test code**: `*268<bot_id>` dialled from a softphone in context `default`
  runs that bot's `draft_plan` when the softphone's `customer_id` equals the
  bot's (else `CALL_REJECTED`); the result is posted with `test: true`. Routes
  in a test are really dialled.
- **Outbound**: the API asks FS to place one call with
  `bgapi luarun bab_originate.lua <outbound_call_id>` over ESL. The Lua script
  reads the row from `bab_fs_outbound_call`, re-validates the destination with
  the existing outbound policy and the caller ID ownership rule, builds the
  dial string itself, and on answer runs the bot. The API never builds a dial
  string.
- CDR: a bot call's CDR carries `product_type=bot` and the customer id.

### B6. Conversation result (TEL → API)

`POST http://<API_HOST>:<API_PORT>/v1/bots/fs/conversations` with
`X-Ingest-Secret`, once per call, after hang-up (fire-and-forget, 3 attempts):
```json
{ "call_uuid": "…", "bot_id": 12, "bot_version": 3, "customer_id": 1,
  "direction": "inbound", "test": false, "outbound_call_id": null,
  "caller": "+16175550111", "called": "+16175550100",
  "started_at": "2026-12-03T15:04:05Z", "ended_at": "2026-12-03T15:05:28Z",
  "talk_seconds": 83, "segments": 1,
  "outcome": "routed",
  "routed_to": "sales", "route_result": "answered",
  "caller_mood": "neutral",
  "collections": [{ "collect_id": "message", "fields": { "caller_name": "Dana" } }],
  "transcript": [{ "at_ms": 1200, "speaker": "caller", "text": "…" }],
  "model": "gemini-live-2.5-flash-native-audio", "error": null }
```
`outcome` ∈ `routed`, `collected`, `completed`, `caller_hangup`, `fallback`,
`failed`, `no_answer`, `busy`, `do_not_call`, `voicemail`. `route_result` ∈
`answered`, `no_answer`, `busy`, `failed`, null. `bot_version` is 0 for a test
of a draft. The API answers 200 for anything it could parse (as CDR ingest
does), 401/503 per the ingest rules. It must be idempotent on `call_uuid`.

On ingest the API: stores the conversation; stores the transcript in its own
table (purged after `BOTS_TRANSCRIPT_RETENTION_DAYS`, default 90); stores each
collection; emails the platform administrators (B8); adds `do_not_call`
numbers to the customer's list; updates the outbound call and job; adds the
day's usage; fires the developer completion webhook.

### B7. Operations Worker jobs (API)

`POST /bots/{id}/jobs`:
```json
{ "name": "Delivery confirmations Dec 3", "purpose": "≤ 600 chars, what the call is for",
  "caller_id": "+16175550100",
  "contacts": [{ "name": "Dana Lee", "number": "+16175550111", "notes": "≤ 300 chars, spoken context" }],
  "window": { "time_zone": "America/New_York", "start": "09:00", "end": "20:00", "days": [1,2,3,4,5] },
  "max_attempts": 2, "retry_minutes": 30, "leave_voicemail": false }
```
≤ 500 contacts a job. `caller_id` must be an assigned number of the customer.
Numbers on the customer's do-not-call list are skipped (`skipped_do_not_call`).
The API runs jobs with a background worker: at most
`BOTS_OUTBOUND_CONCURRENCY` (default 2) calls at once per customer, only
inside the window, retries `no_answer`/`busy` up to `max_attempts`. Job detail
returns per contact: `status` (`queued`, `calling`, `done`, `no_answer`,
`busy`, `failed`, `skipped_do_not_call`, `cancelled`), `attempts`, `outcome`,
`caller_mood`, `collections`, `conversation_id`.

### B8. Email (API)

Recipients: every active user with role `admin` and no customer (the platform
administrators), unless `BOTS_COLLECTIONS_EMAIL_TO` (comma list) is set.
Transport: SMTP from env — `SMTP_HOST`, `SMTP_PORT` (587), `SMTP_USERNAME`,
`SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_STARTTLS` (true). When `SMTP_HOST` is
unset nothing is sent, the collection is marked `not_configured`, and it is
still fully visible in the product. Sending never blocks or fails the ingest;
failures are retried by the worker and end as `failed`. One email per
conversation that produced collections or an unanswered on-call incident:
subject `[Build-a-Bot] <bot name>: <collect label> from <caller>`, plain text
+ simple HTML, the collected fields, outcome, time, a link path to the
conversation. No transcript in the email.

### B9. Environment (TEL wires compose and examples; all default to off/safe)

API: `BOTS_ENABLED=false`, `BOTS_TRANSCRIPT_RETENTION_DAYS=90`,
`BOTS_OUTBOUND_CONCURRENCY=2`, `BOTS_COLLECTIONS_EMAIL_TO=`, `SMTP_*` (empty).
`engine_ready` in `/bots/status` is true when `BOTS_ENABLED` is true and the
API reads FreeSWITCH's global variable `bab_enabled` as `true` over ESL
(`global_getvar bab_enabled`; false on any error). TEL sets that global from
`BAB_ENABLED` only when the audio module actually loaded.

FreeSWITCH: `BAB_ENABLED=false`, `BAB_PROJECT` (Google Cloud project id,
required with `BAB_ENABLED=true`), `BAB_LOCATION` (default `us-east1`),
`BAB_MODEL` (default `gemini-live-2.5-flash-native-audio`), `BAB_DIR`
(default `/dev/shm/bab`, must be a tmpfs), `BAB_CONFIRM_ROUTING` (default
`true`, used when a plan does not say). The engine authenticates with the
VM's service account token from the metadata server; no key is stored.

---

## Part 2 — Work order: API team

Read first: `docker/api/CLAUDE.md`, `docker/api/src/CLAUDE.md`,
`docker/postgres/CLAUDE.md`, and `docs/UNIFIED_REMEDIATION_CONTRACTS.md`
(the auth, role, ingest and validator rules there still apply).

1. **Schema** — one new idempotent init script (next free number): `customers.bots_enabled`; tables for bots, immutable bot versions, number bindings (a number is bound to at most one bot, and a bound number may not be used by another product: enforce in the API and with a unique index), conversations, transcripts (own table), collections (with email state), do-not-call list (unique per customer + number), outbound jobs and outbound calls, per-customer daily usage; the three `bab_fs_*` views with `GRANT SELECT` to `freeswitch`; grants for `api` (tables and sequences — script 47 sets default privileges, still verify). Add `bot` wherever `product_type` values are constrained (CDRs, inventory) without breaking existing rows.
2. **Mold registry + compiler** (`services/bots/`): the five molds with their steps/fields (B2), carefully written instructions for each (clear, short, spoken-language behaviour; how to greet; when to route, collect, or end; never invent facts, numbers or policies; never read out phone numbers that are not in the plan; ask one question at a time; confirm details back; keep answers brief), and a pure `compile(bot, customer) -> plan` (B5) plus `validate` (B4). The compiler is the only writer of plans. Version the instruction templates. Developer mode compiles the customer's own instructions inside a fixed safety preamble.
3. **REST** — every route of B4 with tenant scoping, `require_writer`, the product gate (B1), and the remediation validators for every string. Number binding uses `number_ownership` (status `assigned`). Keep `draft_plan` / `draft_ok` up to date on every save.
4. **Ingest** — B6: idempotent, never loses a result, always 200 for parseable input.
5. **Email** — B8 with an outbox table and a background sender (no blocking I/O on the event loop; stdlib `smtplib` in a thread or an async client already in requirements — do not add a dependency unless necessary).
6. **Outbound worker** — B7: the scheduler, windows, retries, do-not-call, cancel, and the ESL `bgapi luarun bab_originate.lua <id>` call through the existing ESL client with its injection guard. A crashed or restarted API must not double-dial: claim rows atomically.
7. **Retention job** — daily purge of transcripts older than the setting.
8. **Usage** — the daily counters and `GET /bots/usage`.
9. **Entitlement** — `bots_enabled` on the customer model, `PUT /customers/{id}`, the user payload, `/bots/status`.
10. **Retire AI Voice Agents** — remove `routers/ai_agents.py`, the `/ws/ai-agent` socket, `services/ai_agent.py`, `services/ai_config.py`, the LLM/TTS provider modules and the provider half of `services/stt.py` that only they use, their tests and the `/ivr/webhook/ai-agent` route. Do not drop their tables (leave data in place; note it in the init script). Nothing else may break: check every import.
11. **Test users** — extend `scripts/sandbox/create_test_users.py` only if needed to make a bot testable (e.g. set `bots_enabled` on the sandbox customers behind an explicit option).
12. **Docs** — the API CLAUDE.md files: a Build-a-Bot section.

Tests (required): compiler output for every mold (golden plans), validation errors, tenant isolation on every route, the product gate and kill switch, number binding conflicts, ingest idempotency and each outcome, email outbox with SMTP unset / failing / succeeding (fake transport), outbound worker (window, retries, do-not-call, no double-dial, cancel) with a fake ESL, retention purge, usage counters, the three views' columns queried as the `freeswitch` role, and that removing the old agent code leaves the app importable with no dangling route. Run: `sh <scratchpad>/runtests.sh tests -q -rs` is the orchestrator's wrapper; you run `TEDOS_HOLDER=api tedos lock run test-run --wait -- env PATH=<your venv>/bin:$PATH TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rs -p no:cacheprovider`.

---

## Part 3 — Work order: TEL team

Read first: root `CLAUDE.md`, `docker/freeswitch/CLAUDE.md`,
`docker/freeswitch/scripts/CLAUDE.md`, `docker/freeswitch/conf/CLAUDE.md`.

**Reference implementation to port (read-only, do not edit it):**
`/Users/KeGrabhorn/ted-next/granite-ivr` — the Granite IVR engine's live AI
conversation: `freeswitch-module/mod_granite_audio.c` (the audio leg),
`agent/granite_ivr/converse.py`, `live_wire.py`, `websocket.py`,
`credentials.py` / `gce.py` (the per-call helper, standard library only),
`lua/granite_converse.lua` (the call script that owns the deadlines), its
tests and the harness's fake live service (`harness/`), `README.md` section
"AI conversation", and `/Users/KeGrabhorn/ted-next/deployment/docs/adr/0020-granite-ivr-ai-conversation-makes-one-outbound-connection.md`.
Port the design and the code faithfully and adapt it to this contract; keep
its safety properties (one outbound connection, the engine in charge, every
deadline owned by the call script, audio never stored, three gates). When
copying, remove anything specific to TED or to MetaSwitch, and never bring a
TED hostname, bucket name, project id or secret into this repository.

1. **Audio module** — build the ported module into the FreeSWITCH image at the pinned commit (name it for this product, e.g. `mod_bab_audio`), loaded only when `BAB_ENABLED=true`.
2. **Helper** — the per-call Python helper (standard library only; add `python3-minimal` or equivalent to the runtime image) under `docker/freeswitch/scripts/bab/`: reads the plan handed to it by the call script (a file in `BAB_DIR`, never the database), opens the live connection with the VM service account token, sends the setup (instructions, greeting, voice, the three actions of B5 with enums from the plan), enforces the actions (unknown route/collect/field refused; required fields; confirm-before-routing held then released; `end_conversation`), renews the connection before the service's limit, keeps the transcript in memory, and writes one result file for the call script.
3. **Call script** — Lua: plan load from `bab_fs_bot` (`lib/db_client.lua`), gates (B1/B5), opening-hours short-circuit, on-call resolution from the roster and clock, starting the helper and the audio, heartbeat and every deadline, DTMF `0`, route execution (extension → `verto.rtc/<ext>@<customer_domain>`; number → the existing carrier bridge with `lib/outbound_policy` and the customer's caller ID rule), failed-route return (≤ 2), fallback, and the B6 result POST (reuse the injection-safe curl pattern of `lib/rec_notify.lua`, internal URL rule, ingest secret). All plan values pass through `lib/sanitize` before any dial string or `session:execute`.
4. **Inbound routing** — `bab_fs_number` first in the DID cascade (`inbound_router.lua`), product `bot`, CDR variables.
5. **Test code** — `*268<bot_id>` in the `default` context (B5).
6. **Outbound** — `bab_originate.lua` (B5): validation, dial string, answer detection as far as FreeSWITCH offers it without extra modules, run the bot on answer, post `no_answer` / `busy` results too.
7. **Compose and env** — B9 in every compose file and example, `.github/ci.env`; the tmpfs for `BAB_DIR`; pass `BOTS_*` and `SMTP_*` to the API. Remove the old `AI_*` provider variables.
8. **Harness** — port the fake live service far enough to test the helper without the network: unit tests for the action enforcement, confirm-before-routing, result file, plan refusal; Lua specs for the gates, hours, on-call resolution, route failure returns and the outbound validation. Lua must stay valid in 5.3 and 5.5.
9. **Docs** — `docs/BUILD_A_BOT_ENGINE.md`: how it works, the gates, the env, what was ported from where and what changed, what is not proven without a live call, and the exact VM checks (module loaded, helper start, token fetch, a test call). Add the sandbox enable steps to `docs/TEST_VM_DEPLOY.md`, including the Google permission the VM's service account needs (`roles/aiplatform.user` on the project named in `BAB_PROJECT`) as an owner step — do not run it.

You cannot build the image or reach Google here. Say so plainly, verify what can be verified (compile the helper with `python3 -m py_compile`, run the unit tests, `xmllint` the XML), and list what only a VM can prove.

---

## Part 4 — Work order: UI team

Read first: `docker/ui/CLAUDE.md` (§13 hooks order, §15 design system: theme
tokens only, both themes, existing primitives). The product must feel
effortless for a non-technical customer: plain words, one decision per screen,
sensible defaults, nothing that looks like code in guided mode.

1. **Navigation** — "Build-a-Bot" in the sidebar Products group, shown when `bots_enabled` or admin (one predicate in `entitlements.ts`, a route guard using it). Remove the "AI Voice Agents" admin page, its route, nav item, API client and types; replace the AI Voice Agents docs guide with a Build-a-Bot guide.
2. **Home** (`/bots`) — the customer's bots as cards (name, mold, status, number, last 7 days: conversations and talk time), a prominent "Build a bot" button, an empty state that shows the five molds. When `/bots/status` says the product is off or the account is not entitled, a clear explanation instead of an error. An `engine_ready: false` or `email_configured: false` state is shown as a quiet notice, not a blocker.
3. **Builder** (`/bots/new`, `/bots/:id/edit`) — a stepper: **Pick a mold** (five cards with tagline and a sample conversation) → **Fill in the blanks** (the mold's `steps`, rendered generically from B2: every field type, inline validation from `POST /validate` issues mapped to fields) → **Pick a voice** (the 30 voices, grouped, recommended first) → **Pick a number** (available numbers, or "decide later") → **Try it** (the `*268<id>` test: a "Call it from my softphone" button that dials through the softphone when one is connected, otherwise the code to dial and why a softphone is needed) → **Go live** (publish; a summary of what callers will experience). Autosave the draft; never lose input; clear unpublished-changes state. Special editors: opening hours, holidays, routes (extension picker from the customer's directory or a phone number), FAQ list, collect fields, on-call roster with tiers and shifts.
4. **Bot page** (`/bots/:id`) — Overview (status, number, pause/resume, publish changes, versions), Conversations (list with outcome, mood, duration; detail with transcript and collected details), Collected details, and for the Operations Worker mold a **Calls to make** tab: create a job (purpose, caller ID, contacts pasted or typed, calling window, attempts), progress and per-contact results, cancel; plus the do-not-call list.
5. **Developer mode** — a clearly separate "Custom bot (for developers)" path: instructions, greeting, routes, details to collect, behaviour switches, completion webhook, and a short reference of the result payload. Guided bots never show these.
6. **Usage** — a simple usage view (per day and totals) on the home page or a tab.
7. **Admin** — a Build-a-Bot switch (`bots_enabled`) on the customer account page next to the other product switches.
8. **Guide** — a Build-a-Bot page in the docs group: what each mold does, how to build one, how to test it, what happens to collected details.

Report build and eslint results (0 errors, no new warnings), each item done /
not done, and anything in the contract you could not meet.

## Part 5 — Outcome (2026-12-03)

Built by the three teams against Parts 1–4 and reviewed by the orchestrator.

**Verified**

- API: `pytest tests` 738 passed (77 skipped: tools not on the review machine;
  CI runs them). Lua specs 385 passed. Helper tests 64 passed, on macOS and
  inside the built Linux image.
- FreeSWITCH image builds with `mod_bab_audio`; with `BAB_ENABLED=true` the
  module loads and `bab_enabled` reads `true`.
- Against a fresh database with script 48 and `BOTS_ENABLED=true`: a bot of
  each of the five molds was created, validated and published through REST;
  the plans read back through `bab_fs_bot` as the `freeswitch` role were
  accepted by both the Lua check and the helper's loader; a number bound once
  (second bind 409); a result was ingested once (repeat = `duplicate`);
  collections, usage and an Operations Worker job behaved as B4–B7 say; the
  `freeswitch` role cannot read the tables.
- One call inside FreeSWITCH to a draft bot (`*268<id>`), with the test suite's
  stand-in for the live voice service: audio module → helper → `save_details`
  → `end_conversation` → result stored by the API as a test conversation.
- UI: `npm run build` and `eslint` clean; the list, builder, bot page and
  conversation detail were opened in a browser against the real API.

**Not verified (needs the sandbox VM)**

- A conversation with the real Google live voice service (needs the VM's
  service account to be allowed to use it).
- A bot's transfer to an extension or an outside number, and an Operations
  Worker call actually placed.
- Email delivery (no SMTP settings existed during review).

**Decisions taken during the build**

- An extension a bot rings is 2 to 6 digits (what the call engine dials).
- `urgent` is reserved as a detail id in the guided molds: After hours and On
  call record it themselves.
- The result ingest is not behind `BOTS_ENABLED`, so a result is never lost
  when the product is switched off mid-call.
- Publishing a paused bot makes it live again (the UI says "Publish and resume").
- Opening hours cannot cross midnight in one row; use two rows.
- Apply script 48 before (or with) the FreeSWITCH update: the inbound router
  looks a number up in `bab_fs_number` first and logs an error per call until
  the view exists (the call still routes).

**Known gaps**

- A customer without GUCaaS types extensions by hand (the extension picker is
  GUCaaS-only).
- The do-not-call list shows the first 100 entries.
