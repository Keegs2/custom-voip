# FreeSWITCH Lua call logic

Every routing decision the platform makes on a call: number lookup, product dispatch, on-net delivery, carrier selection and failover, voicemail, IVR, and the channel variables that become the CDR.

## Start here

**What it does**

- The XML dialplan hands each call to one script: `inbound_router.lua` (calls to our numbers) or `trunk_outbound.lua` (calls from a customer PBX).
- `inbound_router.lua` looks the number up in the zone-local PostgreSQL replica, in the order rcf → api → trunk → voicemail → ivr, and runs that product's terminator.
- A forward to another platform number is delivered internally (on-net), with no carrier leg.
- A forward to the PSTN builds an ordered attempt list from the `carrier_trunks` table and tries each trunk until one answers.
- Plain channel variables set here are the CDR: `mod_json_cdr` posts all of them and the API ingest reads the ones it knows.
- No script writes to the database. No Redis on the inbound path.

**Key files**

| Path | What it is |
|---|---|
| `docker/freeswitch/scripts/inbound_router.lua` | Calls to platform numbers. Lookup, terminators, on-net chain, RCF egress loop, IVR glue. |
| `docker/freeswitch/scripts/trunk_outbound.lua` | Calls from a customer SIP trunk to the PSTN. |
| `docker/freeswitch/scripts/lib/db_client.lua` | Every SQL statement FreeSWITCH runs. |
| `docker/freeswitch/scripts/lib/term_trunks.lua` | `carrier_trunks` list: fetch, 60 s cache, class filter, attempt builder, dial string. |
| `docker/freeswitch/scripts/lib/number_utils.lua` | The one phone-number normalizer and the toll-free classifier. |
| `docker/freeswitch/scripts/lib/vm_box.lua`, `vm_deposit.lua`, `vm_replica.lua`, `vm_spool.lua` | Encrypted voicemail deposit. |
| `docker/freeswitch/scripts/lib/ivr_engine.lua`, `ivr_prompts.lua`, `media_leg.lua`, `schedule.lua`, `rules.lua` | Visual IVR. |
| `docker/freeswitch/scripts/startup.lua` | Runs once at FreeSWITCH start: connectivity log lines, voicemail tmpfs sweep. |
| `docker/freeswitch/scripts/sounds/vm/`, `sounds/ivr/` | System prompts, 8 kHz mono PCM16 WAV. |
| `tests/lua/*_harness.lua` | Harnesses that drive the real scripts under a fake FreeSWITCH. |
| Retired, code kept | `api_outbound.lua`, `outbound_api.lua`, `voice_webhook.lua` (API Calling). |

**Commands** (from the repo root)

| Task | Command |
|---|---|
| Run one harness | `lua tests/lua/onnet_router_harness.lua` |
| Run them all | `for f in tests/lua/*_harness.lua; do lua "$f" || break; done` |
| Harness for the thing you touched | RCF / on-net / egress loop: `onnet_router_harness.lua`. `lib/term_trunks.lua`: `term_trunks_harness.lua`. `lib/db_client.lua`: `db_client_harness.lua`. Trunk outbound: `trunk_outbound_cdr_harness.lua`. Voicemail: `voicemail_harness.lua`. IVR: `ivr_engine_harness.lua`, `ivr_schedule_rules_harness.lua`. |
| Prove the RCF egress is byte-identical after a refactor | `BASELINE_REF=<commit before your change> lua tests/lua/ivr_egress_identity_harness.lua` (without `BASELINE_REF` it prints SKIPPED) |
| Toll-free NPA set in step with Kamailio | `python3 -m pytest tests/test_classify_destination.py -q` |
| Deploy a script change | `cd /opt/revup && sudo git pull` on each media VM. The next call runs the new file. No restart, no `reloadxml`. |
| See the cached trunk list on a node | `fs_cli -x "global_getvar term_trunks2_east"` (zone name = `FS_ZONE`) |
| See the SBC pre-check cache | `fs_cli -x "global_getvar sbc_health_10.142.0.250"` |
| Voicemail spool self-test | `fs_cli -x "lua lib/vm_spool.lua selftest"` |

`fs_cli` wrapper: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "<command>"'`. CI runs every harness under Lua 5.3, the version mod_lua is built against (`docs/agents/TESTING.md`).

**Rules**

| Rule | Why |
|---|---|
| A pushed script is live on the next call of every node that pulls it. | Scripts are bind-mounted. Run the harness before the push, and keep new behaviour behind a flag that defaults off. |
| Load local modules with `loadfile()` (`load_module()`), never `require()`. | mod_lua puts the bare script directory in `package.path`; `require` tries to read the directory as a file and raises. |
| No Redis in `inbound_router.lua`. | redis-lua misbehaved under mod_lua threading and caused intermittent call failures. The code was deleted, not disabled. |
| CDR facts for a carrier B-leg go in the per-leg `[cdr_*]` block of the dial string. Never `export` or `set` them. | `export` also writes the variable on the A-leg; every A row would flip to `direction=outbound` and double-bill. |
| The loop breaks on `originate_disposition == "SUCCESS"`. | That is the real FreeSWITCH result variable. `bridge_result` is not a channel variable. |
| Use `progress_timeout` to bound a carrier attempt, never `originate_timeout`. | `originate_timeout` caps time to answer including ringing, and cancels forwards that are still ringing. |
| FreeSWITCH owns carrier failover on table-driven calls. | Kamailio disables its own flip when it sees a valid `X-Carrier-IP`. Two owners would double-dial the PSTN. |
| A phone that was reached is never re-dialed (`far_end_final()`). | Before 2026-10-25 a busy or unanswered phone was rung up to 8 times, and the 503 invited the originating carrier to retry. |
| 8YY destinations fail closed. Never route them to an `ld` trunk. | Toll-free termination is a separate carrier arrangement; a missing route must be `NO_ROUTE_DESTINATION`. |
| Set `lua_routed=true` once the number is known to be ours, and hang up with the real cause. | The dialplan's fallback after the script would otherwise answer for us. |
| Set `rtp_timer_name` / `jitterbuffer_msec` only on a leg FreeSWITCH terminates, before `answer`. | The profiles have no RTP timer by design (`docker/freeswitch/CLAUDE.md` Key Gotchas 13). |
| Never build a shell command or a FreeSWITCH app argument from SIP data or customer text. | The A-leg uuid is the inbound Call-ID. FreeSWITCH expands `${…}` in app arguments. |
| Never rename `stir_outcome`, `fs_node`, the `cdr_*` set, the `ivr_*` set or `term_premium_fallback`. | They are a contract with `docker/api/src/routers/cdrs.py`. |

**Read next**

