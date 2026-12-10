# Programmable Voice flows: build contract

A customer builds how a call is handled in a visual builder, publishes it,
attaches it to numbers and runs it on calls they place. Sandbox branch
(`unified`); nothing here is cleared for production.

Three owners build at the same time against this file. Where your part needs
something another owner provides, build to the text here, not to their code.
If the contract is wrong or incomplete, stop and report it: do not change a
shared shape on your own.

## F0. Owners

| Owner | Paths |
|---|---|
| **API** | `docker/api/**`, `docker/postgres/**`, `tests/**` except `tests/lua/**` |
| **TEL** | `docker/freeswitch/**`, `tests/lua/**`, `docs/PV_ENGINE.md` |
| **UI** | `docker/ui/**` |

Nobody edits outside their paths. Nobody commits, pushes, stashes, switches
branch or runs `git checkout` / `git restore`: the three of you share one
checkout, and the orchestrator commits at the end.

## F1. Decisions (Owner, 2026-12-10)

1. A flow is reusable: many numbers may use one flow.
2. A flow has a draft and immutable published versions. A number follows the
   flow's live version. A call uses the version it started on until it ends.
3. The server is the only writer of what a call runs. The browser sends the
   graph; it never sends anything compiled.
4. Portal-only for now: the routes are under `/v2` but are session-only and
   not in the public reference.
5. A flow that records a forwarded call plays an announcement to the caller
   first; on by default.
6. "Take a message" stores a Programmable Voice recording (Recordings tab).
7. "Hand off to my server" is an advanced block: public https only.
8. Forward rings several numbers all at once or in order.
9. The admin `/flows` tool and the legacy `/ivr` and `/call-flows` routes
   stay; this product does not use them. No rating code changes.
10. Programmable Voice does not offer emergency calling: N11, 933 and 988 are
    refused when a flow is saved and are never dialled.

## F2. The graph (UI → API)

```json
{ "schema": 1,
  "nodes": [ { "id": "n1", "type": "say", "x": 120, "y": 80, "label": "Greeting",
               "config": { "text": "Thanks for calling." } } ],
  "edges": [ { "source": "start", "handle": "next", "target": "n1" } ],
  "viewport": { "x": 0, "y": 0, "zoom": 1 } }
```

- Node `id`: `^[A-Za-z0-9_-]{1,32}$`, unique. `label` ≤ 60 characters,
  optional. `x`, `y`, `viewport`: numbers, stored and returned, never
  interpreted.
- An edge is `(source, handle) → target`. At most one edge per
  `(source, handle)`. Unknown handles and edges to missing nodes are errors.
- An unconnected handle ends the call (hang up), except where a block says
  otherwise below.
- Limits: 100 nodes, graph JSON ≤ 200 KiB, 50 flows a customer, name 1–100
  characters.
- Text rule for every customer string: no control characters, none of
  `$ { } \ ` | [ ] < >` (the telephony sanitizer's set plus angle brackets).

| `type` | `config` | Handles |
|---|---|---|
| `start` | `{}`. Exactly one, id `start`. | `next` |
| `say` | `text` 1–1000; `voice` one of `default`, `female`, `male` (default `default`) | `next` |
| `play` | `url`: public https, ≤ 2000 | `next` |
| `pause` | `seconds` 1–30 | `next` |
| `menu` | `prompt` 1–1000; `voice` as `say`; `timeout` 2–30 (default 5); `repeat` 0–5 (default 2) | one per key the customer wired, from `0`–`9`, `*`, `#`; `timeout`; `invalid` |
| `hours` | `tz` IANA name; `windows` 1–14 of `{ "days": ["mon",…], "start": "09:00", "end": "17:00" }` (`start` < `end`, 24-hour) | `open`, `closed` |
| `caller` | `numbers` 1–50, each a full `+E.164` number or a prefix `+1617` (at least `+` and 2 digits) | `match`, `other` |
| `forward` | `numbers` 1–10 `+E.164`; `ring` `all` or `in_order`; `timeout` 5–120 (default 25); `caller_id` null or one of the customer's assigned numbers; `record` bool (default false); `announce_recording` bool (default true) | `unanswered` |
| `message` | `prompt` 0–1000 (empty = no prompt); `voice`; `max_seconds` 5–600 (default 120) | `next` |
| `handoff` | `url`: public https, ≤ 2000; `method` `POST` or `GET` | none |
| `hangup` | `{}` | none |

