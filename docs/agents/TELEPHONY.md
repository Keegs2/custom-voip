# Telephony guide

How a call crosses the platform: carriers, the Kamailio SBC, FreeSWITCH and the database, and the rules that hold across them.

## Start here

**What it covers**

- The call path, hop by hop, with the file that implements each hop.
- The rules that span components (SBC ↔ FreeSWITCH ↔ carrier). Each rule is here because breaking it caused an outage.
- Carriers, trunks, timers and what is LIVE, dark or planned.
- Detail that belongs to one component lives in that component's guide; this guide states the rule and links to it.

**The call path (RCF, inbound then forwarded)**

| # | Hop | Implemented in |
|---|---|---|
| 1 | The carrier sends the INVITE to one of the three zone NLB VIPs, UDP 5060. Carriers spread calls across the VIPs themselves. | Carrier side; VIPs in `docs/agents/GCP.md` |
| 2 | The zone NLB delivers it to the ACTIVE SBC. | GCP failover backends; health from `event_route[xhttp:request]` in `docker/kamailio/kamailio.cfg` |
| 3 | Kamailio: trust, toll-free class check, dedup, CPS, Record-Route, strip and stamp headers, capture STIR Identity. | `request_route` in `docker/kamailio/kamailio.cfg` |
| 4 | Kamailio dispatches to the ACTIVE FreeSWITCH on `:5080`. | `route[DISPATCH]`, `docker/kamailio/dispatcher.list` group 1 |
| 5 | FreeSWITCH dialplan starts the Lua router. | `docker/freeswitch/conf/dialplan/public.xml` → `docker/freeswitch/scripts/inbound_router.lua` |
| 6 | DID lookup on the zone's database: rcf → api → trunk → voicemail → ivr, first match wins. | `lookup_*` in `inbound_router.lua`, `docker/freeswitch/scripts/lib/db_client.lua` |
| 7 | On-net check: is `forward_to` a number we own? Then deliver internally, no carrier. | `run_onnet_chain()` in `inbound_router.lua`, view `number_routing` (`docker/postgres/init/22_number_routing.sql`, replaced by 54 and 59) |
| 8 | Off-net: build the ordered trunk list for the zone and the destination's traffic class. | `docker/freeswitch/scripts/lib/term_trunks.lua`, table `carrier_trunks` |
| 9 | FreeSWITCH bridges `sofia/external/<dest>@<SBC>:5060` with `X-Carrier-IP`, one attempt after another. | `terminate_rcf()` in `inbound_router.lua`; profile `docker/freeswitch/conf/sofia/external.xml` (`:5090`) |
| 10 | Kamailio validates `X-Carrier-IP`, hides the topology, signs STIR and relays to the carrier. | `route[TO_CARRIER]` in `docker/kamailio/kamailio.cfg` |

```
Carrier (Bandwidth / Sinch)
   |  INVITE -> zone NLB VIP :5060/udp
   v
External NLB (pass-through) ---> ACTIVE SBC (Kamailio)        standby SBC: same config, no traffic
   |                              request_route -> route[DISPATCH]
   v
ACTIVE FreeSWITCH :5080 (internal profile)                     FS-2: hot standby
   |  inbound_router.lua: DID lookup -> on-net chain -> trunk list
   |
   |  B-leg from :5090 (external profile) to the SIGNALING VIP (internal ILB -> ACTIVE SBC)
   v
ACTIVE SBC (Kamailio) route[TO_CARRIER] ---> carrier PoP ---> PSTN

RTP: carrier <-> FreeSWITCH public IP directly. Never through the NLB or Kamailio.
```

**Rules that must never be broken**