| Task | Read |
|---|---|
| Follow one call type through the code | [Call path through the Lua](#call-path-through-the-lua) |
| Add a product terminator | [Add a product](#add-a-product), then `docker/postgres/CLAUDE.md` (the `number_routing` arm) and `docker/api/src/CLAUDE.md` (customer numbers checklist) |
| Change the carrier attempt order | It is data, not code: `carrier_trunks` priorities (`docs/agents/TELEPHONY.md`). Code path: [RCF Bridge Details](#rcf-bridge-details), [lib/term_trunks.lua](#libterm_trunkslua) |
| Add a CDR variable | [CDR variables and the ingest contract](#cdr-variables-and-the-ingest-contract) |
| Change caller ID on the forwarded leg | [RCF Bridge Details](#rcf-bridge-details), [RCF From pass-through](#rcf-from-pass-through) |
| Touch voicemail | [Encrypted voicemail](#encrypted-voicemail), `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` |
| Touch the IVR | [Visual IVR](#visual-ivr), `docs/IVR_INTERFACES.md` |
| Add an SQL lookup | [lib/db_client.lua](#libdb_clientlua) |
| Dialplan entry points, `json_cdr`, profiles | `docker/freeswitch/conf/CLAUDE.md` |
| Image, env defaults, mounts | `docker/freeswitch/CLAUDE.md` |
| What Kamailio does with `X-Carrier-IP`, STIR, session timers | `docker/kamailio/CLAUDE.md`, `docs/agents/TELEPHONY.md` |

## Call path through the Lua

Dialplan entry points are in `docker/freeswitch/conf/dialplan/public.xml`. Every function named below is in `inbound_router.lua` unless a file is given.

| Call type | Dialplan extension → script | Functions, in order | Where the CDR variables are set |
|---|---|---|---|
| Any call to a platform number (common start) | `inbound_handler` → `inbound_router.lua` | top level: `fs_node`/`fs_zone` → inbound carrier attribution → `sofia_session_timeout=1800` → `normalize_did` → STEP 1 `lookup_rcf` → `lookup_api_did` → `lookup_trunk_did` → `lookup_voicemail_did` → `lookup_ivr_did` → STEP 2 | Dialplan: `direction`, `call_start_time`, `sip_source_ip`. Top level: `fs_node`, `fs_zone`, `inbound_carrier`, `inbound_carrier_pop`. After STEP 1: `customer_id`, `product_type`, `traffic_grade`, `trunk_id`. Before dispatch: `origin_customer_id`. |
| RCF number → PSTN | same | `run_onnet_chain` (no on-net hit) → `dispatch_terminal` → `terminate_rcf` → class filter → `apply_traffic_pattern` → `build_attempts` → per attempt: `is_sbc_reachable`, `cdr_b_leg_block`, `stir_outcome_reset`, bridge, `stir_outcome_capture`, `far_end_final` | `dispatch_terminal`: `customer_id`, `product_type`, `terminating_customer_id`, `on_net=false`, `on_net_hops`. `terminate_rcf`: `forward_to`, `term_trunks_source`, `carrier_used` (per attempt), `term_premium_fallback`, `term_class_blocked`, `stir_*`, `rcf_from_passthrough`, `lua_routed`. B-leg: the `[cdr_*]` block. |
| RCF number → another platform number (on-net) | same | `run_onnet_chain`: `db.resolve_destination` per hop, loop and hop checks, caller-ID composition → `dispatch_terminal` → that product's terminator | As above with `on_net=true`, `on_net_hops=N`, `customer_id` = the terminal's customer. No `[cdr_*]` block unless the chain ends off-net. |
| Trunk DID → customer PBX | same | `dispatch_terminal` → `terminate_trunk`: `db.get_trunk_endpoint_ips` → bridge to the SBC with `X-PBX-Dest` | `trunk_id`, `proxy_media=true`, `sip_h_X-PBX-Dest`. No `[cdr_*]` block: no B row. |
| Voicemail DID | same | `dispatch_terminal` → `terminate_vvm` → `lib/vm_box.lua` `run` → `flow` → `deposit_phase` (→ `seal_to_spool` when East is down) | `lua_routed`; `vm_*` variables set by `vm_box.lua` (`vm_result`, `vm_mailbox_id`, `vm_msg_uuid`, …). |
| IVR DID (`IVR_ENABLED=true`) | same | `dispatch_terminal` → `terminate_ivr`: `limit` → load libs → `ivr_engine.load_plan` → `ivr_prompts.prefetch` → `media_leg.prepare` → answer → `ivr_engine.run` → per transfer `ivr_transfer` → `run_onnet_chain` in return mode | `ivr_flow_id`, `ivr_flow_version` at entry; `ivr_exit`, `ivr_path`, `ivr_transfer_to`, `ivr_seconds` from `ivr_engine.cdr_vars` at the end. Transfer B-legs carry `cdr_product_type=ivr`. |
| IVR DID, flag off | same | STEP 2 → `hard_reject("CALL_REJECTED")` | `customer_id`, `product_type=ivr`, `lua_routed`. |
| API DID (API Calling **retired**) | same | STEP 2 → `hard_reject("CALL_REJECTED")`. Flag on: `terminate_api` → `voice_webhook.lua` | `customer_id`, `product_type=api`, `lua_routed`. |
| Unknown number | same | STEP 1 misses all five → `hangup("UNALLOCATED_NUMBER")` | Only the common-start variables. |
| Customer trunk → PSTN | `trunk_outbound_from_kamailio` → `trunk_outbound.lua` | STEP 1 trunk id → 2 destination → 3 caller DID ownership → 4-7 Redis checks (fail open) → 8 bridge: 8YY via `term_trunks.select_tollfree` + `run_attempts`; else primary, then secondary | Dialplan: `trunk_id`, `customer_id`, `max_channels`, `direction=outbound`, `product_type=trunk`. Script: `fs_node`, `fs_zone`, `sofia_session_timeout`, `carrier_used`, `term_trunks_source`, `stir_*`, `lua_routed`. B-leg: the `[cdr_*]` block. |
| API outbound (**retired**) | `outbound_api` / `api_product_type` → `api_outbound.lua` | Gate at the top → `CALL_REJECTED`. Flag on: see [API Calling product](#api-calling-product--retired). | Flag on only. |

## mod_lua Module Loading Workaround

What breaks: `require("x")` raises `cannot read /usr/local/freeswitch/scripts/: Is a directory`.

Why: `lua.conf.xml` sets `script-directory`, and mod_lua adds that bare directory to `package.path`. Lua tries each path entry in turn, opens the directory as if it were a file, and raises instead of moving on.

The rule:

1. Local modules use `loadfile()`:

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

2. Luarocks libraries need the luarocks paths **prepended** to `package.path` / `package.cpath` before any `require`. Every entry script does this at the top.
3. `luasql.postgres` is loaded with `package.loadlib()` directly (`lib/db_client.lua`).

Prepending is enough for a pure-Lua module. It is **not** enough for a library whose Lua file then `require`s a C submodule: that inner lookup walks the whole path, reaches the bare directory entry and raises before the C searcher runs. This is the luasocket case below.

**Runtime model to keep in mind**

| Fact | Consequence |
|---|---|
| Each script run gets its own Lua state (upstream mod_lua behaviour; not re-checked against the pinned source in this pass). | Module-level variables do not survive between calls. The "persistent" connection in `db_client.lua` lives for one call. Globals set by `startup.lua` are not visible to call scripts, which is why `db_client.lua` falls back to building the connection string from the environment. |
| State shared between calls goes through FreeSWITCH global variables (`freeswitch.getGlobalVariable` / `setGlobalVariable`). | Used for the trunk list cache and the SBC health cache. |
| The `lua` app runs in the session thread. | A blocking call (SQL, `curl`, a TCP probe) delays that call only. After a caller hangs up the script keeps running until it returns. |

## Complete Inbound Call Flow

`inbound_router.lua`, top to bottom.

1. Read the call: `destination_number`, caller, source IP. The original caller is taken from `sip_from_user` before anything can overwrite it.
2. Set `fs_node` / `fs_zone`.
3. Inbound carrier attribution: read Kamailio's `X-Inbound-Carrier` / `X-Inbound-PoP` into `inbound_carrier` / `inbound_carrier_pop`. Defaults `bandwidth` / empty. Done early so rejected calls carry it too.
4. `set` `sofia_session_timeout=1800` (A-leg session timer; see `docker/freeswitch/conf/CLAUDE.md` → "Session timers").
5. Normalize the number to `+1NXXNXXXXXX` (`lib/number_utils.lua`).
6. **STEP 1, lookup.** First match wins:

| Order | Function | Reads | Filtered on enabled/active? |
|---|---|---|---|
| a | `lookup_rcf` | `rcf_numbers` JOIN `customers` | yes |
| b | `lookup_api_did` | `api_dids` JOIN `customers` | yes |
| c | `lookup_trunk_did` | `trunk_dids` JOIN `sip_trunks` JOIN `customers` | yes |
| d | `lookup_voicemail_did` | `number_routing` view, `product_type='voicemail'` | no: a disabled mailbox is ours → 603, not 404 |
| e | `lookup_ivr_did` | `ivr_fs_number` view | no: disabled or unpublished → 603 |

   Arms d and e run only for a number a-c all missed, so no existing call pays for them. The order matches `PRECEDENCE` in `docker/api/src/services/customer_numbers.py`.

7. No match → `UNALLOCATED_NUMBER` (404).
8. Set `customer_id`, `product_type`, `traffic_grade`, `trunk_id`.
9. **STEP 2, dispatch.**

| `product_type` | What runs |
|---|---|
| `rcf` | `run_onnet_chain(first_dest, ctx)` → the terminal's terminator |
| `trunk` | `dispatch_terminal` → `terminate_trunk` |
| `voicemail` | `dispatch_terminal` → `terminate_vvm` |
| `ivr` | `IVR_ENABLED` on: `terminate_ivr`. Off (default): `CALL_REJECTED` (603). |
| `api` | `API_CALLING_ENABLED` on: `terminate_api`. Off (default): `CALL_REJECTED` (603). |

The dispatch is a map: `TERMINATORS = { rcf, api, trunk, voicemail }`, plus `ivr` only while the flag is on. `ctx` carries state across hops: original caller, composed `presented_cid`, `hops`, `visited`, `origin_customer_id`, `sip_call_id`, `traffic_grade`.

### Add a product

1. Add an arm to the `number_routing` view with the standard columns (`docker/postgres/CLAUDE.md`).
2. Write `terminate_<product>(dest, ctx)` in `inbound_router.lua` and register it in `TERMINATORS`.
3. If the number can be dialed directly and is not in one of the three filtered tables, add a STEP-1 lookup arm **after** the existing ones.
4. Gate it with an env flag that is off unless exactly `true`; when off, hard-reject 603 in STEP 2 and in the chain loop (copy the IVR gate).
5. Decide the CDR: `product_type`, any new variables ([contract](#cdr-variables-and-the-ingest-contract)), and how `rate_cdr()` rates it.
6. Add harness cases, and re-run `ivr_egress_identity_harness.lua` with `BASELINE_REF` to prove existing products are unchanged.

Detection, the hop loop, loop and limit rejects, and CDR emission are product-agnostic and need no change.

## On-Net (Internal) Routing

Design: `docs/ONNET_ROUTING_DESIGN.md`. LIVE.

| Piece | Behaviour |
|---|---|
| Question asked | Is `forward_to` a number the platform owns? `db.resolve_destination(did)`: one indexed lookup on `number_routing`, 0 or 1 row. |
| The view is unfiltered | 0 rows = not ours → carrier. A row that is disabled or suspended = ours → hard reject. That distinction needs the unfiltered view. |
| Lookup error | Treated as off-net: the call goes to the carrier. |
| Chain | RCF → RCF forwards resolve in memory, DB lookups only, no SIP per hop, until a terminal: off-net PSTN, a local extension, or another product's number. |
| Carrier legs | Exactly one, and only when the terminal is off-net PSTN. |
| Channel limit | `max_channels` is enforced once, on the terminal number (`limit hash inbound <did> <max> !USER_BUSY`). |
| Caller ID | Each hop's `pass_caller_id` is honoured; the last `false` hop wins (the masking number nearest the terminal shows). |
| CDR | `customer_id` = terminal customer, so `rate_cdr()` is unchanged; plus `origin_customer_id`, `terminating_customer_id`, `on_net`, `on_net_hops`. |
| Local extension | `forward_to` matching `^10\d\d$` bridges once to `user/<ext>@<domain>`. Local testing only. |

Hard rejects. None falls through to a carrier; all set `lua_routed=true`:

| Condition | Cause | SIP |
|---|---|---|
| Terminal disabled, or its customer suspended | `CALL_REJECTED` | 603 |
| Terminal is an API number while API Calling is retired | `CALL_REJECTED` | 603 |
| Terminal is an IVR number while `IVR_ENABLED` is off | `CALL_REJECTED` | 603 |
| Loop (a number visited twice) or more than `MAX_HOPS` = 5 | `EXCHANGE_ROUTING_ERROR` | 483 |
| No terminator for the product | `EXCHANGE_ROUTING_ERROR` | 483 |

## RCF Bridge Details

`terminate_rcf(dest, ctx)`. It works on the **terminal** RCF number (`dest.did`) and the **composed** caller ID (`ctx.presented_cid`). For a single-hop call those equal the dialed number and the original caller.

**Media.** Default media mode: FreeSWITCH stays in the RTP path. The RCF dial strings set neither `proxy_media` nor `bypass_media`. Only `terminate_trunk` sets `proxy_media=true`. Carrier 183 with SDP passes through, so PSTN ringback is heard; until then the A-leg hears `ringback` `%(2000,4000,440,480)`.

**Caller ID** (set with `setVariable`, not in the dial string)

| Variable / header | Value |
|---|---|
| `outbound_caller_id_number` (From) | The RCF number, 10-digit. Carriers authenticate on it. |
| `effective_caller_id_number` | The original caller when `pass_caller_id=true`, else the RCF number. |
| `sip_h_Diversion` | The RCF number, `reason=unconditional`. |
| `sip_h_X-Original-CID`, `sip_h_X-Original-CID-Name` | Presented caller. Kamailio builds P-Asserted-Identity from these. |
| `sip_h_Remote-Party-ID` | Presented caller (backup). |
| `sip_h_X-Attestation`, `sip_h_X-In-Identity`, `stir_*` | STIR intent and the inbound Identity for Kamailio to re-emit. |

**Termination list**

1. `get_termination_trunks(fs_zone)` → `lib/term_trunks.lua` `get()`:
   `SELECT … FROM carrier_trunks WHERE direction IN ('outbound','both') AND enabled ORDER BY COALESCE(priority_<zone>, priority), id`.
2. Cached 60 s per process in the global `term_trunks2_<zone>`. A trunk disabled in TED stops being used within about a minute.
3. Class filter by `classify_destination(forward_to)`:

| Destination | Eligible rows | No eligible row |
|---|---|---|
| Long distance (`ld`) | `traffic_class` `any` or `ld` | WARNING, then the full list is used. LD is never stranded. |
| NANP 8YY (`tollfree`) | `tollfree` only | ERR, `term_class_blocked=tollfree`, `NO_ROUTE_DESTINATION`. Fail closed. |

4. Traffic pattern: when the paying customer's `traffic_grade` is `premium`, Tier 1 rows first, then the others. Any other grade: the list is unchanged.
5. `build_attempts`: for each trunk, in order, one attempt to `SBC_PROXY_IP` (signaling ILB VIP) then one to `SBC_PROXY_IP_FAILOVER` (SBC-1 direct). `verizon` rows get the first only.
6. **No attempt cap** (removed 2026-10-30). The bound is 16 cached rows.
7. `term_trunks_source=db`.

**Legacy fallback** (`term_trunks_source=fallback`)

| When | DB error, zero usable rows, unparsable cache entry, or `lib/term_trunks.lua` failed to load. Negative-cached for 60 s. |
|---|---|
| What | Four attempts: `SBC_PROXY_IP` + `X-Carrier=primary`, `SBC_PROXY_IP_FAILOVER` + primary, `SBC_PROXY_IP` + secondary, `SBC_PROXY_IP_FAILOVER` + secondary. |
| Kamailio | Maps the enum to this zone's Bandwidth PoPs; its own `CARRIER_FAILURE` flip applies. |
| Class | Class-blind: an 8YY call **can** leave via Bandwidth here. Deliberate fail-open for RCF. |
| Carrier | Pinned to `primary`/`secondary`. The `X-Inbound-TC` trunk-affinity mapping is present but commented out. |

**Each attempt**

| Step | Detail |
|---|---|
| Pre-check | `is_sbc_reachable(sbc, 5060)`. See the next section for what it does in production. An attempt skipped here launches no B-leg and is not counted. |
| Dial string | `{ignore_early_media=false,progress_timeout=<N>,call_timeout=<ring>,sip_h_X-Carrier-IP=<ip>,sip_h_X-Carrier-Label=<carrier>-<pop>,sip_h_X-CID=<A Call-ID>,<inert timer trio>}[cdr_*]sofia/external/<dest>@<sbc>:5060` |
| `progress_timeout` | `BRIDGE_PROGRESS_TIMEOUT`, default 10 s. Bounds the wait for 180/183 only. |
| `X-CID` | The A-leg SIP Call-ID. Homer uses it to join A and B legs. |
| Timer trio | `sip_session_timeout`, `sip_minimum_session_expires`, `enable_timer` are inert; kept so dial strings stay byte-identical. |
| `carrier_used` | Set before each launched attempt, so the last value is the winner. |
| STIR | `stir_outcome_reset()` before, `stir_outcome_capture()` after. |
| Result | `originate_disposition`. `SUCCESS` → stop. |

**When the loop stops without an answer**

| Result of the attempt | Final when | Caller gets |
|---|---|---|
| `USER_BUSY` | always | 486 |
| `NO_ANSWER` (our `call_timeout` ended the ringing) | the ring time is longer than the progress bound | 480 |
| `NO_USER_RESPONSE` (the phone's network ended the ringing) | the attempt lasted longer than the progress bound | 480 |
| 503, any other 5xx, `PROGRESS_TIMEOUT`, SBC down, `CALL_REJECTED`, … | never final | next trunk |
| The caller hung up | `session:ready()` is false | loop ends |

- Every launched attempt failed and the last was not far-end final → `NORMAL_TEMPORARY_FAILURE` (503).
- An answered call, including the far phone's own voicemail answering, is `SUCCESS` and is never re-dialed.
- Worst-case post-dial delay on a fully silent sweep: launched attempts × `BRIDGE_PROGRESS_TIMEOUT`.
- Harness: `tests/lua/onnet_router_harness.lua` cases 7b-7k and 13a-f.

### TCP pre-check: what really happens

| | |
|---|---|
| What the code does | `sbc_tcp_probe` opens a TCP connection to `<sbc>:5060` with a 1 s timeout. The result is cached in the global `sbc_health_<ip>` as `up:<epoch>` (30 s) or `down:<epoch>` (10 s). An unreachable SBC is skipped in under a second instead of costing a full `progress_timeout`. Two copies exist: inline in `inbound_router.lua` and in `lib/term_trunks.lua`; they share the cache. |
| What it depends on | `require("socket")` (luasocket). If that fails, the probe returns "unknown", the attempt is launched anyway, a WARNING `luasocket unavailable (…) — SBC TCP pre-check disabled, failing open` is logged once per call, and nothing is cached. |
| Production state | **The pre-check is not running.** The 2026-11-06 maintenance window found that luasocket does not load on the production nodes; the write-up (PR #177, `docs/fs-luasocket-gap`) is not merged into this branch. Not re-checked on a node since. |
| Why it fails | `socket.lua` is found on the prepended path, but it then does `require("socket.core")`. That lookup reaches mod_lua's bare script-directory entry in `package.path` and raises (see the workaround section). Reproducible with any `lua`: put a bare directory in `package.path` and `require` a missing module. |
| What that means for calls | No change in the normal case. When the signaling ILB VIP is dark, each attempt to it waits the full `progress_timeout` before the loop moves to SBC-1 direct, instead of skipping in under 1 s. |
| Likely side effect (not confirmed on a node) | redis-lua needs luasocket too, so the Redis checks in `trunk_outbound.lua` are probably failing open as well. |
| How to check a node | `sudo docker logs voip-freeswitch 2>&1 \| grep -c "luasocket unavailable"`; and `global_getvar sbc_health_<ip>` stays empty when the probe never runs. |
| Role when it works | The ILB-bypass detector. It does not make an active-SBC death faster: that is the 10 to 12 s load-balancer flip, during which both targets lead to the dead SBC. |

## lib/term_trunks.lua

Shared by `inbound_router.lua` (RCF and IVR transfers, all classes), `trunk_outbound.lua` and `api_outbound.lua` (8YY only). No session access except in `run_attempts`. No Redis.

| Function | Purpose |
|---|---|
| `get(zone, db, tag)` | Validated list in SQL order from the cache or the DB. `nil` on DB error, zero usable rows or an unparsable cache entry. |
| `classify_destination(n, number_utils)` | `tollfree` for NANP NPAs 800, 833, 844, 855, 866, 877, 888; else `ld`. |
| `filter_for_class(list, cls)` | The class filter above. Returns an empty list when nothing matches; the caller decides. |
| `filter_for_tier1(list)`, `apply_traffic_pattern(list, grade)` | Premium ordering: Tier 1 rows first, then the rest. |
| `build_attempts(list, sbc1, sbc2)` | Trunk-major attempts, label `<carrier>-<pop>`. `VIP_ONLY_CARRIERS = { verizon }` get the `sbc1` attempt only. |
| `dial_string(lead, attempt, call_id, leg, dest)` | The `X-Carrier-IP` dial string. |
| `is_sbc_reachable(ip, port, tag)` | The TCP pre-check. |
| `select_tollfree(zone, db, tag, grade)` | For trunk/API 8YY: `(list, "db")`, `(nil, "db")` when no tollfree row, `(nil, "fallback")` when the table could not be read. |
| `run_attempts(opts)` | The loop for trunk/API 8YY. |
| `zone()` | `FS_ZONE`, validated. |

| Constant | Value | Meaning |
|---|---|---|
| `M.TTL` | 60 s | Cache lifetime, positive and negative. |
| `M.CACHE_MAX` | 16 | Rows kept per zone. The only bound on the hunt. |
| Health TTLs | 30 s up, 10 s down | SBC pre-check cache. |

Cache entry: `term_trunks2_<zone>` = `<epoch>|carrier,pop,ip,class,t1;…`, or `<epoch>|FALLBACK`. `t1` is the Tier 1 flag. The key was renamed from `term_trunks_<zone>` with migration 64 so old and new Lua never read each other's format during a `git pull`. The older 4-field and 3-field forms still parse.

Things that are easy to get wrong:

- The list is ordered and never keyed by IP. Two rows may share a `source_ip` (an inbound toll-free origination row and an outbound termination row, migration 53); only `outbound`/`both` rows are selected.
- If migration 64's `tier1` column is missing, the SELECT is retried once without it; every row reads as not Tier 1.
- Premium: `term_premium_fallback=1` is set only when an attempt on a non-Tier-1 carrier is actually launched. The paying customer is the terminal RCF hop's customer (`paying_traffic_grade()`): the STEP-1 grade, else a grade the hop carries, else one primary-key read on the connection already open. Any failure reads as enterprise.
- Customer-trunk long distance (non-8YY) does not use this table. It stays on the `X-Carrier` primary/secondary path.

Harnesses: `tests/lua/term_trunks_harness.lua`, `tests/lua/onnet_router_harness.lua`.

### Trunk/API 8YY egress

`trunk_outbound.lua` and `api_outbound.lua` send NANP 8YY destinations over `tollfree` rows with the same list, cache, pre-check and selector headers as RCF.

| | RCF | Trunk / API |
|---|---|---|
| No enabled `tollfree` row | `NO_ROUTE_DESTINATION` | `NO_ROUTE_DESTINATION` |
| Table unreadable (DB error, bad cache, lib missing) | Legacy loop, may use Bandwidth | `term_class_blocked=tollfree`, `NO_ROUTE_DESTINATION`. Never Bandwidth. |
| All attempts failed | 503 | Trunk: 503. API: log only. |
| Per-attempt lead variables | `ignore_early_media=false,progress_timeout,call_timeout=<ring>` | Trunk: `ignore_early_media=false,sip_enable_soa=false,progress_timeout,call_timeout=60` |
| `[cdr_*]` block | yes | Trunk: yes. API: no. |

The asymmetry is deliberate: these products never had an 8YY route, so there is nothing to fail open to.

## Carrier Routing Summary

| Product / destination | Selector | Order | Failover owner; on exhaustion |
|---|---|---|---|
| RCF and IVR transfer, long distance | `X-Carrier-IP` + `X-Carrier-Label` | `carrier_trunks` `any`/`ld` rows by zone priority | FreeSWITCH loop; 503 |
| RCF and IVR transfer, 8YY | `X-Carrier-IP` | `tollfree` rows only | FreeSWITCH loop; no row → `NO_ROUTE_DESTINATION` |
| RCF, legacy fallback | `X-Carrier` primary, then secondary | Zone `BANDWIDTH_PRIMARY_IP` → `BANDWIDTH_SECONDARY_IP` | Kamailio flip plus the 4 attempts; class-blind |
| Customer trunk, non-8YY | `X-Carrier` primary, then secondary | as above | Kamailio flip plus the script's second attempt; 503 |
| Customer trunk / API, 8YY | `X-Carrier-IP` | `tollfree` rows only | FreeSWITCH loop; fail closed |
| API Calling, non-8YY (**retired**) | `X-Carrier` | as trunk | as trunk |

- Every outbound leg is `sofia/external/<dest>@<sbc>:5060`.
- Which trunks exist, their IPs, priorities and enabled state are data in `carrier_trunks`; the current picture is in `docs/agents/TELEPHONY.md`. Do not copy it here.
- Kamailio validates `X-Carrier-IP` against an enabled outbound row (`docker/kamailio/CLAUDE.md`). An 8YY request with an unvalidated selector gets 503 there.

## CDR variables and the ingest contract

How a variable becomes a column:

1. A script sets a plain channel variable (`set_var` / `session:setVariable`).
2. `mod_json_cdr` posts **every** channel variable of the leg in `variables` (no whitelist; `docker/freeswitch/conf/CLAUDE.md`).
3. `docker/api/src/routers/cdrs.py` `_process_cdr_body` reads the names it knows. A variable it does not read is ignored.

**To add one:** set it in the Lua, add the read and the column in `cdrs.py` (with an explicit `::type` cast, Gotcha 12) plus a migration, and add a harness assertion. If a carrier B row needs it, add it to `CDR_B_LEG_VARS` in **both** `inbound_router.lua` and `trunk_outbound.lua` with a validator. Keep customer-visible exposure in mind: `docker/api/src/services/tenant_redaction.py`.

**A-leg variables the ingest reads**

| Variable | Set by | Becomes |
|---|---|---|
| `customer_id` | STEP 1, then `dispatch_terminal` (terminal customer) | `cdrs.customer_id`; what `rate_cdr()` rates |
| `product_type` | same | `product_type` |
| `traffic_grade` | STEP 1 | `traffic_grade` (never shown to customers) |
| `trunk_id` | STEP 1 / dialplan | `trunk_id` |
| `direction` | dialplan | `direction` |
| `carrier_used` | each launched attempt | `carrier_used` (`<carrier>-<pop>` on table-driven attempts; `carrier_primary` / `carrier_secondary` on `X-Carrier` legs; `local` for a local extension) |
| `inbound_carrier`, `inbound_carrier_pop` | top of `inbound_router.lua` | inbound attribution |
| `origin_customer_id`, `terminating_customer_id`, `on_net`, `on_net_hops` | seed + `dispatch_terminal` | on-net billing columns |
| `fs_node`, `fs_zone` | top of each entry script | `freeswitch_node` |
| `sip_h_X-SBC-ID` | Kamailio header | `sbc_id` |
| `stir_attest_intent`, `stir_inbound_signed`, `stir_inbound_attest`, `stir_verstat`, `stir_verstat_source` | `terminate_rcf`, `trunk_outbound.lua`, `api_outbound.lua` | `call_attestations` |
| `stir_outcome` | `stir_outcome_capture()` | `stir_outcome`, `stir_eff_actual` |
| `ivr_flow_id`, `ivr_flow_version`, `ivr_exit`, `ivr_path`, `ivr_transfer_to`, `ivr_seconds` | `terminate_ivr` | migration 60 columns |
| `term_premium_fallback` | attempt loop | migration 65 column |
| `rtp_audio_in_*`, codecs, `sip_call_id`, hangup causes | FreeSWITCH itself | quality, codec and result columns |

**Set but not read by the ingest** (visible in the on-disk CDR under `/var/log/freeswitch/json_cdr`; useful breadcrumbs): `term_trunks_source`, `term_class_blocked`, `forward_to`, `rcf_from_passthrough`, `stir_outcome_attempt`, `lua_routed`, the `vm_*` set.

Stale claims removed: `inbound_router.lua` no longer sets `blocked_reason` or `fraud_score` (they went with Redis). `trunk_outbound.lua` and `api_outbound.lua` still do, on their Redis paths.

### CDR A/B leg split

Contract: `docs/CDR_LEG_SPLIT_CONTRACT.md` (it wins over any plan). LIVE since 2026-09-23.

- One `leg='A'` row per call. One `leg='B'` row per carrier bridge attempt that was launched.
- The ingest writes a B row **only** when the B channel carries `cdr_leg=B` and `cdr_carrier_leg=true`. It is never inferred from topology.

| B-leg variable | Value |
|---|---|
| `cdr_leg`, `cdr_carrier_leg`, `cdr_direction` | `B`, `true`, `outbound` |
| `cdr_leg_attempt` | 1-based count of bridges launched for this call. Skipped attempts are not counted, so rows are 1..N with no gaps. |
| `cdr_call_id` | The A-leg `uuid`, which is the inbound SIP Call-ID. |
| `cdr_customer_id`, `cdr_product_type`, `cdr_trunk_id`, `cdr_on_net`, `cdr_on_net_hops`, `cdr_origin_customer_id`, `cdr_terminating_customer_id`, `cdr_inbound_carrier`, `cdr_inbound_carrier_pop` | The A-leg's same-named variable, read back at bridge time, after the chain resolved. |
| `cdr_sbc_id` | The A-leg's `sip_h_X-SBC-ID`. |

| Question | Answer |
|---|---|
| Where is it built? | `cdr_b_leg_block(attempt)`, inline in `inbound_router.lua` and `trunk_outbound.lua`. Deliberately not a lib: a load failure must never touch the call path. |
| Which dial strings get it? | Both RCF loops (table-driven and legacy), trunk primary (1) and failover (2), and the trunk 8YY loop (passed as `leg_block`). |
| Which never do? | `terminate_trunk` PBX delivery, local extension, `terminate_api`, hard rejects, the retired API scripts, and the dialplan's `default_outbound` / `emergency_911`. Their B-legs post and write no row. |
| Why `[…]` and not `{…}`? | `{}` applies to the whole originate; a leading `[]` applies to that one leg. Both are set only on the new B channel, never written back to the caller. |
| What if a value is unsafe? | Each value is validated (ints, `true|false`, product `^[%a_]+$`, tokens `^[%w._-]+$`, a Call-ID charset). A failing value is **omitted** with a WARNING, never sanitized into the string. |
| What if `cdr_customer_id` or `cdr_call_id` is missing? | The ingest logs and drops that B-leg. Attribution fails closed; the call never fails. |
| Trunk outbound? | Its A-leg has no `on_net`, `origin_*`, `terminating_*` or `inbound_carrier*`, so the B-leg omits them too. |
| Known follow-up | Carrier B rows still show `<zone>-fs` as their node (Gotcha 17). |

Tests: `tests/lua/onnet_router_harness.lua` §6-§11, `tests/lua/trunk_outbound_cdr_harness.lua` (optional `BASELINE_ROUTER=` / `BASELINE_TRUNK=` pointing at the pre-change script asserts everything but the `[cdr_*]` block is byte-identical).

### `fs_node` / `fs_zone` channel variables

- Set at the top of `inbound_router.lua`, `trunk_outbound.lua` and `api_outbound.lua`.
- `fs_node` = `FS_NODE_ID`, or `<FS_ZONE>-fs` when unset. `fs_zone` = the validated `FS_ZONE`.
- Why they exist: `FreeSWITCH-Hostname` is an event header, never a channel variable, so `cdrs.freeswitch_node` was NULL on every production row; and `switchname` is the same on every node.
- The ingest prefers `fs_node`, then `fs_zone`, then a non-default `switchname`, then the zone derived from the media IP (`_derive_fs_node`).

### STIR outcome hand-back

Channel variable `stir_outcome`. The name and value format are a contract with the ingest.

| Fact | Detail |
|---|---|
| Why | `stir_attest_intent` is set before the bridge: it is intent. Kamailio composes the real Identity set and can fail open, so it echoes what it emitted. |
| Wire | `X-Stir-Outcome: eff=..;mode=..;identities=..;base=..;div=..;stripped=..` on every non-100 reply of the carrier leg and the `X-PBX-Dest` leg. Contract: `docker/kamailio/CLAUDE.md` §8.14. |
| Capture | `stir_outcome_reset()` before and `stir_outcome_capture()` after **every** bridge attempt, in `inbound_router.lua`, `trunk_outbound.lua`, `api_outbound.lua`. |
| Retention | The reset clears only the raw `sip_rh_` / `sip_ph_` slots. `stir_outcome` keeps the last non-empty value; a later attempt with no hand-back (a locally generated 408 or 503, a peer-handed-off reply) does not blank it. `stir_outcome_attempt` names the attempt it came from. |
| How it arrives | mod_sofia exports the reply header on the B-leg as `sip_ph_X-Stir-Outcome` (18x) or `sip_rh_X-Stir-Outcome` (final) and copies it to the partner leg, even while the originate is failing. No `import` variable is involved, and `import` would not work: it only runs on the success path. |
| Why capture consumes the slots | mod_sofia would re-emit those variables as real headers on responses this channel sends, and `json_cdr` would serialise them. An empty `setVariable` deletes the variable. |
| Gap | `voice_webhook.lua` `<Dial>` legs and `outbound_api.lua` do not capture it (both retired). |

Source basis for the mod_sofia behaviour, at the pinned ref: `sofia.c` (reply-header export and `switch_ivr_transfer_variable` with `~sip_rh_` / `~sip_ph_`), `switch_ivr_originate.c` (import only with a usable peer channel). Exact line numbers are in the comments above `stir_outcome_reset()` in `inbound_router.lua`.

## RCF From pass-through

`RCF_FROM_PASSTHROUGH`. Built; **off by default**; awaiting a per-PoP canary. On only for `on`, `true` or `1`.

| Condition | Carrier-bound From |
|---|---|
| Flag off or unset (today) | The RCF number, always. |
| Flag on **and** the number's `pass_caller_id=true` **and** the caller is a real number | The original caller: number via `origination_caller_id_number`, display name via the dedicated `sip_h_X-From-Name` header. |
| `pass_caller_id=false`, or an anonymous / restricted / empty caller | The RCF number. No `X-From-Name` is emitted. |

- `Diversion` stays the RCF number. P-Asserted-Identity is the same in both modes: Kamailio builds its display from `X-Original-CID-Name` and uses `X-From-Name` only for the From display.
- Digit form follows the number's: 10-digit for a NANP caller, full `+E.164` otherwise.
- `rcf_from_passthrough` (`true`/`false`) is recorded on the A-leg as a breadcrumb.

**Enable order, per zone. The order is a hard requirement:**

1. The zone's SBCs run the Kamailio build that strips `X-From-Name` (PRs #120 + #122). An older SBC would forward the caller's display name to the carrier.
2. One live canary RCF call per carrier PoP confirms the carrier accepts a non-account number in From. This is unverified today.
3. Set `RCF_FROM_PASSTHROUGH=on` in that zone's media-VM `.env` and recreate the container.

Rollback: remove the line and recreate.

**Display-name safety**

- With pass-through the name is carrier-supplied, not admin-supplied. That is why the sanitiser exists.
- `sip_display_safe()` strips `"` and `\` (the only escapes inside a SIP quoted-string), `< > @ , ; :` and control bytes.
- `sanitize_display_name()` also strips `$ { }`: the name is an `export` argument and FreeSWITCH expands `${…}` there.
- Kamailio assigns the From display as a quoted string itself and adds no quotes of its own, so the Lua must keep stripping.
- An empty sanitised name never produces `""`: `X-Original-CID-Name` is sent only when non-empty, and `X-From-Name` falls back to the number.
- Kamailio also strips `X-From-Name`, `X-Original-CID` and `X-Original-CID-Name` from every external ingress.

## Encrypted voicemail

`terminate_vvm` → `lib/vm_box.lua`. Early access, merged 2026-10-23. Contract: `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §5, §6. Plan: `docs/ENCRYPTED_VOICEMAIL_BUILD_PLAN.md`. Harness: `tests/lua/voicemail_harness.lua`.

**Routing**

| Entry | How |
|---|---|
| Direct dial | STEP-1 arm d (`db.lookup_voicemail_did`). |
| On-net | An RCF forward or chain whose terminal is the view's voicemail arm (`product_ref_id` = mailbox id). No carrier leg, no `[cdr_*]` block. |
| Rejected | Disabled mailbox, `voicemail_enabled=false`, or suspended customer → `CALL_REJECTED` (603). |
| Cost to other calls | None: `vm_box` is loaded lazily inside `terminate_vvm`. |

**Flow** (`lib/vm_box.lua` `flow`)

1. Preflight: API host and port valid, ingest header file valid, `/dev/shm/vm` is a real tmpfs mount, a UUIDv4 for the message. Any failure → play `unavailable`, hang up.
2. Set `rtp_timer_name=soft` and `jitterbuffer_msec=60:200`, then `answer`.
3. `GET /v1/voicemail/fs/mailbox/{id}` (1 s connect, 3 s total). Full, inactive, 404, 401, 403 → prompt and hang up. Other failures → the replica fallback below.
4. Greeting: the custom one (fetched to `/dev/shm/vm/g_<uuid>.wav`, played, unlinked at once) or `sounds/vm/default_greeting.wav`. `#` skips it.
5. Beep, then `record /dev/shm/vm/<msg_uuid>.wav <max> 200 10` at 8 kHz: energy threshold 200, 10 s of continuous silence ends the message, `#` ends it. Default maximum 300 s.
6. Hang up a caller who is still connected.
7. Messages under 1 s are not deposited.
8. Deposit: `POST /v1/voicemail/fs/deposit`, up to 3 attempts of 15 s with 1 s and 2 s backoff.
9. Unlink the recording on every path. Sweep files older than 15 min (at most once per 5 min).

### Recording jitter buffer

| What breaks | Without a timer, RTP reads are paced by packet arrival; a jitter buffer read that way grows by one frame per lost packet, and a silence detector stops counting when RTP stops. |
|---|---|
| The rule | Set both variables on the A-leg **before** `answer`. FreeSWITCH reads them only when the answer creates the RTP session. Nothing earlier on the route may pre-answer. |
| Effect | Caller audio is written in sequence order; a lost or late packet becomes 20 ms of concealment instead of a gap, so the WAV keeps real time. No SDP change. |
| Scope | This leg only. Relayed RCF and trunk legs are untouched, and FreeSWITCH pauses a jitter buffer during a bridge anyway. |
| Check | A voicemail CDR has `rtp_use_timer_name=soft` and `rtp_audio_in_jitter_packet_count` > 0. |

**After the caller hangs up.** The script keeps running in the session thread; `record` returns and `session:ready()` is false. The deposit and the `vm_*` variables happen there. `session:sleep` does nothing on a dead channel, so backoff uses `freeswitch.msleep`. FreeSWITCH stamps the end time after the script returns, so a voicemail CDR's `billsec` / `duration` include the deposit time: normally under 1 s, up to about 50 s if the API is down.

**East outage** (`docs/VOICEMAIL_OUTAGE_RESILIENCE.md`, migration 58)

| Step | Behaviour |
|---|---|
| API answers | Identical to the flow above. |
| Mailbox check fails to connect | Falls back to the zone replica view `vm_fs_mailbox` (`lib/vm_replica.lua`), with the same accepting rules. The greeting is the default: custom greetings need East to decrypt. |
| Final deposit attempt fails | `lib/vm_spool.lua` seals the WAV with `openssl cms` (AES-256-GCM, RSA-OAEP to the certificates in `/run/revup/vm_spool_recipients.pem`) into `/var/lib/crag/vm-spool/<msg_uuid>.cms` plus metadata, then unlinks the plaintext. `vm_result=spooled`. |
| East returns | The `vm-forwarder` container posts it to `/v1/voicemail/fs/deposit-sealed`, keeping the original time; idempotent on the message uuid. |
| Guarantees | No plaintext and no private key on a media VM's disk. The Lua refuses to seal unless the spool is a real mount. |

**Safety rules in this code**

| Rule | Detail |
|---|---|
| Shell commands (`lib/vm_deposit.lua`) | `curl` through `io.popen`. The only variable parts are the validated API base URL and integer id, a `/dev/shm/vm/<uuidv4>.wav` path, and the `X-VM-Meta` base64url value (charset checked). Caller data, Call-ID and number live only inside that base64url JSON. |
| The secret | Only in the header file, passed as `-H @/run/revup/vm_ingest.header`. Never on a command line. |
| Plaintext | Every tmpfs path is registered before it can exist and unlinked on every exit: success, rejection, retries exhausted, too short, hangup mid-greeting, Lua error. `startup.lua` sweeps files older than 1 min at start. |
| Prompts | `sounds/vm/default_greeting.wav`, `mailbox_full.wav`, `unavailable.wav`. They are espeak-ng placeholders; replace in place, same format. A missing file falls back to a tone, never a failure. |

Needs: migration 54, the API's FS endpoints, and the compose mounts (`docker/freeswitch/CLAUDE.md` → "Operator steps per FS node").

## Visual IVR

`terminate_ivr` + `lib/ivr_engine.lua`. Built 2026-10-25. Runs in a zone only when that media VM has `IVR_ENABLED=true`; check before calling it live. Contract: `docs/IVR_INTERFACES.md` §3-§6. Plan: `docs/IVR_PRODUCT_PLAN.md` §7.

**Gate.** `IVR_ENABLED`, on only for exactly `true`. Off: an IVR number, dialed directly or reached as an on-net terminal, gets `CALL_REJECTED` (603), is never answered and never sent to a carrier. No other product reads the flag.

**Lookup.** `db.lookup_ivr_did` reads the `ivr_fs_number` view once per IVR entry: owner, `max_channels`, computed `enabled`, and the **published** plan (`plan_json`). A publish during a call never changes that caller's menu. No row = not ours (404). `enabled=f` or no plan = 603.

**Call path** (`terminate_ivr`)

1. `lua_routed=true`; set `ivr_flow_id`, `ivr_flow_version`.
2. `limit hash ivr <did> <max_channels> !USER_BUSY`. Over the limit → 486, `ivr_exit=limit`, never answered.
3. Load `media_leg`, `ivr_prompts`, `ivr_engine`, `schedule`, `rules` (lazily: other calls never parse them).
4. Decode and validate the plan, closed-world.
5. Prefetch every prompt into the local cache **before** answering. If anything must be fetched, send 180 (`ring_ready`) first so the caller hears ringback.
6. `media_leg.prepare` (the per-leg timer and jitter buffer), `playback_terminators=none`, answer.
7. Run the engine.
8. Write the CDR variables. Always hang the channel up before returning; otherwise the dialplan fallback would `respond 503` on an answered call.

Any failure (bad plan, prompt missing or corrupt, module missing, engine error): answer, play `sounds/ivr/technical_difficulty.wav` (tone fallback), hang up `NORMAL_TEMPORARY_FAILURE`, `ivr_exit=error`.

**Engine**

| Part | Behaviour |
|---|---|
| Menu | One `play_and_get_digits 1 1 1 <ms> none <file> silence_stream://20 ivr_digit . <ms>` per try. Barge-in on the prompt. Terminators are `none`, so `#` and `*` are ordinary menu keys. Every key is checked in Lua. |
| No key | The next try plays `file_string://<no-input prompts>!<menu prompts>`. |
| Wrong key | The next try plays `<invalid prompts>!<menu prompts>`. |
| Retries used up | The last failure's prompt plays and the menu exits `on_noinput` or `on_nomatch`, by the last failure type. Same as `docker/api/src/services/ivr/simulator.py`. |
| Hours | `lib/schedule.lua`: a pinned timezone list (includes America/Puerto_Rico), exact US DST. |
| Caller check | `lib/rules.lua`: prefix or equals on canonical `+E.164`, and anonymous. |
| Budgets | `max_steps` node entries (a transfer counts once) and `max_seconds` from answer. Exceeded → `goodbye.wav`, hang up, `ivr_exit=limit`. |

**Prompt cache** (`lib/ivr_prompts.lua`)

- Path `/var/lib/crag/ivr-prompts/<sha256>.wav` (volume `ivr_prompts`).
- Hit: the file's canonical 44-byte header matches its length. No re-hash.
- Miss: `SELECT encode(wav,'hex') FROM ivr_prompt_audio WHERE sha256=…` on the **local** replica → hex-decode → SHA-256 in pure Lua → check RIFF, PCM, mono, 8 kHz, 16-bit, one data chunk → write a temp file → `os.rename`.
- A corrupt cached file counts as a miss. No eviction in v1 (content-addressed; the API caps audio per customer).
- An IVR call never needs the East API.

**Transfers reuse the RCF egress** (`ivr_transfer`)

- A Transfer or Voicemail block calls `run_onnet_chain` with a pseudo-hop `{ did = IVR number, forward_to = target, product_type = ivr, terminator = rcf }` in `egress_return_mode`.
- It therefore gets everything RCF has: on-net resolution, the pre-check, the `carrier_trunks` loop and legacy fallback, `progress_timeout`, the 8YY rule, STIR `div`, `stir_outcome`, and the `[cdr_*]` block (`cdr_product_type=ivr`).
- From = the IVR number. PAI/RPID = the caller or the IVR number, per block. Diversion = the IVR number.

What return mode changes, and only return mode:

| Situation | RCF call | IVR transfer |
|---|---|---|
| No answer, busy, all attempts failed | Hang up with 480 / 486 / 503 | Return to the engine (`on_noanswer`) |
| Hard reject (disabled, no longer the customer's, loop, hop limit) | Hang up | Recorded; the engine plays the technical-difficulty prompt and hangs up with that cause |
| A capped own number that is full | The `limit` app hangs up 486 | "busy" (checked first with `limit_usage`) |
| Ring time | The number's `ring_timeout`; 60 s to a PBX | The block's ring time |
| A-leg `customer_id` / `product_type` | The terminal's | Stay the IVR owner's and `ivr` |

`egress_return_mode` is true only inside `ivr_transfer` and is restored when it returns. Per transfer, the caller-ID composition, hop count, visited set and egress variables are reset.

**CDR variables** (A-leg): `ivr_exit` is one of `transfer`, `voicemail`, `hangup`, `caller_hangup`, `timeout` (a no-input exit into an empty branch), `error`, `limit`. `ivr_path` looks like `n_a>n_m:1>n_x:noanswer>n_vm`, at most 512 bytes, ending `…` when cut. `ivr_seconds` runs from answer to the final transfer's start, or to the end. A nested IVR shares the call's state: the path continues and the first flow's id and version stay.

**Why the engine is closed-world.** FreeSWITCH expands `${var}` and `${api(args)}` in every `session:execute` argument. The plan is validated before the answer: ids, digits, prompt hashes, `+E.164` shape plus a premium / N11 / 555-01xx denylist for outside targets, pinned timezones, integer bounds. The only strings that reach FreeSWITCH are cache paths of validated hashes, fixed literals, integers and validated numbers. The harness asserts an allowlist over every `execute` of every run and that hostile plans take the error path.

**Tests:** `tests/lua/ivr_engine_harness.lua`, `ivr_schedule_rules_harness.lua`, `ivr_egress_identity_harness.lua` (opt-in with `BASELINE_REF`; re-run it whenever `run_onnet_chain()` or the RCF egress is refactored). Shared sandbox: `tests/lua/ivr_sandbox.lua`.

**System prompts:** `sounds/ivr/technical_difficulty.wav`, `goodbye.wav` are espeak-ng placeholders. Regenerate with the TTS sidecar (`docker/tts`); keep the format and names.

Needs: migrations 59 and 60 and the `ivr_prompts` volume.

### Visual IVR libraries

All pure Lua 5.3, no FreeSWITCH globals at module scope, so the harnesses can load them.

| Module | Purpose |
|---|---|
| `lib/ivr_engine.lua` | Strict JSON decoder that preserves null, plan validation (`load_plan`, `validate_plan`), the executor (`run`), the CDR builder (`cdr_vars`). |
| `lib/ivr_prompts.lua` | The cache (`prefetch`, `ensure`, `all_cached`), SHA-256, hex decode, WAV check, system prompts with tone fallback. |
| `lib/media_leg.lua` | `prepare(session)`: `rtp_timer_name=soft`, `jitterbuffer_msec=60:200`. Called only by `terminate_ivr`. `vm_box.lua` keeps its own copy of the two values; keep them in step. |
| `lib/schedule.lua` | `hours_open(node, now)`, `local_time`, `matches`. Ported from the `unified` branch. |
| `lib/rules.lua` | `caller_matches(mode, values, caller)`, `is_anonymous`, `first_match`. Ported from `unified`. |

## API Calling product — RETIRED

Switched off 2026-09-23. The code is kept. Flag: `API_CALLING_ENABLED`, on only for exactly `true`.

| While off | Behaviour |
|---|---|
| Direct call to an API number | STEP 1 still recognises it as ours. STEP 2 rejects `CALL_REJECTED` (603) with `lua_routed=true`. Never answered, never handed to `voice_webhook.lua`, never sent to a carrier. |
| On-net chain ending on an API number | Rejected 603 in the chain loop. The terminal is never dispatched, so `customer_id` stays the origin RCF customer. |
| `api_outbound.lua`, `outbound_api.lua` | A guard at the top, before any Redis or DB load: log and hang up `CALL_REJECTED`. The dialplan extensions are left in place. |
| `number_routing` and `db.lookup_api_did` | Unchanged: the API arm stays so the number resolves as "ours → reject", not "not ours → carrier". |
| Log line | `API Calling retired (API_CALLING_ENABLED off)` |

The retirement took effect with `git pull` alone. Re-enabling needs `API_CALLING_ENABLED=true` in `.env` here, the same on the services VM and in the UI constant, and a container recreate.

**What the code does when the flag is on**

| Script | Role |
|---|---|
| `terminate_api` (in `inbound_router.lua`) | Answer, run `voice_webhook.lua`. |
| `voice_webhook.lua` | A TwiML-style engine: POSTs call details to the customer's `voice_url`, parses the XML reply with its own parser, executes `Say`, `Play`, `Gather`, `Dial`, `Hangup`, `Pause`, `Redirect` (up to 10 deep), `Reject`, then POSTs a status callback. HTTP through `session:execute("curl", …)`, 5 s timeout. |
| `api_outbound.lua` | ESL-originated calls: normalize, Redis fraud prefix / tier CPS / velocity checks (fail open), per-call fee by tier, STIR attestation (below), then a webhook hand-off, or the 8YY loop, or `X-Carrier` primary then secondary. No `[cdr_*]` block. |
| `outbound_api.lua` | Older, simpler variant. Uses `require()` for local modules, which the workaround section says not to do. |

**STIR attestation contract for API calls.** Three layers:

1. API edge (`docker/api/src/routers/calls.py`): originates only when `from_did` is an enabled `api_dids` row owned by the authenticated tenant, and passes `stir_attest=A`. The ESL originate builds the INVITE straight from the originate variables, with no dialplan or Lua before it, so `esl_client` also sets `sip_h_X-Attestation=A` directly.
2. `api_outbound.lua` STEP 7.5: honours `A` only after re-checking in PostgreSQL that the presented caller ID is an `api_dids` row of this call's customer. Not owned, DB unavailable or an unknown level → `B`, never `A`, with a loud log; the call is not rejected. An unsolicited inherited `sip_h_X-Attestation` is overwritten with `B`.
3. Kamailio: any value that is not exactly A, B or C becomes B; it always strips the header before the carrier.

## trunk_outbound.lua

Customer PBX → PSTN. Early access: the call path is live. Entered from `trunk_outbound_from_kamailio` (Kamailio authenticated the source IP and added `X-Trunk-ID`) or the legacy `trunk_outbound` extension.

| Step | What |
|---|---|
| 1 | Trunk id from the channel variable, else a lookup by source IP (`db.lookup_trunk_by_ip`). Unknown IP → `CALL_REJECTED`. DB down → `NORMAL_TEMPORARY_FAILURE`. |
| 2 | Normalize the destination to E.164. |
| 3 | The caller's number must be a `trunk_dids` row of this trunk (`caller_did_owned`). If not, any number of the trunk is used as the From; if the trunk has none → `CALL_REJECTED`. |
| 4 | Redis: high-risk prefix check. |
| 5 | Redis: CPS, per **trunk**, only on the IP-lookup path. A Kamailio-authenticated call was already limited by `route[TRUNK_AUTH]` against `sip_trunks.cps_limit`. |
| 6 | Redis: acquire a channel slot; on success set `api_hangup_hook=lua channel_release.lua` to release it. |
| 7 | Redis: velocity (calls per minute, daily). |
| 8 | Bridge. Caller ID: `outbound_caller_id` = the trunk's number (carrier auth), `effective_caller_id` = the PBX's original. STIR: `X-Attestation` = `A` when the caller number is owned, else `B`. |
| 8a | 8YY destination: the `tollfree` loop ([Trunk/API 8YY egress](#trunkapi-8yy-egress)). |
| 8b | Otherwise: `X-Carrier=primary` (`cdr_leg_attempt=1`), then `secondary` (`2`), to `SBC_PROXY_IP` only. All failed → 503. |

Steps 4-7 run only if `lib/redis_client.lua` loaded and connected, and every one fails open. See the pre-check section: in production they are probably all skipped.

## Script Reference

| Script | State | Called by | What it does |
|---|---|---|---|
| `inbound_router.lua` | LIVE | `inbound_handler` | See above. |
| `trunk_outbound.lua` | LIVE (early access) | `trunk_outbound_from_kamailio`, `trunk_outbound` | See above. |
| `startup.lua` | LIVE | mod_lua `startup-script` | Fixes paths, logs the configuration, tests Redis and PostgreSQL connectivity (warnings only), sweeps `/dev/shm/vm` files older than 1 min, warns if the tmpfs or the ingest header file is missing. Never blocks startup. A `reload mod_lua` re-runs it. |
| `lookup_user_did.lua` | Local testing only | `default_outbound` | Sets `effective_caller_id_number` from `extensions.assigned_did` for a registered user; otherwise a hardcoded default number. |
| `channel_release.lua` | LIVE with trunk outbound | `api_hangup_hook` | Releases the trunk's Redis channel slot. Uses `require("redis_client")`. |
| `api_outbound.lua`, `outbound_api.lua`, `voice_webhook.lua` | Retired | see above | |
| `xml_handler.lua` | Dead | nothing: the `xml-handler-script` param in `lua.conf.xml` is commented out | A dynamic-dialplan stub. |

## Library Reference

### lib/db_client.lua

The only SQL FreeSWITCH runs. Read-only in practice: on West and Central the database is a replica.

| Topic | Detail |
|---|---|
| Driver | `luasql.postgres`, loaded with `package.loadlib()`. |
| Connection | One per script run. Reused within the run, tested with `SELECT 1`, 5 min idle limit, `connect_timeout=5`. Built from `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS`. |
| Target | The zone-local PgBouncer on 6432, in transaction mode: no prepared statements, no session state. |
| Injection safety | Values are interpolated, so every input is validated first: `validate_did()` (digits and `+`, 10-15 digits), `validate_ip()`, `sql_number()`, `sql_string()` / `escape_string()`. A prompt hash must match `^[0-9a-f]{64}$` before it is used. Never interpolate an unvalidated value. |

| Function | Reads | Notes |
|---|---|---|
| `lookup_rcf(did)` | `rcf_numbers` JOIN `customers` | forward_to, customer, `pass_caller_id`, `ring_timeout`, `max_channels`, name, grade. Enabled and active only. |
| `lookup_api_did(did)` | `api_dids` JOIN `customers` | Enabled and active only. |
| `lookup_trunk_did(did)` | `trunk_dids` JOIN `sip_trunks` JOIN `customers` | Enabled and active only. |
| `lookup_voicemail_did(did)` | `number_routing` (voicemail) JOIN `customers` | **Unfiltered.** |
| `lookup_ivr_did(did)` | `ivr_fs_number` JOIN `customers` | **Unfiltered.** Returns the published plan. |
| `resolve_destination(did)` | `number_routing` | **Unfiltered.** The on-net oracle. 0 or 1 row. |
| `fetch_ivr_prompt_hex(sha)` | `ivr_prompt_audio` | Cache misses only. |
| `get_termination_trunks(zone)` | `carrier_trunks` | The termination list, with the pre-64 retry. |
| `lookup_customer_grade(id)` | `customers` | Premium routing on a cross-customer chain. Never connects or reconnects; any failure returns nil. |
| `get_trunk_endpoint_ips(trunk_id)` | `trunk_auth_ips` | Where to deliver a trunk DID call. |
| `lookup_trunk_by_ip(ip)` | `trunk_auth_ips` JOIN `sip_trunks` JOIN `customers` | Trunk outbound fallback auth. |
| `lookup_customer`, `get_customer_tier`, `get_available_tiers` | `customers`, `cps_tiers` | API Calling paths. |
| `lookup_extension_did`, `lookup_did_for_extension` | `extensions` | Local-test paths. |
| `insert_cdr(cdr)` | `cdrs` | Present but not used: CDRs go through `mod_json_cdr` and the API. |

Harness: `tests/lua/db_client_harness.lua`.

### lib/redis_client.lua and lib/redis_cps.lua

Used by `trunk_outbound.lua`, `api_outbound.lua`, `outbound_api.lua`, `channel_release.lua`. Never by `inbound_router.lua`. Every operation fails open: if Redis is unreachable the call proceeds unlimited.

| `redis_client` function | Redis key | Purpose |
|---|---|---|
| `check_prefix(destination)` | `hrp:{prefix}` | Longest-match high-risk prefix. |
| `cps_check(id, limit, prefix)` | `cps:{prefix}:{id}` sorted set | 1 s sliding window. |
| `acquire_channel(trunk_id, max, uuid)` / `release_channel` | `trunk:{id}:calls` set, 2 h TTL | Concurrent-call limit per trunk. |
| `velocity_check(customer_id, cpm, cph, daily, cost)` | `vel:{id}:cpm`, `spend:{id}:{date}` | Calls per minute and daily spend. |
| `get_rcf_cache` / `set_rcf_cache` | `rcf:{did}` | Unused since Redis left the inbound router. |
| `health_check()` | | PING. |

`redis_cps.lua` is the tier-aware CPS layer for API Calling (API tiers 25 / 50 / 100 / 9999 CPS; trunk tiers 5 and 10). It keeps its own Redis connection. `trunk_outbound.lua` stopped using it in 2026-11: its never-written `account:<id>:limits` key left every trunk customer at the 5 CPS default.

Redis keys and scripts: `docker/redis/CLAUDE.md`.

### Other libraries

| Module | Purpose |
|---|---|
| `lib/number_utils.lua` | `to_e164`, `to_10digit`, `classify_destination`. The same normalizer exists in Python (`docker/api/src/utils/phone.py`) and TypeScript (`docker/ui/app/src/utils/phone.ts`); the toll-free NPA set must also match Kamailio's `route[TF_CLASSIFY]` (`tests/test_classify_destination.py`). |
| `lib/json.lua` | Encode and decode for voicemail. Escapes control characters, replaces invalid UTF-8 with U+FFFD, depth-capped. |

## Database Schema Dependencies

Tables and views the scripts read. FreeSWITCH has no grant on the voicemail or IVR base tables; it reads them only through the views.

| Object | Read for |
|---|---|
| `rcf_numbers`, `api_dids`, `trunk_dids`, `sip_trunks`, `customers` | STEP 1 |
| `number_routing` (view: rcf, api, trunk, voicemail [54], ivr [59]) | On-net oracle; voicemail STEP-1 arm |
| `ivr_fs_number` (view, 59), `ivr_prompt_audio` (59) | IVR number, plan, prompt audio |
| `vm_fs_mailbox` (view, 58) | Voicemail mailbox check when East is down |
| `carrier_trunks` (`tier1` since 64) | Termination list |
| `trunk_auth_ips` | Trunk PBX addresses; trunk outbound auth fallback |
| `extensions`, `cps_tiers` | Local-test and API Calling paths |

A column these queries select must exist on the replicas before the script that selects it is pulled. Migrations are applied by hand on the East primary and replicate (`docs/agents/GOTCHAS.md` Gotcha 16, `docker/postgres/CLAUDE.md`).

## Error Handling Patterns

| Pattern | Rule |
|---|---|
| `pcall` | Every external call (SQL, session operations, module loads) is wrapped. A Lua error must never strand a call. |
| Number lookup | Fails closed: DB unreachable → the number is not found → `UNALLOCATED_NUMBER`. |
| On-net resolve | Fails open to the carrier. |
| Termination table | RCF fails open to the legacy loop. Trunk and API 8YY fail closed. |
| Rate limiting (Redis) | Fails open. |
| Product flags | Off unless exactly the enabling value; off means reject, not carrier. |
| `lua_routed=true` | Set when Lua owns the outcome. |
| `continue_on_fail=true` | Lets the next attempt run after a failed bridge. |
| `hangup_after_bridge=true` | Clean teardown when the bridge ends. |
| Optional facts | A missing CDR fact or a failed premium lookup is omitted or defaulted. It never fails the call. |

## Known gaps

| Gap | Where |
|---|---|
| luasocket does not load in production; the TCP pre-check and probably the trunk Redis checks are skipped. | [TCP pre-check](#tcp-pre-check-what-really-happens) |
| Two copies of the pre-check and of `cdr_b_leg_block` must be edited together. | `inbound_router.lua`, `lib/term_trunks.lua`, `trunk_outbound.lua` |
| `vm_box.lua` and `media_leg.lua` each hold the timer and jitter-buffer values. | keep in step |
| Voicemail and IVR system prompts are placeholders. | `sounds/vm/`, `sounds/ivr/` |
| Carrier B rows report `<zone>-fs`, not the node id. | Gotcha 17 |
| The header comment of `inbound_router.lua` and several log lines still say "attempt N/4". | cosmetic |

## History

- 2026-04-29/30 (first multi-VM debugging): gateway dial strings replaced by `sofia/external/…@sbc`. The two-SBC attempt loop and TCP pre-check followed (undated).
- RCF-V1: Redis route cache, fraud prefix check and velocity limiting deleted from `inbound_router.lua`.
- On-net routing: terminators, `number_routing` oracle, in-memory RCF chains (`docs/ONNET_ROUTING_DESIGN.md`).
- 2026-08-27: `SBC_PROXY_IP` becomes the signaling ILB VIP; the pre-check becomes the ILB-bypass detector.
- Undated: table-driven termination from `carrier_trunks` (traffic class added by migration 44), with the legacy loop kept as fallback.
- 2026-09-23: CDR A/B leg split. API Calling retired.
- 2026-09-24: `sofia_session_timeout=1800` on the A-leg; the no-op session-timer exports removed.
- 2026-09: STIR outcome hand-back; RCF From pass-through (off).
- 2026-10: strict toll-free class; `lib/term_trunks.lua` extracted; trunk/API 8YY egress.
- 2026-10-23: encrypted voicemail (`terminate_vvm`).
- 2026-10-25: Visual IVR (`terminate_ivr`, `run_onnet_chain` extracted); voicemail outage spool; a reached phone is never re-dialed (`far_end_final`).
- 2026-10-30: attempt cap removed; Verizon rows VIP-only.
- 2026-11: premium traffic pattern (migrations 63-65), cache key `term_trunks2_<zone>`; trunk CPS moved to the per-trunk check.
- 2026-11-06: luasocket gap found.