Behaviour:

- **menu**: one key. A wired key goes to its edge. No key in time follows
  `timeout`; a key with no edge follows `invalid`. When that handle is not
  wired the menu is replayed, at most `repeat` times in a row, then the call
  ends. `#` and `*` are ordinary keys.
- **hours**: evaluated when the block is reached, in `tz`.
- **caller**: tests the other party: the caller on an inbound call, the
  called number on a call the customer placed.
- **forward**: after an answered call ends, the flow ends. Busy, no answer and
  failure follow `unanswered`. `caller_id` null presents the call's own
  Programmable Voice number. With `record` and `announce_recording` the caller
  hears "This call may be recorded." before anything rings.
- **message**: prompt, beep, record until `#`, hang-up, 5 s of silence or
  `max_seconds`; then `next`.
- **handoff**: the call continues with the document at `url` and does not come
  back.

Validation result, everywhere it appears:

```json
{ "node_id": "n4", "field": "numbers", "code": "emergency_not_supported",
  "level": "error", "message": "Emergency numbers can't be dialled from a flow." }
```

`node_id` and `field` may be null. Levels: `error` (blocks publish), `warning`
(does not). At least these codes: `bad_shape`, `too_large`, `unknown_type`,
`bad_edge`, `missing_start`, `required`, `too_long`, `forbidden_characters`,
`invalid_number`, `emergency_not_supported`, `destination_not_allowed`,
`number_not_owned`, `invalid_url`, `invalid_time`, `invalid_time_zone`,
`loop_without_wait` (a cycle with no `menu`, `forward` or `message` in it),
`unreachable` (warning), `nothing_after_start` (error), `out_of_range`,
`invalid_value`. `field` is the bare config key (`numbers`), or the handle
name for `bad_edge`. A line break or tab in a text is a forbidden character;
the portal sends multi-line text as one line.

Saving refuses (422) only `bad_shape`, `too_large`, `unknown_type` and
`forbidden_characters`. Anything else is saved as a draft and returned in
`issues`.

## F3. Routes (API provides, UI calls)

All under `/v2`, session-only (`403 session_required` for an API key),
`include_in_schema=False`, the existing gates and error envelope. A platform
administrator names the customer with `?customer_id=` as on every `/v2` route.
Another customer's flow is `404 flow_not_found`.

| Route | Answer |
|---|---|
| `GET /v2/flows` | `{ "data": [FlowSummary], "next_cursor" }` |
| `GET /v2/flows/templates` | `{ "data": [ { "key", "name", "description" } ] }`: `blank`, `greeting_menu`, `forward`, `take_message` |
| `POST /v2/flows` `{ "name", "template"? }` | 201 `Flow` |
| `GET /v2/flows/{id}` | `Flow` |
| `PUT /v2/flows/{id}` `{ "name"?, "graph"? }` | `Flow` (with `issues`) |
| `POST /v2/flows/{id}/publish` | `Flow`, or 422 `flow_invalid` |
| `POST /v2/flows/{id}/duplicate` | 201 `Flow` |
| `GET /v2/flows/{id}/versions` | `{ "data": [ { "version", "published_at", "published_by", "is_live" } ] }` |
| `POST /v2/flows/{id}/versions/{n}/restore` | `Flow`: the draft becomes that version's graph; nothing is published |
| `DELETE /v2/flows/{id}` | 204, or 409 `flow_in_use` while a number uses it |

```json
FlowSummary = { "id": "FL3f9c…", "name": "Main line", "status": "draft" | "live",
  "live_version": 3 | null, "has_unpublished_changes": true,
  "numbers": ["+16175550100"], "updated_at": "…" }
Flow = FlowSummary + { "graph": {…F2…}, "issues": [ … ] }
```

`id` is `FL` + 32 hex, random. A 422 `flow_invalid` is the usual envelope with
one more top-level key: `{ "error": { "code": "flow_invalid", … }, "issues": [ … ] }`.

