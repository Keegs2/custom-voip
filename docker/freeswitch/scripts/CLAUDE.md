# FreeSWITCH Lua Scripts -- Unified (RCF foundation + UCaaS)

## Overview

All call routing logic lives in Lua scripts executed by mod_lua. FreeSWITCH's XML dialplan sets variables and delegates to Lua for dynamic routing decisions. Scripts query PostgreSQL (via luasql-postgres) and optionally Redis (via redis-lua) for DID lookups, customer validation, rate limiting, and fraud prevention.

**Phase 2 refactor (behavior-preserving):** `inbound_router.lua` is now a **thin
dispatcher** (~500 lines, down from ~1071). It resolves the DID and dispatches to
a per-product handler. Product logic lives in `handlers/{rcf,trunk,ucaas,api_voice}.lua`;
shared primitives live in `lib/{e164,caller_id,dialstring,session_timer,sbc,xml,hmac_sha256,vm_notify}.lua`.
Zero behavior change for the RCF/trunk/API SIP paths is proven against the Phase 0
golden baseline and the `tests/lua/spec` characterization suite (66 tests).

**Phase 3 (programmable voice):** the TwiML engine `voice_webhook.lua` was RENAMED
to `handlers/api_voice.lua`, its fragile regex XML parser was replaced with a real
pure-Lua parser (`lib/xml.lua`), and every customer webhook is signed with
HMAC-SHA256 (`X-Revup-Signature`, `lib/hmac_sha256.lua`).

**Phase 4 (UCaaS hardening):** voicemail/recordings write to the shared
`/media/spool` volume; `handlers/ucaas.lua` POSTs deposit metadata to the API via
`lib/vm_notify.lua`.

## Critical: mod_lua Module Loading Workaround

> **2026-12 remediation — new modules and scripts** (all loaded with `loadfile()`):
>
> | File | Purpose |
> |---|---|
> | `lib/sanitize.lua` | THE sanitizer for customer text (contract C4). A value containing a dollar sign, brace, backtick, pipe, square bracket, CR, LF or NUL (or a comma / whitespace in a dial position) is rejected, never repaired. Also: `digits`, `extension`, `nanp`, `pstn_target`, `client_identity`, `sip_uri` (public host only), `https_url`, `ws_url`, `bounded_int`. |
> | `lib/internal_url.lua` | The internal-URL rule (contract C3): scheme + host + port == `http://API_HOST:API_PORT`. Gates plain-http fetches and the `X-Ingest-Secret` header. |
> | `lib/outbound_policy.lua` | Destination policy (NANP, premium, non-US/CA area codes, international flag), the caller-ID rule (C1), the `default_outbound` decision, the meeting-room join decision. Pure functions. |
> | `default_outbound.lua` | Softphone -> PSTN: gate (customer_id, active customer, destination, caller ID, calls-per-minute and concurrency caps) then the carrier bridge. |
> | `conference_join.lua` | `*88<room>[*<pin>]`: room lookup per customer, PIN check, `conference` join. |
>
> **Build-a-Bot (2026-12-03, `docs/BUILD_A_BOT_ENGINE.md`)** — also `loadfile()`-loaded:
>
> | File | Purpose |
> |---|---|
> | `lib/bab.lua` | Pure decisions: gates (B1/B5), plan check (refuses unknown plan version / route kind), opening hours, on-call tiers, route result, outcome, result-file reader (empty environment), JSON encoder, envelope, B6 body. |
> | `lib/bab_call.lua` | One bot call: conversation segments (port of the reference `granite_converse.lua`: helper start, heartbeat, every deadline, keypad `0`), route execution (extension -> `verto.rtc/<ext>@customer_<id>...`; number -> sanitize + outbound policy + carrier bridge), failed-route returns (<= 2), fallback, goodbye, the B6 POST (curl config on stdin). |
> | `handlers/bot.lua` | Product `bot` (inbound). `inbound_router.lua` looks up `bab_fs_number` FIRST. |
> | `bab_test.lua` | `*268<bot_id>` from a softphone: the draft, same customer only. |
> | `bab_originate.lua` | `bgapi luarun bab_originate.lua <outbound_call_id>`: validation, dial string, answer, bot. |
> | `bab/` (Python) | The per-call helper (`run.py converse`), the entrypoint gate (`run.py gate`), the operator probe (`run.py probe`); tests in `bab/tests/`. |
>
> `lib/db_client.lua` gained `lookup_bab_number`, `lookup_bab_number_for_bot`,
> `lookup_bab_bot`, `lookup_bab_outbound_call`, `customer_may_present`.
> Specs: `tests/lua/spec/bab_spec.lua`, `bab_call_spec.lua`.
>
> `handlers/api_voice.lua` passes every TwiML text node / attribute through `lib/sanitize`
> before `session:execute`, a dial string or a channel variable; `<Dial callerId>` must be a
> number the customer owns, else the call's API number is presented. A peer-supplied
> Call-ID is reduced to a plain token before it is placed in a dial string (all scripts).
> `emergency.lua` honours `SANDBOX_BLOCK_911=true`. `inbound_router.lua` and
> `trunk_outbound.lua` set `sofia_session_timeout=1800` on the A-leg.
> Specs: `tests/lua/spec/{sanitize,internal_url,outbound_policy,remediation}_spec.lua`.