| Rule | Why | Detail |
|---|---|---|
| Every VM that sends SIP or RTP is on a subnet outside Cloud NAT or carries the `bypass-vpn` tag. | Cloud NAT replaces the VM's public IP; the carrier drops media that does not match the SDP. | [Cloud NAT](#gcp-cloud-nat-breaks-voip) |
| FreeSWITCH never sends to the external NLB VIP. It targets the internal signaling VIP, with SBC-1's direct IP as fallback. | The external NLB is pass-through; the reply comes from the SBC's own IP and FreeSWITCH rejects it. | [NLB asymmetry](#the-external-nlb-is-inbound-only) |
| Carrier in-dialog requests are never given to `loose_route()`. | R-URI is our own VIP; rr destroys the route set and BYEs loop into 481/408. | [Record-Route](#double-record-route-and-stateless-in-dialog-dispatch) |
| FreeSWITCH owns carrier failover. Use `progress_timeout`, never `originate_timeout`, on a bridge attempt. | `originate_timeout` caps time to answer and cancels a phone that is still ringing. | [Failover loop](#sbc-and-carrier-failover) |
| A phone that rang or was busy is never dialed again on the next trunk. | The same phone rang up to 8 times, and a 503 made the originating carrier retry elsewhere. | [Failover loop](#sbc-and-carrier-failover) |
| Toll-free (8YY) termination fails closed: only `tollfree` trunks, never Bandwidth. | Contract and cost; enforced in FreeSWITCH and again in Kamailio. | [Carriers](#carriers-and-trunks) |
| Every `carrier_trunks` lookup by IP filters `direction`. | One Sinch IP carries an inbound trunk and an outbound trunk. | [Sinch](#sinch-behaviours) |
| Session timers: Kamailio normalises carrier replies only; FreeSWITCH's own replies are never rewritten. | Rewriting them cut every Sinch-originated call at about 108 s. | [Session timers](#session-timers) |
| No Redis client in `inbound_router.lua`. | The redis-lua library is unsafe in mod_lua's threading model. | [FreeSWITCH media and Lua](#freeswitch-media-handling) |
| Never say "100% signed" or present a drill result as measured. | Signing fails open by design; the failover drills were never logged. | [STIR/SHAKEN](#stirshaken-current-state), [SBC pair](#activestandby-sbc-pair) |

**Read next**

| Task | Go to |
|---|---|
| Change SBC routing, headers, dispatcher, env switches | `docker/kamailio/CLAUDE.md` (request-path table at the top) |
| Change RCF routing, on-net logic, the attempt loop, CDR variables | `docker/freeswitch/scripts/CLAUDE.md` |
| Change sofia profiles, modules, the FreeSWITCH image | `docker/freeswitch/CLAUDE.md`, `docker/freeswitch/conf/CLAUDE.md` |
| Add or change a carrier trunk | [Carriers and trunks](#carriers-and-trunks), then `docker/kamailio/CLAUDE.md` §9 |
| Add a product whose numbers can be an on-net terminal | [On-net routing](#on-net-internal-routing), `docs/ONNET_ROUTING_DESIGN.md` |
| STIR/SHAKEN at the SBC, in full | `docker/kamailio/docs/STIR.md` |
| Verizon mode at the SBC (dark) | `docker/kamailio/docs/VERIZON.md` |
| Read a SIP trace | `docker/homer/CLAUDE.md` |
| IPs per VM, VIPs, firewall | `docs/agents/GCP.md` |
| Env variables per VM role | `docs/agents/ENVIRONMENT.md` |
| Deploy, restart, drain | `docs/agents/DEPLOY.md`, `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md`, `docs/FS_MEDIA_HA_RUNBOOK.md` |
| Numbered gotchas ("Gotcha 15") | `docs/agents/GOTCHAS.md` |

## State of each feature

"LIVE" for anything on the VMs is the owner's record (root guide, `PRODUCTION_ARCHITECTURE.md`); the repo cannot show it. "In code" is what this branch shows.

| Feature | State | Since | Where to check the real state |
|---|---|---|---|
| Three zones (East, West, Central), each self-contained | LIVE | 2026-07-23 | `docs/agents/GCP.md` |
| Active/standby SBC pair + signaling VIP | LIVE, all zones | 2026-08-27 | drills not logged (`PRODUCTION_ARCHITECTURE.md` §12 #14) |
| FreeSWITCH active/standby (FS-2 hot standby) | LIVE, all zones | 2026-08-31 | `kamcmd dispatcher.list` group 1 |
| Table-driven termination (`carrier_trunks`, `X-Carrier-IP`) | LIVE | 2026-10 | CDR variable `term_trunks_source` (`db` or `fallback`) |
| Sinch long-distance + toll-free termination (`atlanta-ld`, `denver-tf`) | Seeded `enabled=true` (migration 44) | 2026-10 | table `carrier_trunks` |
| Sinch **redundant** termination (`denver-ld`, `atlanta-tf`) | Seeded `enabled=false` (migration 53) until Sinch confirms the trunk groups | 2026-10-23 | table `carrier_trunks`, view `carrier_trunk_health.trunk_enabled`. The migration is not the live state. |
| Sinch toll-free origination (8XX-T) | LIVE on test numbers only | 2026-10-15 | `TF_TEST_TNS` in the SBC `.env` |
| Premium traffic pattern (Tier 1 trunks first) | In code (migrations 63-65) | 2026-11 | `scripts/db/check_migrations.sql` |
| STIR/SHAKEN signing | LIVE; fails open | — | `cdrs.stir_eff_actual` mix |
| STIR/SHAKEN own-crypto inbound verify | dark (`STIR_SHAKEN_VERIFY` off; canary pending) | — | SBC `.env` |
| Peer reply hand-off (`SBC_PEER_INTERNAL_IP`) | In code, default off; a prerequisite for Verizon mode | 2026-10 | standby `kamcmd dispatcher.list` group 10 |
| `VIP_EGRESS` | In code, default off | 2026-10 | SBC `.env` |
| Verizon IPsec trunks | dark: gateways built, no tunnels, no routes, no traffic; SBC code compiled out unless `VERIZON_*` is set; `carrier_trunks` rows seeded disabled with placeholder IPs (migration 62) | 2026-10-30 | `docker/kamailio/docs/VERIZON.md` (SBC side), `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` |
| RCF From pass-through (`RCF_FROM_PASSTHROUGH`) | dark, default off; per-PoP canary pending | — | media VM `.env` |
| DNS steering (Infoblox DTC for `crag.granitevoip.com`, later `orig.granitevoip.com`) | planned; no DNS config in this repo; the request to the DNS team is outstanding | — | `docs/INFOBLOX_DTC_CRAG_DNS_ASK.md` |
| FreeSWITCH → SBC TCP pre-check | **In code but not working in production** (luasocket does not load) | found 2026-11-06 | [Known gaps](#known-gaps) |
| API Calling | retired 2026-09-23 (`API_CALLING_ENABLED` off) | | calls to an API DID are rejected 603 |

## On-net (internal) routing

When a forwarded or dialed destination is a number the platform owns, FreeSWITCH delivers the call to that number's own product handler. It does not go out through a carrier and back in. Design: `docs/ONNET_ROUTING_DESIGN.md`.

| Part | What | Where |
|---|---|---|
| Oracle | View `number_routing`: one `UNION ALL` over `rcf_numbers`, `api_dids`, `trunk_dids`, `voicemail_boxes` and the IVR numbers, joined to `customers`. | `docker/postgres/init/22_number_routing.sql`; replaced by `54_voicemail.sql` (voicemail arm) and `59_ivr.sql` (ivr arm) |
| Resolver | `resolve_destination(did)`: one indexed point lookup, 0 or 1 row. | `docker/freeswitch/scripts/lib/db_client.lua` |
| Chain | `run_onnet_chain()`: resolves RCF → RCF forwards in memory, DB lookups only, no SIP per hop. | `docker/freeswitch/scripts/inbound_router.lua` |
| Terminators | `terminate_rcf`, `terminate_api`, `terminate_trunk`, `terminate_vvm`, `terminate_ivr`, dispatched through the `TERMINATORS` map. | `inbound_router.lua` |

Rules:

- **The view is unfiltered on enabled/active.** The resolver must tell "not ours" (0 rows → carrier path) from "ours but disabled or suspended" (row present → hard reject).
- **Exactly one carrier B-leg per call**, and only if the terminal is off-net PSTN.
- **Hard rejects never fall back to a carrier.**

  | Case | Hangup cause | SIP |
  |---|---|---|
  | Terminal disabled or suspended; API DID while API Calling is retired; IVR DID while `IVR_ENABLED` is off | `CALL_REJECTED` | 603 |
  | Loop (a number visited twice) or more than 5 hops (`MAX_HOPS`) | `EXCHANGE_ROUTING_ERROR` | 483 |

  The router sets `lua_routed=true` so the dialplan does not mask the cause with 404.
- **Billing:** one CDR records both parties. `customer_id` is the terminal (so `rate_cdr()` is unchanged); `origin_customer_id`, `terminating_customer_id`, `on_net`, `on_net_hops` come from `docker/postgres/init/23_onnet_cdr_columns.sql`.
- **Caller ID:** each DID's `pass_caller_id` is honoured across the chain; the last `false` hop wins. The outbound From stays the terminal DID (carrier authentication).
- **Adding a product:** add an arm to `number_routing` and a terminator. Detection is not rewritten. Arms must keep the `customer_id`, `product_name`, `product_enabled` and `forward_to` semantics, because the API reads "a customer's numbers" from the same view (`docker/api/src/services/customer_numbers.py`).
- On-net delivery is a routing and billing optimisation. It changes nothing a customer sees.

## GCP Cloud NAT breaks VoIP

- **What breaks:** the carrier drops all RTP and SIP from a VM.
- **Why:** Cloud NAT on a subnet overrides the VM's 1:1 external IP with a NAT pool address. The source no longer matches the address negotiated in SDP. Found 2026-04-29/30 on the `default` subnet.
- **The rule:** every VM that sends or receives SIP or RTP is either on a subnet that is not in any Cloud NAT router (the media VMs use the dedicated `voip-media*` subnets), or carries the `bypass-vpn` network tag (the SBCs). No exceptions. The same holds for the Verizon gateway subnets.
- **Where:** GCP configuration, hand-managed; inventory in `docs/agents/GCP.md`.

## The external NLB is inbound only

- **What breaks:** a FreeSWITCH B-leg INVITE sent to the external NLB VIP gets its reply from the SBC's own IP, not the VIP. FreeSWITCH rejects it.
- **Why:** the GCE network load balancer is pass-through, not a proxy. Inside the VPC the path is asymmetric.
- **The rule:**
  - Carriers → external NLB VIP → active SBC.
  - FreeSWITCH → `SBC_PROXY_IP` = the zone's **internal signaling VIP** (an internal pass-through load balancer with failover backends; symmetric by design).
  - Fallback: `SBC_PROXY_IP_FAILOVER` = SBC-1's direct VPC IP.
- **Where:** `docker/freeswitch/scripts/inbound_router.lua` (reads both variables), `docker-compose.media.yml`; the SBC side is `SBC_SIGNALING_VIP` in `docker/kamailio/CLAUDE.md` §3.2.

## Double Record-Route and stateless in-dialog dispatch

Both legs carry two Record-Route entries, written by `record_route_preset()` in `docker/kamailio/kamailio.cfg`:

```
Record-Route: <sip:NLB_VIP:5060;fs=509x;lr>                  outer: what the carrier sees
Record-Route: <sip:SIGNALING_VIP:5060;r2=on;fs=509x;lr>      inner: what FreeSWITCH sees

fs=5080  A-leg (FreeSWITCH internal profile)     fs=5090  B-leg (external profile)
fsn=1|2  which FreeSWITCH owns the call (added when the zone has FS-2)
```

| Direction | How it is routed | Why |
|---|---|---|
| FreeSWITCH → carrier (ACK, BYE, re-INVITE) | `loose_route()`. `;r2=on` on the inner entry makes it consume both own Routes in one pass and send from the VIP socket. | Without `r2` the leftover VIP Route sends the request to the SBC's own loopback and adds a second Via. |
| Carrier → FreeSWITCH | **Never `loose_route()`.** `route[WITHINDIALOG]` intercepts it first and sends it straight to FreeSWITCH. The profile port comes from the `;fs=` marker the carrier echoes back. | Topology hiding makes the R-URI our own VIP. With a Route header present, rr runs its strict-router recovery, sends the request to itself and breaks the route set: BYE → 481/408. |

- Because the port and the FreeSWITCH node are in the request itself, **either SBC can route any carrier in-dialog request with no dialog state**. This is what lets established calls survive an SBC flip.
- Requirements on the SBC: `alias=` for the inner address, and `SBC_INTERNAL_IP` / `SBC_SIGNALING_VIP` set per SBC.
- The presets: `docker/kamailio/CLAUDE.md` §8.7. Full analysis, the failed earlier designs and the live test matrix: `docker/kamailio/docs/INDIALOG.md` (§8.10 of the Kamailio guide).

## SBC and carrier failover

FreeSWITCH runs the failover loop. Kamailio only executes the choice.

**Where:** `terminate_rcf()` in `docker/freeswitch/scripts/inbound_router.lua`; shared selection in `docker/freeswitch/scripts/lib/term_trunks.lua` (also used by `trunk_outbound.lua` and `api_outbound.lua` for 8YY); Kamailio side `route[TO_CARRIER]` Step 1a (`docker/kamailio/CLAUDE.md` §4.3).

**1. The trunk list**

```sql
SELECT carrier, pop, host(source_ip) AS term_ip, traffic_class, tier1,
       COALESCE(priority_<zone>, priority) AS eff_priority
FROM carrier_trunks
WHERE direction IN ('outbound','both') AND enabled = true
ORDER BY eff_priority, id
```

| Property | Value |
|---|---|
| Zone | `FS_ZONE` selects the `priority_<zone>` column. |
| Cache | 60 s, process-wide (FreeSWITCH global variable `term_trunks2_<zone>`). Disabling a trunk in TED takes effect in about 60 s, no redeploy. |
| Class filter, per call | Long distance: `any` and `ld` rows. NANP 8YY: **only** `tollfree` rows; none → `NO_ROUTE_DESTINATION`. |
| Premium customers (`traffic_grade`) | Tier 1 rows first, then the rest; a launched non-Tier-1 attempt sets `term_premium_fallback=1` (migrations 63-65). |
| Size | No per-call cap (removed 2026-10-30, owner decision). Bounded only by the 16-row cache. |
| Attempts | Trunk-major: each trunk × {`SBC_PROXY_IP`, `SBC_PROXY_IP_FAILOVER`}. `carrier='verizon'` rows get the `SBC_PROXY_IP` attempt only. |
| Headers per attempt | `X-Carrier-IP`, `X-Carrier-Label`. |

- Kamailio validates `X-Carrier-IP` against an enabled outbound row and sets flags 8+9, so it does **not** flip carriers itself. The negative reply returns to FreeSWITCH's loop.
- Why Verizon rows skip the direct-IP attempt: Verizon replies always land on the active SBC; a direct-IP attempt could never see its reply, and the SBC answers it 503 at once.

**2. The legacy fallback (4 attempts)**

- Runs when the DB errors, there are zero usable rows, the cache entry cannot be parsed, or `term_trunks.lua` fails to load.
- Order: `SBC_PROXY_IP`+primary → `SBC_PROXY_IP_FAILOVER`+primary → `SBC_PROXY_IP`+secondary → `SBC_PROXY_IP_FAILOVER`+secondary.
- It sends the `X-Carrier` enum, which Kamailio maps to this zone's Bandwidth PoPs. Kamailio's own `failure_route[CARRIER_FAILURE]` flip applies to these legs.
- It is class-blind and can send 8YY to Bandwidth. That is a deliberate fail-open for RCF. Trunk and API 8YY fail closed instead.
- The CDR variable `term_trunks_source` records which path ran.

**3. Timers and limits**

| Timer | Value | Meaning | Where |
|---|---|---|---|
| `progress_timeout` | 10 s (`BRIDGE_PROGRESS_TIMEOUT`) | Bound on carrier post-dial delay for one attempt: time to the first 180/183. After that the call rings up to `call_timeout`. | `inbound_router.lua` |
| `call_timeout` | the DID's `ring_timeout`, default 30 s | Ring time | `inbound_router.lua` |
| TCP pre-check | 1 s connect; cached 30 s up / 10 s down | Skip an unreachable SBC target without launching a B-leg | `inbound_router.lua`, `term_trunks.lua`. **Not working in production**, see [Known gaps](#known-gaps). |
| Trunk list cache | 60 s | | `term_trunks.lua` |
| Dispatcher probe | every 5 s, 3 failures → down, 3 successes → up | FreeSWITCH and carrier health at the SBC | `docker/kamailio/kamailio.cfg` |
| NLB / ILB health check | 5 s interval, 2 failures: about 10-12 s to flip | SBC failover | GCP (`docs/agents/GCP.md`) |
| Kamailio `fr_inv_timer` | 120 s | INVITE final-response timer at the SBC | `kamailio.cfg` |
| Carrier duplicate window (`bw_dedup`) | 3 s | | `kamailio.cfg` |
| Session-Expires offered to carriers | 1800 s, `Min-SE` 90 | | `route[TO_CARRIER]` |
| A-leg session timer | 1800 s (`sofia_session_timeout`) | | `inbound_router.lua`, `trunk_outbound.lua` |
| RTP keepalive | 15 s (`rtp-keepalive-sec`) | Keeps the GCE UDP pinhole open | `docker/freeswitch/conf/sofia/internal.xml`, `external.xml` |
| RTP timeout / hold timeout | 60 s / 1800 s | | same files |
| Kamailio dialog timeout | 7200 s | Ghost-entry bound, not a call limit | `kamailio.cfg` |

- Worst-case post-dial delay over a fully failing sweep = launched attempts × 10 s.
- **Never use `originate_timeout` here.** It caps the total time to answer, ring time included, and cancels forwarded calls that are still ringing.

**4. A reached phone is never re-dialed (2026-10-25)**

- What broke: an unanswered or busy phone was dialed again on every remaining route (up to 8 times), and the final 503 made the originating carrier retry the call elsewhere.
- The rule (`far_end_final()` in `inbound_router.lua`): the loop stops and returns the cause to the caller when
  - the attempt rang to the end unanswered (`NO_ANSWER` with a ring time longer than the post-dial-delay bound), or
  - the phone's network ended the ringing with 480 after more than that bound, or
  - the phone was busy (486).
- A 503 or any other route or carrier failure always moves to the next trunk.
- Test harness: `tests/lua/onnet_router_harness.lua` cases 7b-7k.

**5. What the pre-check is for**

- `SBC_PROXY_IP` is the signaling VIP, which always leads to the active SBC. The pre-check is therefore the **ILB-bypass detector**: if the ILB goes dark, attempts move to SBC-1 direct.
- It does not make SBC failover sub-second. A dead active SBC is handled by the NLB/ILB flip (about 10-12 s). Until then both targets lead to the dead SBC.

## SIP header handling at the SBC

The rules, each with its reason. Detail and code sites: `docker/kamailio/CLAUDE.md` §8.1 to §8.4, §8.8.

| Rule | What breaks otherwise |
|---|---|
| Leave FreeSWITCH's Via in place (two Vias is valid). Never `subst()` or remove it. | tm re-applies `;received=`/`;rport=` after the script; the leftover text merges into the next header. |
| In `route[TO_CARRIER]`, Record-Route comes after `msg_apply_changes()`. | `msg_apply_changes()` fails silently and all header cleanup is ignored. |
| Contact is re-added before `msg_apply_changes()`. | No dialog is created: ACK routing breaks, BYE returns 404. |
| NAT detection never runs on FreeSWITCH traffic. | `force_rport()` leaks private IPs into Via; `fix_nated_contact()` overwrites FreeSWITCH's Contact. |
| topoh stays disabled; hiding is explicit `remove_hf()` / `append_hf()` / SDP `subst_body()`. | topoh adds `TH=` markers that conflict with the manual cleanup. |
| Internal `X-` headers are stripped at every ingress before they are stamped, and before any leg reaches a carrier. | mod_sofia keeps the first copy of a repeated header, so a sender's copy would be trusted. |

Headers between FreeSWITCH and Kamailio (never sent to a carrier):

| Header | Direction | Meaning |
|---|---|---|
| `X-Carrier-IP`, `X-Carrier-Label` | FS → SBC | Table-driven trunk choice. |
| `X-Carrier` | FS → SBC | Legacy enum: `primary`, `secondary`, `tc1`, `tc2`, `tc4`. |
| `X-PBX-Dest` | FS → SBC | Deliver this leg to a customer PBX IP. |
| `X-Original-CID`, `X-Original-CID-Name`, `X-From-Name` | FS → SBC | Caller ID to present (PAI, display name). |
| `X-Attestation`, `X-In-Identity` | FS → SBC (and SBC → FS at ingress for `X-In-Identity`) | STIR intent and the preserved inbound Identity chain. |
| `X-CID` | FS → SBC → carrier leg | A-leg Call-ID for Homer correlation. |
| `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels` | SBC → FS | Set only by customer trunk authentication. |
| `X-Inbound-Carrier`, `X-Inbound-PoP`, `X-Inbound-TC` | SBC → FS | Which carrier and PoP delivered the call; becomes `inbound_carrier` / `inbound_carrier_pop` in CDRs (default `bandwidth` / empty). |
| `X-Verstat`, `X-Verstat-Source`, `X-Inbound-Attest` | SBC → FS | Inbound STIR result. |
| `X-Stir-Outcome` | SBC → FS, on replies | The Identity set Kamailio really sent. |
| `X-SBC-ID` | SBC → FS | Which SBC handled the leg. |

## Session timers

- **What breaks (1):** Bandwidth sometimes answers `Session-Expires: 30`, below the RFC 4028 minimum of 90. FreeSWITCH ignores it, arms no refresh, and Bandwidth ends the call after 30 s.
- **What breaks (2):** rewriting FreeSWITCH's own A-leg answer. FreeSWITCH said 120, Kamailio told the carrier 1800, and FreeSWITCH's real timer cut every Sinch-originated call at about 108 s (fixed 2026-09-24).

| Leg | Who sets the timer | Rule |
|---|---|---|
| B-leg INVITE (FS → carrier) | Kamailio `route[TO_CARRIER]` | Adds `Session-Expires: 1800;refresher=uac` + `Min-SE: 90`. FreeSWITCH's external profile emits none. |
| Carrier replies | Kamailio `onreply_route[REPLY_HANDLER]` | Below 90, unparseable or above 1800 → `1800;refresher=uac`. 90 to 1800 → kept, never raised. Always `refresher=uac` (= FreeSWITCH). |
| FreeSWITCH's own replies | nobody | Never rewritten. |
| A-leg (carrier or PBX → FS) | `set_var("sofia_session_timeout", "1800")` at the top of `inbound_router.lua` and `trunk_outbound.lua` | The only per-call knob mod_sofia reads. Set, not exported, before any answer or bridge. |
| Carrier 422 | Kamailio `failure_route[CARRIER_FAILURE]` | One retry with `Session-Expires: 3600`, `Min-SE: 900`. |

Traps on the FreeSWITCH side:

- The profile parameter `sip-session-timeout` and the dial-string variables `sip_session_timeout`, `sip_minimum_session_expires`, `enable_timer` are **not read** by mod_sofia. They are inert.
- Do not "fix" the profile parameter name to `session-timeout`: `aggressive-nat-detection` on the internal profile would still force 90 (raised to 120 by sofia-sip) and calls would cut at about 81 s.
- Why "never raise": FreeSWITCH refreshes at half the interval it is told. Told 1800 for a carrier's 600, it refreshes at about 900 s, after the carrier expired the session.

Detail: `docker/kamailio/CLAUDE.md` §4.9 and §8.6; `docker/freeswitch/scripts/CLAUDE.md`.

## Carriers and trunks

| Carrier | Role |
|---|---|
| Bandwidth | Origination; all long-distance termination, first in priority. |
| Sinch | Origination (Denver, Chicago, and the 8XX-T toll-free origination trunks). The **only** toll-free (8YY) termination carrier. Backup long-distance termination. |
| Verizon | Dark. Planned origination and termination over IPsec. |

Termination and origination trunks. Seed values are from the migrations in `docker/postgres/init/`; **the live values are in the `carrier_trunks` table** (managed in TED).

| carrier / pop | IP | Direction / class | Priority (seed) | Seeded enabled | Kamailio dispatcher group | Migration |
|---|---|---|---|---|---|---|
| `bandwidth/dallas` (TC4) | 67.231.2.12 | both / any | 10 (West 20) | yes | 2 | 40, 42 |
| `bandwidth/la` (TC4) | 216.82.238.134 | both / any | 20 (West 10) | yes | 3 | 40, 42 |
| `sinch/denver` (TG DNVTCOZIGR2_3278) | 206.146.100.24 | inbound | — | yes | 6 | 40 |
| `sinch/chicago` (TG CHCGIL24GR4_7412) | 206.146.101.39 | inbound | — | yes | 7 | 40 |
| `sinch/atlanta-ld` (TG ATLNGAQSGR2_7214) | 206.146.98.26 | outbound / `ld` | 30 | yes | 8 | 44 |
| `sinch/denver-tf` (TG DNVTCOZIGR2_3282) | 206.146.100.26 | outbound / `tollfree` | 40 | yes | 9 | 44 |
| `sinch/denver-ld` (redundant) | 206.146.100.25 | outbound / `ld` | 35 | **no** | 11 | 53 |
| `sinch/atlanta-tf` (redundant) | 206.146.98.25 | outbound / `tollfree` | 45 | **no** | 12 | 53 |
| `sinch/atlanta-tf-orig` (TG ATLNGAQSGR2_7284) | 206.146.98.25 | inbound / `tollfree` | — | yes | none (passive health) | 52 |
| `sinch/denver-tf-orig` (TG DNVTCOZIGR2_3327) | 206.146.100.25 | inbound / `tollfree` | — | yes | none (passive health) | 52 |
| `verizon/<zone>` | placeholder `192.0.2.x` | outbound / `ld` | 50-52 | **no** | 13 (Verizon mode only) | 62 |

- Long-distance order today: nearest Bandwidth PoP, the other Bandwidth PoP, Sinch `atlanta-ld`, then Sinch `denver-ld` once enabled.
- 8YY order: Sinch `denver-tf`, then `atlanta-tf` once enabled. Nothing else.
- Other dispatcher groups: 1 = FreeSWITCH, 4 and 5 = Bandwidth TC1 / TC2 (trusted, probed, in-trunk failover targets for legacy legs), 10 = peer SBC. The full table is in `docker/kamailio/CLAUDE.md` §5.
- Enabling a redundant Sinch row is an `UPDATE carrier_trunks SET enabled=true, trunk_group='<TG>'` on the primary; the exact statements are in the header of `docker/postgres/init/53_sinch_redundant_termination.sql`.
- Open: the Sinch termination sign-off (PCAP matrix) (`PRODUCTION_ARCHITECTURE.md` §12 #7).

**Adding a carrier at runtime (no redeploy).** A `carrier_trunks` row is enough: an `inbound`/`both` row is admitted by Kamailio's `route[CARRIER_TRUST]` per INVITE; an `outbound`/`both` row joins FreeSWITCH's attempt list within 60 s. DB-trusted carriers fail closed when the database is down; static carriers are unaffected. Steps and limits: `docker/kamailio/CLAUDE.md` §4.6.1 and §9.

### Bandwidth behaviours

Carrier behaviour is from production observation (2026-04 onward), not from code.

- **Duplicate INVITEs.** Bandwidth sends the same inbound call from several edge proxies at once (different source IPs and Call-IDs, same From/To). Kamailio answers duplicates `482` from the `bw_dedup` table (key From-user::To-user, 3 s).
- **PoPs.** TC4 Dallas 67.231.2.12 and Los Angeles 216.82.238.134. East and Central try Dallas first, West tries LA first. The order is set twice and must agree: `BANDWIDTH_PRIMARY_IP` / `_SECONDARY_IP` on the SBCs (legacy enum) and the `carrier_trunks` priorities (migration 42).
- **`Session-Expires: 30`** in 200 OK: see [Session timers](#session-timers).
- **422** (Session Interval Too Small): Kamailio retries once with 3600/900.
- **5xx on legacy `X-Carrier` legs only:** on 500/503/408/480/404 Kamailio flips to the other IP of the same trunk config (flag 8), then to TC4 (flag 9). Table-driven legs return the reply to FreeSWITCH instead.
- **CPS backstop:** `BW_CPS_LIMIT` per source IP (`bw_cps`), 503 + `Retry-After` when exceeded. Applies to every static carrier.
- **Zero inbound RTP on a small share of answered B-legs** was observed in the 2026-11-06 maintenance window (owner's notes); no code handles it and no ticket is recorded in the repo.

### Sinch behaviours

- **Sinch picks the trunk group from our source IP.**
  - Origination trunk groups know our three zone VIPs.
  - Termination trunk groups know the 6 SBC public IPs.
  - So termination INVITEs and OPTIONS to Sinch always leave from the SBC's own public IP, never the VIP. `VIP_EGRESS` applies to Bandwidth destinations only.
- **Same IP, two trunks (`.25`).** 206.146.98.25 and 206.146.100.25 each carry an inbound 8XX-T origination trunk and an outbound redundant termination trunk.
  - `carrier_trunks` allows one ingress row and one egress row per IP (partial unique indexes, migration 53).
  - **Every lookup by IP filters direction:** `CARRIER_TRUST` uses `inbound`/`both`; `X-Carrier-IP` validation and FreeSWITCH selection use `outbound`/`both`.
- **Origination trunks answer `500` to OPTIONS** as their standard reply. `500` counts as alive in the dispatcher (since 2026-09-02).
- **Sinch is the session refresher** on calls it originates, which is why the 108 s cut hit only Sinch-originated calls.
- **Dedup and CPS are carrier-generic.** Sinch uses the same `bw_dedup` and `bw_cps` as Bandwidth.
- **Attribution.** Kamailio stamps `X-Inbound-Carrier` / `X-Inbound-PoP` after stripping any copy from the wire. `X-Inbound-TC` is `tc4` for Sinch sources: the forwarded leg follows the normal `carrier_trunks` order.
- **Toll-free origination (8XX-T).** Static trust, no OPTIONS probe. `TF_INGRESS_ENFORCE` (default on) admits only 8YY R-URIs from those trunks and rejects 8YY from every other carrier with 404. `TF_TEST_TNS` exempts listed non-8YY test numbers. Detail: `docker/kamailio/CLAUDE.md` §4.6.2; runbook `docs/runbooks/SINCH_TF_ORIGINATION_RUNBOOK.md`.
- **The 8YY number set** is defined in three places that must change together: Kamailio `route[TF_CLASSIFY]`, `docker/freeswitch/scripts/lib/number_utils.lua` (`TOLLFREE_NPAS`) and `lib/term_trunks.lua` (`TOLLFREE_NPAS_FALLBACK`). `tests/test_classify_destination.py` pins them.

## STIR/SHAKEN current state

Detail: `docker/kamailio/docs/STIR.md` (§8.13 and §8.14 of the Kamailio guide; the rules are also in `docker/kamailio/CLAUDE.md`), `PRODUCTION_ARCHITECTURE.md` §7. Plan: `docs/STIR_SHAKEN_IMPLEMENTATION_PLAN.md`.

- **Signing happens at the SBC**, on carrier-bound legs only (`route[TO_CARRIER]` Step 8.5, Kamailio `secsipid`).

  | Call | What goes on the wire |
  |---|---|
  | Trunk or API origination | Our PASSporT, attestation A (B when the caller DID is not ours) |
  | RCF pass-through forward of a signed call | The inbound chain once + our `div` PASSporT |
  | Masked forward (`STIR_MASKED_REORIG`, default on) | A fresh PASSporT at A; the chain is dropped |
  | Forward of an unsigned inbound call | Our PASSporT at C |

- **Kamailio owns the Identity header at every egress.** It removes every FreeSWITCH copy and composes the set itself, with signing on or off.
- **Signing fails open by design.** Any failure relays the call unsigned. `STIR_SHAKEN_SIGN` defaults to off in code; production sets it on together with the key overlay (`docs/agents/GOTCHAS.md`, Gotcha 15). A recreate without the overlay left calls unsigned from 2026-10-15 to 10-23.
- **Certificate:** SHAKEN leaf, SPC 8052. It expires 2027-05-08; renew around 2027-04-01. x5u `https://fs-cert.granitevoip.com/stir/8052-2026.pem`, served by `docker-compose.x5u.yml` from `infra/stir/`.
- **Per-call outcome.** Kamailio returns the set it really sent as `X-Stir-Outcome`. It is stored in `cdrs.stir_outcome` / `stir_eff_actual` (migration 47) and the UI badge prefers it over intent. Check the signed mix there after any SBC recreate.
- **Inbound verification.** Own-crypto verify is deployed dark (`STIR_SHAKEN_VERIFY` off; canary pending). Today's inbound attestation and verstat come from the carrier's headers (`P-Attestation-Indicator`, PAI `verstat`). The trust-bundle pipeline is live (`docs/STIR_TRUST_BUNDLE_RUNBOOK.md`).

## FreeSWITCH media handling

Owned by `docker/freeswitch/CLAUDE.md` and `docker/freeswitch/scripts/CLAUDE.md`. The cross-component rules:

| Rule | Why |
|---|---|
| Default media mode on the RCF path: no `proxy_media`, no `sip_enable_soa=false`. | `proxy_media` was a workaround for the Cloud NAT problem and was removed once that was fixed. The duplicate SDP answer in 200 OK is cosmetic. |
| 183 with SDP passes through. | PSTN ringback and early media need it; default media mode handles it. |
| Bridges use `sofia/external/<dest>@<SBC>:5060` plus a carrier header. Never `sofia/gateway/...`. | The gateway syntax produced corrupt Contact headers (`sip:gw+carrier_primary@…`). |
| Two sofia profiles: internal `:5080` receives, external `:5090` sends. | The internal profile does not apply `ext-sip-ip` to outbound Via/Contact. |
| `local-network-acl=loopback.auto` on both profiles. | Otherwise a private peer is treated as local and SDP carries the private IP. |
| Never start FreeSWITCH with `-nonat`. | It disables `ext-rtp-ip` / `ext-sip-ip`. |
| No Redis in `inbound_router.lua`. Routing uses PostgreSQL only. | redis-lua has connection-pooling problems in mod_lua. The cache, fraud-prefix and velocity code were deleted, not disabled. |
| `mod_local_stream` stays disabled; RCF uses `silence_stream://-1`. | Its config file does not exist; a missing config aborts FreeSWITCH when xml_curl cannot reach the API. |
| No fleet-wide RTP timer. Legs that terminate media (voicemail, IVR) set their own timer and jitter buffer. | `docker/freeswitch/scripts/lib/media_leg.lua`, `lib/vm_box.lua` |

`trunk_outbound.lua` does set `sip_enable_soa=false` on its legacy (non-8YY) dial strings. The "no `sip_enable_soa=false`" rule above is about the RCF path.

## GCE hairpin NAT

- **What breaks:** a VM cannot reach its own public IP through the GCE fabric.
- **On the SBC (verified in code):** `docker/kamailio/entrypoint.sh` adds the NLB VIP, the signaling VIP and (Verizon mode) the Verizon VIP to loopback with `ip addr add <ip>/32 dev lo`. This is also what lets Kamailio bind the VIPs. It needs `NET_ADMIN`.
- **On the media VM (not as documented before):**
  - `docker/freeswitch/entrypoint.sh` contains the same loopback add for `EXTERNAL_SIP_IP`.
  - But `docker/freeswitch/Dockerfile` copies the script and then sets `ENTRYPOINT ["/usr/local/freeswitch/bin/freeswitch"]`. No compose file overrides the entrypoint. **The image never runs the script.**
  - Whether the media VMs carry their public IP on `lo` by some other means is **not verified**. See [Known gaps](#known-gaps).

## Active/standby SBC pair

LIVE in all zones since 2026-08-27. Runbook: `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md`.

- **True active/standby, not active/active.** Both SBCs run identical config. "Active" is decided only by GCP health checks (failover backends; no VRRP, no keepalived).
- **Both planes fail over together:** the external carrier VIP and the internal signaling VIP share the same primary (SBC-1) and standby (SBC-2) groups, the same HTTP `:8080 /healthz` check and the same policy. Failback is automatic.
- **Health probes are addressed to the VIP**, so Kamailio binds `:8080` on the VIPs. Before those binds existed the checks never passed and zones rode NLB fail-open unnoticed.
- **`/healthz` is FreeSWITCH-aware:** 503 when no FreeSWITCH in the zone is up, or when the SBC is drained. OPTIONS from external sources also answer 503 then (`FS_AWARE_OPTIONS`), so carriers retry another VIP.
- **What survives a flip:**
  - Established calls: yes by design. Carrier in-dialog requests are dispatched statelessly (`;fs=`), FreeSWITCH-side BYEs are forwarded statelessly.
  - Setups in flight during the 10-12 s flip: lost. The carrier's CANCEL gets 481 from the new active.
  - **These are design behaviours. The drills were run but never logged** (`PRODUCTION_ARCHITECTURE.md` §12 #14). Do not quote them as measured.
- **After a flip:** dialog entries on the ex-active age out silently within 2 h. Gauges over-read meanwhile. Never sweep them with `dlg.end_dlg` (it sends BYEs).
- **Maintenance drain:** `kamcmd htable.seti maint drain 1` makes `/healthz` 503; both planes move to the peer. Auto-expires after 1 h. An individual FreeSWITCH is drained with dispatcher state `d`. Commands: `docs/agents/DEPLOY.md`.
- **Peer reply hand-off (optional, default off):** a carrier reply that lands on the SBC without the transaction is handed to the peer. It removes the duplicate ring after a failback.
- **Side effects of one active SBC:** dedup is deterministic across carrier edges; CPS and pike counters see the full zone load; dialog gauges are accurate on the active SBC.

Detail: `docker/kamailio/CLAUDE.md` §3.3, §3.4; `docker/kamailio/docs/INDIALOG.md` (§8.11, §8.12 of the Kamailio guide). Alerting: `infra/monitoring/sbc_failover.tf`.

## FreeSWITCH media HA

LIVE in all zones since 2026-08-31. Runbook: `docs/FS_MEDIA_HA_RUNBOOK.md` (its drill log is empty).

- **Strict active/standby.** FS-2 is fully up but takes no new calls while FS-1 is healthy. Enforced by Kamailio dispatcher group 1, algorithm 8, priorities 10 and 5. There is no load balancer in front of FreeSWITCH.
- **Detection:** FS-1 is marked down after 3 failed OPTIONS probes at 5 s. Failback is automatic.
- **Per-call identity:** the `;fsn=1|2` Record-Route marker sends in-dialog requests to the FreeSWITCH that owns the call, even after an SBC flip.
- **A FreeSWITCH death drops its calls** (the media lives there). New calls land on FS-2.
- **Zone health is any-FS:** the zone stays healthy while either FreeSWITCH is up.
- `FREESWITCH_IP_2` must be set on both SBCs; unset renders a single-FS config.
- A watchdog (`revup-fs-watchdog.timer`, `scripts/fs-watchdog/`) pages on container death or an unresponsive ESL.

## Per-zone self-containment

- **Calls never cross zones for SIP or RTP.** Each zone has its own SBC pair, FreeSWITCH pair, Redis per media VM, a database replica with PgBouncer, an external VIP and an internal signaling VIP.
- **Only East has** the database primary, the API, the UI and Homer.
- **What does cross zones:** PostgreSQL replication, HEP capture (UDP, fire and forget), CDR and voicemail POSTs to the East API, metrics.
- **Reads are local, writes go East.** FreeSWITCH and Kamailio read DIDs, trunks and `carrier_trunks` from the zone's replica. An East outage does not stop call routing in West or Central.
- **Inbound distribution today:** the carriers hold all three VIPs and spread calls themselves. A zone whose media layer is down fails its health check and answers OPTIONS with 503; carriers retry another VIP.
- **There is no DNS steering and no global load balancer** (GCP has no global pass-through NLB for UDP). DNS steering is planned, see [State of each feature](#state-of-each-feature).

## GCE UDP idle timeout

- **What breaks:** GCE closes an idle UDP pinhole after 30 s. Carrier signaling or RTP then stops arriving.
- **The rule:**
  - Kamailio's dispatcher sends OPTIONS every 5 s to every carrier IP in `docker/kamailio/dispatcher.list`.
  - FreeSWITCH sends RTP keepalives every 15 s (`rtp-keepalive-sec` in both sofia profiles).
- A trunk added only through `carrier_trunks` has no dispatcher probe and therefore no signaling keepalive.

## Known gaps

| Gap | What the code shows | Source | Effect |
|---|---|---|---|
| **The FreeSWITCH → SBC TCP pre-check does not run in production.** | `sbc_tcp_probe()` in `inbound_router.lua` and `lib/term_trunks.lua` does `pcall(require, "socket")` and **fails open** with a WARNING when luasocket cannot load. | Production logs read 2026-11-06 show the warning on every RCF call on every node. Root cause (reproduced locally): `docker/freeswitch/conf/autoload_configs/lua.conf.xml` sets `script-directory` to a bare directory, which mod_lua puts in `package.path`; the Lua searcher then fails on C modules. Write-up: `docs/FS_LUASOCKET_PRECHECK_GAP.md` on branch `docs/fs-luasocket-gap` (PR #177, open; not on this branch). | Calls still complete: the loop is intact. A dead SBC target costs the full `progress_timeout` (10 s) per attempt instead of under 1 s. `redis-lua` needs luasocket too, so the Redis-backed features in `trunk_outbound.lua` / `api_outbound.lua` are probably failing open as well (inferred, not verified). Fixing luasocket would switch them on; that needs its own decision. |
| The media-VM loopback add never runs. | See [GCE hairpin NAT](#gce-hairpin-nat). | `docker/freeswitch/Dockerfile` ENTRYPOINT | Unknown. Either the address is on `lo` by another means, or nothing on the media VM needs to reach its own public IP today. Check `ip -br addr show lo` on a media VM. |
| ESL originates are pinned to East FS-1. | `FREESWITCH_ESL_HOST` points at one host. | `PRODUCTION_ARCHITECTURE.md` §12 #3 | ESL tools fail while East FS-1 is down, although inbound calls ride FS-2. |
| Failover drills are not logged. | — | `PRODUCTION_ARCHITECTURE.md` §12 #14 | "10-12 s flip" and "established calls survive" are design behaviour, not measurements. |
| The legacy fallback loop is class-blind. | `inbound_router.lua` fallback attempts send `X-Carrier=primary/secondary`. | code | With the database unavailable an RCF forward to an 8YY number goes to Bandwidth. Deliberate fail-open. |
| Carrier B-leg CDR rows carry `<zone>-fs`, not `<zone>-fs-1/2`. | — | `docs/agents/GOTCHAS.md`, Gotcha 17 | Dashboards match both names. |
| The trunk-delivery leg rewrites only `10.142.x` addresses. | Literal East range in the `X-PBX-Dest` branch of `kamailio.cfg`. | `docker/kamailio/CLAUDE.md` "Known issues" | Unverified whether West/Central can emit such an address there. |

## Other branches

This guide describes `RCF-V1` (production). The UCaaS/sandbox stack lives on the `unified` branch; there is no `Full-System` branch on the remote any more.