Numbers (`POST` / `PATCH /v2/numbers`, existing routes): accept `flow_id`
instead of `voice_url` (sending both is 422; setting one clears the other).
The flow must be the customer's and have a live version (409
`flow_not_published`). Every number representation gains
`"flow": { "id", "name" } | null`; while a flow is attached `voice_url` is
null in every answer.

Calls (`POST /v2/calls`, existing route): accept `flow_id` instead of `url`,
and `flow_draft: true` with it to run the draft (the builder's test call).
Without `flow_draft` the flow needs a live version. The call representation
gains `"flow": { "id", "name", "version" } | null`; `version` 0 is the draft.
No internal address appears in any answer or event a customer can read: where
a URL of the platform's own API would be shown, show nothing or the flow.

## F4. Documents (API serves, TEL's engine fetches)

The engine never learns what a flow is. It fetches instruction documents from
the platform API base (`FS_API_BASE_URL`), exactly as it fetches the hello
document.

- Start, a number: `<base>/v2/flow-doc/<FL…>?sig=<hex>` in `api_dids.voice_url`.
  The server pins the live version when it answers.
- Start, a placed call: `<base>/v2/flow-doc/<FL…>/<version>/start?sig=<hex>` in
  the call's voice URL.
- Continuation: `<base>/v2/flow-doc/<FL…>/<version>/<node>?e=<event>&a=<attempt>&sig=<hex>`,
  always absolute, always written by the server.
- `sig`: HMAC-SHA256 over account SID, flow id, version and node with a key
  derived from the JWT secret the way `pv/hello.py` derives its own (a
  different label), hex. The route also requires `X-Ingest-Secret`, and the
  request's `AccountSid` must be the flow's customer. Any failure is 404.
- `e`: `digits` (form field `Digits`, possibly empty), `dial`
  (`DialCallStatus`), `recorded`.
- The stored voice URLs are rebuilt from the flow id at startup, so a changed
  `FS_API_BASE_URL` does not strand them.

The server emits these instructions and no others:

```xml
<Say voice="…">text</Say>
<Play>https://…</Play>
<Pause length="3"/>
<Gather numDigits="1" finishOnKey="" timeout="5" actionOnEmptyResult="true"
        action="…?e=digits&amp;a=0…" method="POST"><Say>prompt</Say></Gather>
<Dial timeout="25" callerId="+1…" record="true" ringAll="true"
      action="…?e=dial…" method="POST"><Number>+1…</Number>…</Dial>
<Record maxLength="120" playBeep="true" finishOnKey="#" timeout="5"
        action="…?e=recorded…" method="POST"/>
<Redirect method="POST">https://…</Redirect>
<Hangup/>
```

`<Record>` is always followed by a `<Redirect>` to the same `e=recorded` URL:
the engine posts nothing for an empty or refused recording and runs the next
instruction instead, so the flow reaches `next` either way.

A document is the chain from one block up to and including the first `Gather`,
`Dial`, `Record`, `Redirect` or `Hangup`; `hours` and `caller` are resolved by
the server and emit nothing. A chain that ends without one of those ends with
`<Hangup/>`. `DialCallStatus` `completed` ends the call; anything else follows
`unanswered`. When the server cannot build a document it answers 200 with
`<Say>We're sorry, this call can't be completed right now.</Say><Hangup/>`.

## F5. Engine changes (TEL)

1. **`<Dial ringAll="true">`**: every `<Number>` rings at once; the first to
   answer is bridged and the rest stop ringing. Each target passes the same
   destination, balance and concurrency checks as today before anything rings;
   a refused target is left out, and when none is left the dial fails as
   today. At most 10 targets. Without the attribute, behaviour is unchanged.
   `DialCallStatus` as today.
2. **Same-origin rule for the platform API base**: an `action`, `<Redirect>`,
   media or wait URL on the platform API base is allowed only in a document
   that itself came from the platform API base. In a document from anywhere
   else it is refused like a private address. Start URLs from the database are
   unaffected.
3. **Follow-on documents**: the limit of 10 stays for documents from customer
   servers. Documents from the platform API base are counted separately, limit
   60.
4. **When a follow-on document cannot be fetched after the call was
   answered**: say "We're sorry, this call can't be completed right now." once,
   then end the call as today.
5. A leg that stopped ringing because another answered ends `LOSE_RACE`: it
   is `canceled`, never answered, and costs nothing (API: `pv/rating.py`,
   `pv/dispatcher.py`).
6. Lua specs for each, `docs/PV_ENGINE.md` and `docker/freeswitch/scripts/CLAUDE.md`
   updated. Lua stays valid in 5.3 and 5.5.

## F6. Security fixes to what exists (API)

Independent of the new product; they close what is open today.

1. `services/hosted_flows.py`: customer-authored URLs (redirect, play, action,
   wait) may not be relative and may not be on the platform API base; they get
   the same public-host check as `pv/urls.py`. Applied at save and again at
   render. Server-generated actions are not customer-authored.
2. `POST /ivr/webhook/{flow_id}`: the request's `AccountSid` must be the
   flow's customer; otherwise 404.
3. Dial targets in legacy flows get `pv/policy.py` at save.
4. Numeric attributes are typed and bounded.

## F7. Data (API)

Script `51_pv_flows.sql`, idempotent, applied twice by the existing test:
`pv_flows` (public id, `customer_id NOT NULL`, name, draft graph, draft plan,
draft ok, live version, created/updated by and at, `deleted_at`),
`pv_flow_versions` (immutable by trigger: graph, plan, content hash, compiler
version, published by and at), `api_dids.flow_id`, `pv_calls.flow_id` and
`flow_version`, grants for `api`. The `freeswitch` role gets nothing new.
Publish, attach, detach and delete write `admin_audit_log` rows.

## F8. The portal (UI)

1. **Flows tab** in Programmable Voice: list (name, status, numbers, last
   change), empty state with the templates, create, duplicate, delete (with
   the in-use message), open.
2. **Builder** at a lazy-loaded route under Programmable Voice, reusing the
   canvas engine in `src/flow/**` with a customer shell: no customer / product
   / line setup, no raw JSON, no ids. Autosave of the draft, an
   unsaved-changes guard, "Unpublished changes", Publish with the server's
   issues shown on their blocks and fields, version history with restore.
   Both themes. Below about 900 px: a notice that the builder needs a larger
   screen, and a read-only list.
3. **Blocks**, in plain words: Speak a message, Play audio, Pause, Ask for a
   key press, Business hours, Caller is…, Forward the call, Take a message,
   Hang up, and under Advanced: Hand off to my server. The forward block picks
   its caller ID from the customer's numbers and says that a forwarded call is
   billed as a call the account places.
4. **Attach**: the number form offers "My server" or "A flow I built"; the
   numbers list shows the flow's name.
5. **Test and place calls**: "Call my phone with this flow" in the builder
   (draft) and a flow choice wherever the portal places a call.
6. The admin customer-view path works: every request goes through the
   existing Programmable Voice scope helper; nothing calls an admin-only
   route.
7. Copy: the product is "Programmable Voice"; no carrier, cloud vendor, cost,
   margin or routing words; no "TTS", "Gather", "DID", "node", "TwiML".
8. A guide page in the Programmable Voice docs group.
9. Defects in the shared canvas that a customer would hit are fixed: the
   canvas follows the theme, the start block cannot be deleted, the store is
   reset when the customer scope changes. The admin `/flows` tool keeps
   working.

## F9. Done means

- API: `TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rs`
  passes with no new skips. New tests: tenant isolation on every flow route,
  API key refused, product gate, read-only, shape limits, every validation
  code, golden plans and documents for each block and template, the document
  route's three checks, version pinning across an edit, attach / detach /
  delete-in-use, `flow_id` on calls, F6 each.
- TEL: `lua tests/lua/run.lua` passes; new specs for F5.
- UI: `npm run build` in `docker/ui/app` passes; the theme-token check passes.
- Together: `tests/lua/spec/pv_flows_golden_spec.lua` runs the API's golden
  documents (`tests/fixtures/pv_flows_golden/`) through the engine.
- Each owner reports what was verified by a test, what was only read, and what
  only a live call or a browser can prove.