mod_lua adds the script directory as a package searcher, which breaks `require("redis")` because it tries to read `/usr/local/freeswitch/scripts/` as a file (it's a directory). All scripts use one of two workarounds:

1. **`loadfile()` pattern** (preferred, used by inbound_router.lua and newer scripts):
```lua
local function load_module(name)
    local path = "/usr/local/freeswitch/scripts/lib/" .. name .. ".lua"
    local func, err = loadfile(path)
    if not func then return nil end
    local ok, result = pcall(func)
    if not ok then return nil end
    return result
end
local db = load_module("db_client")
```

2. **Package path prepending** (used for luarocks-installed libraries like redis-lua):
```lua
package.path = "/usr/local/share/lua/5.3/?.lua;..." .. (package.path or "")
```

Every script that loads modules MUST prepend paths before any `require()` call.

---

## Complete Inbound Call Flow

```
SIP INVITE arrives at Kamailio (VM1)
  |
  v
Kamailio relays to FreeSWITCH internal profile (VM2, port 5080)
  |
  v
Dialplan public context matches destination_number pattern
  |-- Anti-fraud rules first (empty dest, URI injection, invalid chars, >20 digits)
  |-- trunk_outbound_from_kamailio: if X-Trunk-ID header present -> trunk_outbound.lua
  |-- inbound_handler: if destination matches ^(\+?1?\d{10,15})$ -> inbound_router.lua
  |
  v
inbound_router.lua (THIN DISPATCHER) executes:
  1. Extract call details (DID, caller ID, source IP)
  2. Preserve original caller ID from sip_from_user (before FS modifies it)
  3. Normalize DID to E.164 via lib/e164.lua (+1XXXXXXXXXX)
  4. DID lookup cascade (PostgreSQL only — the Redis route cache, fraud
     prefix check, and velocity limiting were REMOVED in RCF-V1; old code
     is in git history, re-adding needs a synchronous Redis client):
     a. RCF: PostgreSQL (rcf_numbers JOIN customers)
     b. API DID: PostgreSQL (api_dids JOIN customers)
     c. Trunk DID: PostgreSQL (trunk_dids JOIN sip_trunks JOIN customers)
     d. UCaaS extension: PostgreSQL (extensions.assigned_did)  ← restored
  5. If no match -> UNALLOCATED_NUMBER (SIP 404)
  6. Set channel variables: customer_id, product_type, traffic_grade, trunk_id
  7. Build a routing context (ctx) and dispatch to the matching handler:
     |
     |-- "rcf"   -> handlers/rcf.lua    (4-attempt SBC/carrier failover bridge)
     |-- "api"   -> handlers/api_voice.lua (TwiML engine; answer + execute)
     |-- "trunk" -> handlers/trunk.lua  (bridge to customer PBX via Kamailio)
     |-- "ucaas" -> handlers/ucaas.lua  (DID -> extension -> voicemail fallback)
```

The dispatcher loads each handler with the same `loadfile()` pattern as `lib/`
modules (rooted at `scripts/handlers/`); each handler returns a `function(ctx)`.

### RCF Bridge Details

```
inbound_router.lua (product_type == "rcf"):
  |
  1. Media: DEFAULT media mode (FS stays in RTP path as B2BUA). The RCF bridge
     dial strings do NOT set proxy_media — only the TRUNK path sets
     proxy_media=true (see ~:862). (Note: a long comment block ~:482-526 in
     the RCF path still discusses proxy_media, but no proxy_media var is set
     on the RCF dial string — the comment is stale.)
  2. Set ringback tone: %(2000,4000,440,480) on A-leg while B-leg rings
  3. Caller ID handling (FusionPBX-style via setVariable, not dial string):
     - outbound_caller_id_number = RCF DID (10-digit, for Bandwidth auth in From header)
     - effective_caller_id_number = original caller (if pass_caller_id=true) or RCF DID
     - sip_h_Diversion = RCF DID with reason=unconditional
     - sip_h_X-Original-CID = original caller (Kamailio builds P-Asserted-Identity from this)
     - sip_h_Remote-Party-ID = original caller (backup CID mechanism)
  4. Carrier is PINNED to "primary" (TC4 Dallas) at ~:455 regardless of the
     inbound trunk. X-Inbound-TC (set by Kamailio) is read but its
     trunk-affinity mapping to tc1/tc2 is present-but-commented — do not
     change until Bandwidth provisions all TCs for our IPs.
  5. 4-ATTEMPT SBC + carrier failover loop (~:707-763), NOT a simple 2-step:
        attempt 1: SBC_PROXY_IP          + X-Carrier=primary   (SBC-1, Dallas)
        attempt 2: SBC_PROXY_IP_FAILOVER + X-Carrier=primary   (SBC-2, Dallas)
        attempt 3: SBC_PROXY_IP          + X-Carrier=secondary (SBC-1, LA)
        attempt 4: SBC_PROXY_IP_FAILOVER + X-Carrier=secondary (SBC-2, LA)
     - Each attempt runs a CACHED TCP reachability pre-check (sbc_tcp_probe +
       is_sbc_reachable): opens a 1s TCP socket to the SBC:5060. If
       unreachable, the attempt is SKIPPED instantly instead of waiting for
       the SIP timeout. Results are cached process-wide via FreeSWITCH
       global variables (key sbc_health_<ip>, value up|down:<epoch>):
       reachable cached 30s, unreachable cached 10s, INFO log on state
       transitions. Fails open (with a WARNING log) if luasocket is
       unavailable; fail-open results are never cached.
     - Per-attempt dial string sets ignore_early_media=false, call_timeout,
       progress_timeout (env BRIDGE_PROGRESS_TIMEOUT, default 10 — bounds
       carrier PDD only; ringing then continues to call_timeout. NEVER use
       originate_timeout here: it caps time-to-ANSWER including ring time),
       X-Carrier, X-CID (sip_call_id for Homer A/B correlation),
       and RFC 4028 session timers (sip_session_timeout=1800, min=90).
     - Loop breaks on `originate_disposition == "SUCCESS"` (the real FS bridge-result variable; `bridge_result` is NOT a channel variable and must never be used). `carrier_used` is set per attempt, so breaking on success records the winning carrier.
     - Export RFC 4028 session timers to B-leg as well.
     - Uses EXTERNAL profile so Via/Contact/SDP get public IP.
  6. If all 4 attempts fail -> NORMAL_TEMPORARY_FAILURE (SIP 503)
     - lua_routed=true prevents dialplan from masking with 404
  |
  Special case: forward_to is a local extension (is_local_extension)
     -> Single bridge attempt as user/{ext}@{domain} (no SBC/carrier failover)
```

---

## Script Reference

### startup.lua

**Runs once at FreeSWITCH boot** (configured as mod_lua startup script).

Responsibilities:
1. Fix package.path and package.cpath for Lua 5.3
2. Read environment variables and set globals: `REDIS_HOST`, `REDIS_PORT`, `PG_HOST`, `PG_PORT`, `PG_DB`, `PG_USER`, `PG_PASS`, `PG_CONNSTRING`, `API_HOST`, `API_PORT`, `TEST_MODE`, `LOG_LEVEL`
3. Build PostgreSQL connection string: `PG_CONNSTRING`
4. Run non-blocking connectivity tests (Redis PING, PostgreSQL SELECT 1)
5. Log configuration summary

**These globals are available to all subsequent Lua script invocations** within the same mod_lua instance. The `PG_CONNSTRING` global is consumed by db_client.lua.

### inbound_router.lua

**Called per inbound call** from the `inbound_handler` dialplan extension.

See "Complete Inbound Call Flow" above for full details.

Key state: Redis code is fully REMOVED (RCF-V1 -- redis-lua threading issues; old code in git history). Only db_client is loaded.

**RCF carrier/failover:** Carrier is pinned to `primary` (TC4 Dallas).
The RCF PSTN bridge is a 4-attempt loop over `SBC_PROXY_IP` and
`SBC_PROXY_IP_FAILOVER` × primary/secondary carrier, each guarded by a cached
1-second TCP reachability pre-check (`is_sbc_reachable` — 30s up / 10s down
cache via FS global variables). See "RCF Bridge Details" above. RCF uses
DEFAULT media — it does NOT set `proxy_media`.

**183 SDP note:** Kamailio now PASSES THROUGH carrier 183 SDP for PSTN early
media (it no longer strips the 183 body). Any script comment implying the 183
body is stripped is obsolete.

**Database tables queried:**
- `rcf_numbers` JOIN `customers` -- RCF DID lookup
- `api_dids` JOIN `customers` -- API DID lookup
- `trunk_dids` JOIN `sip_trunks` JOIN `customers` -- Trunk DID lookup

**Channel variables set for CDR:**
`customer_id`, `product_type`, `traffic_grade`, `trunk_id`, `carrier_used`, `forward_to`, `direction`, `call_start_time`, `hangup_cause`, `blocked_reason`, `fraud_score`, `lua_routed`

### trunk_outbound.lua

**Called per outbound trunk call** from the `trunk_outbound_from_kamailio` or `trunk_outbound` dialplan extensions.

Call flow:
1. Read trunk_id from channel variable (set by Kamailio's X-Trunk-ID header) or fall back to DB lookup by source IP (`trunk_auth_ips` table)
2. Validate destination (normalize to E.164)
3. Validate caller DID belongs to this trunk (`trunk_dids` table). If caller's From number isn't in trunk_dids, look up any DID for this trunk as fallback. Reject if no valid DID found.
4. [If Redis available] Check high-risk prefix fraud database
5. [If Redis available] CPS check with tier support via redis_cps.check_cps_with_tier()
6. [If Redis available] Acquire channel (concurrent call limit via Redis sorted set)
7. [If Redis available] Velocity check (CPM/daily limits)
8. Set caller ID: outbound_caller_id = trunk DID (carrier auth), effective_caller_id = PBX original
9. Bridge via `sofia/external/dest@sbc_proxy_ip:5060` with X-Carrier=primary
10. Failover with X-Carrier=secondary if primary fails
11. Set `api_hangup_hook=lua channel_release.lua` for channel cleanup

### api_outbound.lua — DELETED (Phase 9 remediation)

The tier-aware `api_outbound.lua` (454 lines) was **deleted**: it was DEAD code.
Its only references were the `outbound_api` and `api_product_type` extensions in
`public.xml`, and those extensions were **never entered** — the live API-outbound
path does NOT pass through the public dialplan via an extension. Both dead
extensions were removed alongside the script. The live handler is `outbound_api.lua`
(below). `grep -rn api_outbound docker/` now returns clean.

### outbound_api.lua

**LIVE — ESL-originate outbound API handler.** This is the ONLY outbound-API
path. `docker/api/src/services/esl_client.py` originates the call as
`originate {outbound_api=true,destination_number=...,webhook_url=...}loopback/<dest>/default
&lua(outbound_api.lua)` — i.e. `outbound_api.lua` is applied **directly to the
originated A-leg as a dialplan application** (the `&lua(...)` originate form), NOT
matched by a `public.xml` extension. Simpler than the deleted api_outbound.lua: no
tier-aware CPS.

Loads its local modules (`redis_client`, `db_client`, `e164`) via the proven
`load_module()`/`loadfile()` pattern (NOT `require()` — gotcha #10), `redis_client`
fail-open. Normalizes the destination via `lib/e164.normalize_destination` (the
former inline copy was reconciled to the shared lib; the only prior divergence —
the `011` international-prefix → "+" branch — is now aligned).

Call flow:
1. Read customer_id, destination, webhook_url, callback_url from channel variables (set by ESL originate)
2. Normalize destination to E.164 via `lib/e164`
3. [If Redis] fraud prefix check (fail-open)
4. [If Redis] velocity check (fail-open)
5. If webhook_url set: hand off to `handlers/api_voice.lua` (TwiML engine)
6. If no webhook: bridge via `sofia/external/dest@sbc_proxy_ip:5060` with X-Carrier=primary
7. Failover with X-Carrier=secondary

### handlers/api_voice.lua  (was voice_webhook.lua)

**TwiML-compatible XML execution engine** for the API Calling / IVR products.
Renamed from `voice_webhook.lua` in Phase 2; hardened in Phase 3; media plane
(record/stream) added in Phase 6.

Supports these verbs: Say, Play, Gather, Dial, Hangup, Pause, Redirect, Reject,
**Record, Stream, Connect** (Phase 6), **Conference, Enqueue, Leave** (Phase 7).
`<Dial>` accepts `<Number>`, **`<Sip>`, `<Client>`, `<Conference>`, `<Queue>`**
children (Phase 7).

**Phase 7 — `<Conference>`** (Twilio nests it in `<Dial>`; a top-level
`<Conference>` is also accepted). Joins the **existing** `mod_conference` (not a
new module) room **`conf_<customer_id>_<sanitized name>`** — lowercase, every
non-alnum char → `_`. This `conf_` namespace is the SHARED CONTRACT the API's
`conference.py` relies on so its ESL control (`conference <room> list|mute|kick`)
and tenant-scoped listing work on programmatically-created rooms. Joins via
`session:execute("conference", "conf_<cid>_<name>@<profile>+flags{...}")` using
the `default` audio profile (or the `video` profile when a `video` attribute is
set). Attribute map: `muted`→`+flags{mute}`; `startConferenceOnEnter=false`→
`wait-mod`; `endConferenceOnExit=true`→`endconf|moderator`; `beep`
(`true|false|onEnter|onExit`)→`conference_enter_sound`/`conference_exit_sound`
channel vars; `waitUrl`(+`waitMethod`)→`conference_moh_sound` (a real audio URL is
streamed by mod_shout, else `silence_stream://-1`); `maxParticipants`→
`conference_max_members`; `record`→`conference_auto_record=<spool wav>` then notify
the ingest with `kind="conference"` (`lib/rec_notify.lua`). The conference app
blocks until the member leaves; on teardown it sets `RecordingUrl`/`RecordingSid`.

**Phase 7 — `<Dial><Sip>` / `<Dial><Client>`:**
- `<Sip>sip:user@host</Sip>` → `{...session-timers,sip_h_X-CID}sofia/external/<uri>`
  (carrier-facing profile), or `sofia/internal/<uri>` when the URI host is our own
  platform domain. A bare `user@host` is prefixed with `sip:`. Optional
  `username`/`password` attributes add `sip_auth_username`/`sip_auth_password`.
- `<Client>identity</Client>` → `verto.rtc/<id>@customer_<cid>.<domain>`
  (the softphone's mod_verto endpoint; no `user/` leg — mirrors `handlers/ucaas.lua`).
- Multiple `<Number>`/`<Sip>`/`<Client>` children ring **sequentially** (joined by
  `|`: numbers first, then Sip/Client in document order). Simring (`,`) is a
  one-character change but not enabled by default.

**Phase 7 — `<Enqueue>` / `<Leave>` / `<Dial><Queue>` (mod_fifo call queues):**
uses **mod_fifo** (already built into the image; chosen over the also-built-but-
heavier `mod_callcenter`). Queues are dynamic and tenant-scoped
**`fifo_<customer_id>_<name>`**. `<Enqueue>name` runs `fifo <q> in undef <moh>`
(caller side; `waitUrl` is hold music, else silence) and BLOCKS until an agent
dequeues or the caller hangs up; an `action` URL then receives
`QueueResult`/`QueueSid`/`QueueTime`. `<Dial><Queue>name` runs `fifo <q> out
nowait` (agent side) to bridge the longest-waiting caller.
**Documented limitation:** mod_fifo's `in` app blocks, so Twilio's waitUrl-driven
TwiML and a mid-wait `<Leave>` cannot run during the wait. `<Leave>` reached as a
top-level verb simply ends the current document; it cannot interrupt an in-progress
`<Enqueue>`. A non-blocking queue (mod_callcenter wait-loop) or a DTMF abort key
would be required for full `<Leave>`/waitUrl parity.

**Phase 7 — TTS (`<Say>`):** the default engine is **Piper** (neural, offline, MIT)
via `mod_tts_commandline` (`TTS_ENGINE=tts_commandline`); `flite` is the fallback
engine (`TTS_ENGINE=flite`). The engine is PLUGGABLE via `TTS_ENGINE`: the speak app
is invoked as `<engine>|<voice>|<text>`, so the engine swaps with no code change.
For non-flite engines (Piper) the requested `voice` is passed through and the
`scripts/bin/piper_tts.sh` wrapper maps it to a model (one shipped:
`en_US-lessac-medium`; unknown/`slt`→default); for flite, `voice`/`language` map to
flite voices (man→rms, woman/alice→slt, vendor names guessed by gender, else
`TTS_DEFAULT_VOICE`). `<Say>` strips SSML/`<speak>` markup so tags are never read
literally (NOT a full SSML engine — `<break>`→comma pause, all other tags dropped).
The default is set in three agreeing places: this handler's `os.getenv("TTS_ENGINE")
or "tts_commandline"`, `entrypoint.sh`'s export, and the `$${tts_engine}` global.
Piper renders 22050 Hz WAVs; FS resamples to the call rate. mod_tts_commandline
shell-quotes `${text}` so there is no injection from customer text. See the Decision
Log + docker/freeswitch/CLAUDE.md "Piper neural TTS".

**Phase 6 — `<Record>` (standalone recording):** uses CORE FreeSWITCH (no extra
module) — the `record` app. Writes a WAV to the tenant-scoped shared spool
`/media/spool/recordings/customer_<id>/<uuid>.wav` (dir env-overridable via
`RECORDINGS_DIR`). Honors `maxLength`, `timeout` (silence auto-stop), `finishOnKey`,
`playBeep` (default true), `action` (+`method`), `recordingStatusCallback`. On
completion it POSTs `{recording_uuid, customer_id, call_uuid, spool_path,
duration_ms, kind}` to the API `POST /v1/recordings/ingest` via `lib/rec_notify.lua`
(injection-safe system curl, fail-open; the response's `recording_url`/`storage_key`
becomes the `RecordingUrl` surfaced in the status/action callbacks; falls back to the
spool path). `RecordingUrl`/`RecordingSid` are also stashed as channel vars.

**Phase 6 — `<Dial record="...">`:** records the bridged call via
`record_session`/`stop_record_session` (mixed A+B; `*-dual` → `RECORD_STEREO=true`)
to the same spool, notifies the ingest with `kind="call"`, and includes
`RecordingUrl` in the Dial `action` POST. Any value except ``/`false`/`do-not-record`
enables recording (this resolves the Phase 3 "record lie" warning).

**Phase 6 — `<Stream>` / `<Connect><Stream>`:** forks call audio to a `ws/wss` URL
via **mod_audio_stream** (`uuid_audio_stream <uuid> start <url> mono 8000`). A
top-level `<Stream>` is a one-way fork that does NOT block (Twilio `<Start><Stream>`
semantics) and continues to the next verb; `<Connect><Stream url=.../>` is
bidirectional and OWNS the call until hangup, then tears the fork down. Guarded:
if mod_audio_stream is not loaded the verb logs a clear "audio streaming module not
available" WARNING (never a silent no-op). Sample rate env-overridable via
`STREAM_SAMPLE_RATE` (default `8000`).

Flow:
1. Build payload from session variables (caller, destination, customer_id, direction)
2. **Signed HTTP POST** to the customer's voice_url with call details. Every
   request carries an `X-Revup-Signature: sha256=<hmac>` header computed by
   `lib/hmac_sha256.lua` over the URL + sorted params, keyed by the per-customer
   `customers.webhook_signing_secret`. KAT-verified byte-identical to the
   Python verifier. HTTPS is enforced (set `WEBHOOK_ALLOW_HTTP=true` to permit
   `http://` in dev).
3. **Parse the XML response with `lib/xml.lua`** — a real pure-Lua parser that
   decodes entities, handles escaped quotes/CDATA and arbitrary nesting, and
   rejects malformed input loudly (replaces the old fragile/ReDoS-prone regex
   parser).
4. Execute verbs sequentially (Say/Play/Gather/Dial/Hangup/Pause/Redirect/Reject;
   Gather/Redirect may recurse up to depth 10).
5. POST to the status_callback URL when the call ends.

**Transport:** system `curl` via `io.popen` with injection-safe single-quote
shell quoting (mod_curl cannot set the custom signature header). Env-tunable:
`WEBHOOK_HTTP_TIMEOUT` (default 5s), `WEBHOOK_MAX_ATTEMPTS` (3), `WEBHOOK_BACKOFF_MS`
(200, doubles per retry), `WEBHOOK_ALLOW_HTTP` (dev only).

### handlers/rcf.lua

The `product_type == "rcf"` branch extracted from the old monolithic router.
Owns the RCF PSTN bridge: caller-ID/Diversion/PAI setup, ringback, and the
**4-attempt SBC + carrier failover loop** with the cached TCP reachability
pre-check. See "RCF Bridge Details" above (that logic now lives here). Uses
lib/dialstring, lib/caller_id, lib/session_timer, lib/sbc.

### handlers/trunk.lua

The `product_type == "trunk"` inbound branch — bridges an inbound trunk DID to
the customer PBX endpoints (`trunk_auth_ips`). (Outbound trunk origination stays
in `trunk_outbound.lua`.)

### handlers/ucaas.lua

The `product_type == "ucaas"` branch: an inbound DID that resolves only to a
UCaaS extension (`extensions.assigned_did`) bridges to that extension via
`verto.rtc/<ext>@customer_<id>...` (the softphone's mod_verto endpoint; no `user/`
leg) on the customer-scoped domain. Bridge success is decided by
`originate_disposition == "SUCCESS"` (the real FS var — `bridge_result` is NOT a
channel var; using it would drop answered calls to voicemail). Media: default media mode — `proxy_media` is NOT set (the A-leg is carrier RTP, the B-leg a WebRTC softphone: FreeSWITCH must terminate SRTP and transcode, and the no-answer fallback must be able to answer and record on the A-leg). Ring-plan leg targets are validated by `lib/sanitize` + `lib/outbound_policy` before they enter a dial string (digits only; PSTN legs follow the destination policy). On failure/no-answer
it records a voicemail (tones + `record` app) to
`/var/lib/freeswitch/voicemail/<domain>/<ext>/` — which entrypoint.sh symlinks
onto `/media/spool/voicemail` (shared storage). It then POSTs deposit metadata
(extension, customer_id, caller, duration, spool storage_path) to the API
`POST /v1/voicemail/ingest` via `lib/vm_notify.lua` — fire-and-forget, fail-open,
and skipped cleanly when `API_HOST` is unset (e.g. the Lua unit harness).

### lookup_user_did.lua

Standalone dialplan form of the caller-ID rule (contract C1); `default_outbound.lua` applies the same rule through the same library call (`lib/outbound_policy.caller_id_for_session`).

Identity comes from the DIRECTORY: `customer_id` + the extension (`effective_caller_id_number`, else the `verto_user` login). The client-supplied `caller_id_number` is never read. The DID is `extensions.assigned_did` for that customer + extension (`db.lookup_did_for_extension(ext, customer_id)`); when the database cannot be asked, the directory's `outbound_caller_id_number` is used. No number -> `CALL_REJECTED`. There is NO default number.

### xml_handler.lua — DELETED

Removed in Phase 2 (was an unused dynamic-dialplan generator; the static
`public.xml` is the only routing path). `grep` confirms no references remain.

### channel_release.lua

**Hangup hook** for trunk calls. Called via `api_hangup_hook` channel variable.

Reads `trunk_id` and `uuid` from session/event, calls `redis.release_channel()` to remove the call UUID from the trunk's Redis sorted set (releasing the concurrent channel slot).

Tries multiple sources for variables: session -> argv -> event headers.

---

## Library Reference

### lib/db_client.lua

PostgreSQL client with connection pooling.

**Connection Management:**
- Single persistent connection per mod_lua thread (module-level `conn` variable)
- 5-minute idle timeout (`CONN_IDLE_TIMEOUT=300`)
- Reconnects on failure (tests with `SELECT 1` before reuse)
- Uses `PG_CONNSTRING` global from startup.lua
- Direct `package.loadlib()` for luasql.postgres (bypasses mod_lua path issues)

**SQL Injection Protection:**
- `escape_string()` -- doubles quotes, escapes backslashes, removes null bytes
- `sql_string()` -- wraps in quotes
- `sql_number()` -- validates as number
- `validate_did()` -- strips non-digit except +, validates 10-15 digits
- `validate_ip()` -- validates IPv4 octets 0-255

**Query Functions:**

| Function | Table(s) | Returns |
|---|---|---|
| `lookup_rcf(did)` | rcf_numbers JOIN customers | forward_to, customer_id, pass_caller_id, ring_timeout, traffic_grade, cpm_limit, daily_limit |
| `lookup_api_did(did)` | api_dids JOIN customers | voice_url, fallback_url, customer_id, traffic_grade, cpm_limit, daily_limit |
| `lookup_trunk_did(did)` | trunk_dids JOIN sip_trunks JOIN customers | trunk_id, customer_id, max_channels, traffic_grade |
| `lookup_trunk_by_ip(ip)` | trunk_auth_ips JOIN sip_trunks JOIN customers | trunk_id, customer_id, max_channels, cps_limit, traffic_grade |
| `get_trunk_endpoint_ips(trunk_id)` | trunk_auth_ips | Array of IP strings (for inbound trunk routing to customer PBX) |
| `lookup_customer(customer_id)` | customers | id, name, status, traffic_grade, cpm_limit, daily_limit, balance |
| `get_customer_tier(customer_id, tier_type)` | customers JOIN cps_tiers | tier_id, tier_name, cps_limit, monthly_fee, per_call_fee, features |
| `get_available_tiers(tier_type)` | cps_tiers | Array of tier objects sorted by sort_order |
| `lookup_extension_did(did)` | extensions | extension, customer_id, display_name |
| `lookup_did_for_extension(ext, customer_id)` | extensions JOIN customers | `(row{assigned_did}, answered)` — keyed on customer + extension; both required |
| `customer_owns_number(customer_id, did)` | rcf_numbers, api_dids, trunk_dids, extensions | `(owned, answered)` — `<Dial callerId>` ownership |
| `lookup_conference_room(customer_id, room)` | conferences | `(row{pin, moderator_pin, status,...}, answered)` |
| `insert_cdr(cdr)` | cdrs | boolean success |

All queries filter on `enabled=true` / `status='active'`.

### lib/redis_client.lua

Redis client with connection pooling and atomic operations.

**IMPORTANT: Disabled in inbound_router.lua for RCF-V1** due to redis-lua connection pooling issues in mod_lua's threading model. Still used by trunk_outbound.lua and outbound_api.lua (which may also hit the same issues), both loading it fail-open via `loadfile()`.

**Connection Management:**
- Single persistent connection per mod_lua thread
- PING health check every 30 seconds
- 3 retry attempts on connection failure with 100ms delay
- Defaults to 127.0.0.1:6379 (host networking)

**Key Functions:**

| Function | Redis Keys | Purpose |
|---|---|---|
| `velocity_check(customer_id, cpm, cph, daily, cost)` | `vel:{id}:cpm`, `spend:{id}:{date}` | Atomic CPM + daily spend check via Lua script. Returns (bool, reason, count). |
| `check_prefix(destination)` | `hrp:{prefix}` | Longest-match prefix lookup for fraud detection. Returns (is_risky, level, prefix). |
| `get_rcf_cache(did)` | `rcf:{did}` hash | Returns cached RCF routing data or nil. |
| `set_rcf_cache(did, ...)` | `rcf:{did}` hash | Caches RCF data with TTL (default 300s). Fields: forward_to, customer_id, pass_caller_id, traffic_grade, ring_timeout. |
| `acquire_channel(trunk_id, max, uuid)` | `trunk:{id}:calls` set | Atomic channel acquisition. Returns (bool, current, max). 2hr TTL. |
| `release_channel(trunk_id, uuid)` | `trunk:{id}:calls` set | Removes call from set. Returns remaining count. |
| `cps_check(id, limit, prefix)` | `cps:{prefix}:{id}` sorted set | Sliding window CPS check. 1-second window, 2s key expiry. |
| `health_check()` | -- | PING/PONG test. Returns (bool, status). |

**Fail-open policy:** All Redis operations fail open -- if Redis is unreachable, calls proceed without rate limiting.

### lib/redis_cps.lua

Tier-aware CPS (Calls Per Second) limiting.

**Tier Definitions:**

| Product | Tier | CPS Limit |
|---|---|---|
| Trunk | free | 5 |
| Trunk | paid | 10 |
| API | starter | 25 |
| API | professional | 50 |
| API | enterprise | 100 |
| API | unlimited | 9999 |

Trunk max CPS hard cap: 10. Must upgrade to API for higher.

**Key Functions:**

| Function | Purpose |
|---|---|
| `get_account_limits(account_id, type)` | Reads `account:{id}:limits` hash from Redis. Returns defaults if not found. |
| `set_account_limits(account_id, tier, cps, type)` | Provisions tier info in Redis (for admin use). |
| `cps_check(id, limit, prefix)` | Sliding window CPS check (same as redis_client but with call_id uniqueness). |
| `check_cps_with_tier(account_id, type)` | Main entry point. Gets tier limits, performs CPS check, returns result with upgrade_message if denied. |
| `should_upgrade_to_api(account_id)` | Returns true if trunk customer is at max CPS (10). |
| `get_current_cps(account_id, type)` | Monitoring: returns current CPS count without incrementing. |
| `record_call(account_id, type)` | Records a call for CPS tracking without checking limits. |

**Has its own Redis connection** (separate from redis_client.lua). Both maintain independent connection state.

### Phase 2/3/4 shared libraries (loaded via `loadfile()`)

| Module | Purpose |
|---|---|
| `lib/e164.lua` | Single source of truth for E.164 normalization (`normalize_did`, `to_10digit`). Replaced the inline copies duplicated across the old monolith. |
| `lib/caller_id.lua` | FusionPBX-style caller-ID/Diversion/PAI/Remote-Party-ID setup for outbound bridges. |
| `lib/dialstring.lua` | Builds the `sofia/external/<dest>@<sbc>:5060` dial strings + `{...}` channel-var prefixes (session timers, SOA, X-Carrier). |
| `lib/session_timer.lua` | RFC 4028 session-timer channel vars (`sip_session_timeout=1800`, `min=90`), exported to the B-leg. |
| `lib/sbc.lua` | Cached TCP reachability pre-check (`sbc_tcp_probe`/`is_sbc_reachable`, 30s up / 10s down cache via FS globals) + the SBC/carrier failover attempt ordering. Fails open (WARNING) if luasocket is unavailable. |
| `lib/xml.lua` | **Real pure-Lua XML parser** for the TwiML engine (Phase 3). Decodes entities, escaped quotes, CDATA, arbitrary nesting; rejects malformed loudly. Replaced the regex parser (closed the ReDoS risk). |
| `lib/hmac_sha256.lua` | Pure-Lua HMAC-SHA256 for webhook signing (`X-Revup-Signature`). KAT byte-identical to the API's Python verifier. |
| `lib/vm_notify.lua` | **Uploads** the voicemail FILE (multipart `-F file=@<path>`) + metadata fields to the API `POST /v1/voicemail/ingest` (system curl via io.popen, injection-safe `shq()` quoting on every token, fail-open). Sends `X-Ingest-Secret: $INGEST_SHARED_SECRET` (SEC-2) when set. Posts the FILE — not just a path — because in prod FS (Media VM) and the API (Services VM) share no volume (PROD-2); `storage_path` is still sent for shared-volume reconciliation in dev. Skipped when `API_HOST` is unset. Env: `VM_NOTIFY_TIMEOUT` (default 5s), `INGEST_SHARED_SECRET`. |
| `lib/rec_notify.lua` | **Phase 6.** **Uploads** the recording FILE (multipart `-F file=@<path>`) + metadata fields `{recording_uuid, customer_id, call_uuid, spool_path, duration_ms, kind}` to the API `POST /v1/recordings/ingest` (system curl via io.popen, injection-safe `shq()` quoting, fail-open). Sends `X-Ingest-Secret: $INGEST_SHARED_SECRET` (SEC-2) when set. Posts the FILE — not just a path — for cross-VM prod (PROD-2); `spool_path` still sent for dev reconciliation. Reads the JSON response to return the API's `recording_url`/`storage_key` (the serve URL surfaced in callbacks). Skipped when `API_HOST` unset; clean no-op on Docker Desktop where FS→API is unreachable. Env: `REC_NOTIFY_TIMEOUT` (default 5s), `INGEST_SHARED_SECRET`. |

---

## Database Schema Dependencies

The Lua scripts assume these PostgreSQL tables exist:

```
customers         (id, name, status, traffic_grade, cpm_limit, daily_limit, balance, trunk_tier_id, api_tier_id)
rcf_numbers       (did, forward_to, customer_id, pass_caller_id, ring_timeout, enabled)
api_dids          (did, voice_url, fallback_url, customer_id, enabled)
trunk_dids        (did, trunk_id)
sip_trunks        (id, customer_id, max_channels, cps_limit, enabled)
trunk_auth_ips    (trunk_id, ip_address, description)
extensions        (extension, customer_id, display_name, assigned_did, status)
cps_tiers         (id, name, tier_type, cps_limit, monthly_fee, per_call_fee, description, features, is_active, sort_order)
cdrs              (uuid, customer_id, product_type, trunk_id, direction, caller_id, destination, start_time, end_time, duration_ms, hangup_cause, carrier_used, traffic_grade)
```

---

## Carrier Routing Summary

| Product Type | X-Carrier Header | Bandwidth Endpoint | Failover |
|---|---|---|---|
| RCF | primary | Dallas 67.231.2.12 | secondary (LA 216.82.238.134) |
| API Calling | primary | Dallas 67.231.2.12 | secondary (LA 216.82.238.134) |
| Trunk | primary | Dallas 67.231.2.12 | secondary (LA 216.82.238.134) |

All outbound bridges: `sofia/external/{dest}@{sbc_proxy_ip}:5060` with `sip_h_X-Carrier={carrier}`. Kamailio reads X-Carrier in `route[TO_CARRIER]` to set `$rd` / `$du`.

---

## Error Handling Patterns

1. **All external calls wrapped in pcall()** -- Redis, PostgreSQL, session operations
2. **Fail-open for rate limiting** -- If Redis unreachable, calls proceed without limits
3. **Fail-closed for DID lookup** -- If DB unreachable, call gets UNALLOCATED_NUMBER
4. **lua_routed=true** -- Set when Lua finds the DID. Prevents dialplan fallback from returning 404 when the bridge fails (should be 503 instead)
5. **continue_on_fail=true** -- Allows failover bridge after primary fails
6. **hangup_after_bridge=true** -- Clean teardown when bridge ends
