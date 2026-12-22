# Kamailio in-dialog routing and SBC-pair reference (§8.10, §8.11, §8.12)

How BYE, ACK and re-INVITE are routed once a call is up, what happens to them when the active SBC changes, and how a reply that lands on the wrong SBC gets back to the right one.

These are sections §8.10, §8.11 and §8.12 of `docker/kamailio/CLAUDE.md`. Code comments and other guides cite them by those numbers. Do not renumber.

## Start here

**What it covers**

- §8.10: why carrier-side in-dialog requests never go through `loose_route()`, and the stateless dispatch that replaced it.
- §8.11: what an operator sees after an SBC flip.
- §8.12: the peer reply hand-off (`SBC_PEER_INTERNAL_IP`) and `route[REPLY_SRC]`.

**State**

| Part | State |
|---|---|
| Stateless carrier-side dispatch (§8.10) | LIVE on all 6 SBCs since 2026-08-24 (PR #65; owner record, no log in the repo). |
| 481 for an orphan CANCEL, stateless BYE forward (§8.11) | In code; live with the active/standby pair since 2026-08-27. |
| Peer reply hand-off (§8.12) | In code, default off (`SBC_PEER_INTERNAL_IP` unset). Whether production sets it is not visible in the repo. |
| `route[REPLY_SRC]` (§8.12) | In code since 2026-10-30; renders in every mode. |

**Where** (all in `docker/kamailio/kamailio.cfg`)

| What | Route |
|---|---|
| Head arm that keeps carrier requests away from `loose_route()` | top of `route[WITHINDIALOG]` |
| Carrier → FreeSWITCH delivery | `route[FROM_NET_INDIALOG]` → `route[TO_FS_INDIALOG]` |
| Retry after a guessed port or node | `failure_route[FS_PORT_FAILOVER]` |
| FreeSWITCH → carrier | `loose_route()` branch of `route[WITHINDIALOG]`; stateless `forward()` for BYE at its tail |
| Orphan CANCEL | `request_route`, CANCEL block |
| Hand-off of a transaction-less reply | `reply_route`, inside `if (!t_check_trans())` |
| Reply classification | `route[REPLY_SRC]`, called first by both onreply routes |
| Peer liveness | dispatcher group 10 → `event_route[dispatcher:dst-up]` / `[dispatcher:dst-down]` → `peerhealth` htable |

**Rules**

| Rule | Why |
|---|---|
| A carrier or PBX in-dialog request never reaches `loose_route()`. | Its R-URI is our own VIP; rr's strict-router recovery destroys the route set (BYE → 481/408). |
| Keep `;r2=on` on the inner Record-Route entry only, and `;fs=` (and `;fsn=`) on both entries. | `r2` is what makes FreeSWITCH-side requests leave in one pass; `fs`/`fsn` are what let any SBC route a carrier request with no state. |
| `route[TO_FS_INDIALOG]` is the only path that delivers an in-dialog request to FreeSWITCH. It strips every Route header. | FreeSWITCH must never see our Route set, and one path means one place to get the port right. |
| The self-loop guard decides by subnet (media, Docker, loopback), never by `IS_INTERNAL_SOURCE` alone. | The peer SBC is internal too; its relayed carrier BYE was once bounced to Bandwidth. |
| Never sweep dialogs with `dlg.end_dlg` after a flip. | It sends BYEs to calls that are alive on the other SBC. |
| In an onreply route, read `$var(reply_src)` / `$var(reply_internal)`, never `$si`. | A handed-off carrier reply arrives from the peer's VPC IP and would be mistaken for a FreeSWITCH reply. |
| The hand-off uses `send_data()`, covers INVITE, CANCEL and OPTIONS only, and is gated on `peerhealth`. | `send_udp()` is not allowed in a reply route; BYE has no transaction on either SBC; a UDP send to a dead peer would silently lose the reply. |

**Read next**

| Task | Go to |
|---|---|
| Which branch handles a given in-dialog shape | [Message shape → route](#message-shape--route) |
| The Record-Route presets themselves | `docker/kamailio/CLAUDE.md` §8.7 |
| Test a change to in-dialog routing | [Live test matrix](#live-test-matrix) |
| Drills, failure modes, rollback of the pair | `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` |
| The cross-component picture | `docs/agents/TELEPHONY.md` |

Citations of Kamailio upstream source (`rr/loose.c`, tm, corex, dialog) in this file are carried over from the original text and were **not re-checked on 2026-12-22**: the upstream source is not in this repo. Every statement about `kamailio.cfg` was checked against the file on that date.

## 8.10 Carrier-side in-dialog routing (BYE/ACK/re-INVITE 481) — FINAL DESIGN: stateless dispatch, no loose_route() for network-side requests

### What breaks

- **Symptom:** a carrier BYE (far-end hangup) or caller-side BYE is answered `481` by FreeSWITCH, or loops until `408`. The call stays up on one side. Captured shape: a BYE with three stacked `Via: <VIP>` headers reaching FreeSWITCH from an SBC public interface with an SBC address as R-URI.
- **Why:**
  1. Topology hiding rewrites FreeSWITCH's Contact to the NLB VIP. So every carrier or PBX in-dialog request arrives with **R-URI == one of our own addresses**, on both SBCs, plus `Route: [VIP, inner]`.
  2. For "R-URI is myself + Route present + To-tag", rr's `loose_route()` runs `after_strict()`, the RFC 2543 strict-router recovery. `r2` plays no part in that trigger.
  3. `after_strict()` sets `$du` to the **first** Route (our own VIP: a loopback self-hairpin, one more Via per pass) and promotes the **last** Route into the R-URI (the owner SBC's private address with its parameters).
  4. The route set is gone. What happens next depends on which SBC receives the packet again and what state it has. FreeSWITCH gets a request on the wrong port or with an R-URI it cannot match, and answers 481. The two profiles (`:5080`, `:5090`) are independent SIP agents.
- `after_strict()` is correct for a real upstream strict router. Our R-URI == self comes from topology hiding, and rr cannot tell the difference.
- **The rule:** carrier-side in-dialog requests are never given to `loose_route()`.

### The fix: stateless dispatch

| Piece | What | Where |
|---|---|---|
| `;fs=` marker | `fs=5080` on the A-leg preset, `fs=5090` on the B-leg preset, on both Record-Route entries. The peer echoes it in its Route headers (or in the R-URI). | `record_route_preset()` in `request_route` and `route[TO_CARRIER]` |
| `;fsn=` marker (`FS_HA_PAIR`) | `fsn=1` or `fsn=2`: the FreeSWITCH that owns the call. | same |
| Head arm | `!route(IS_INTERNAL_SOURCE) && $si != SIPP_TESTING_IP && is_myself("$rd")` → `route[FROM_NET_INDIALOG]`, before `loose_route()`. | top of `route[WITHINDIALOG]` |
| `route[FROM_NET_INDIALOG]` | `dlg_manage()`; for a re-INVITE also `route[NAT_DETECT]` + `record_route()`; then `route[TO_FS_INDIALOG]`. | |
| `route[TO_FS_INDIALOG]` | Resolves port and node (order below), builds `sip:<user>@<FS>:<port>`, `remove_hf("Route")`, sets `$du`, `route[RELAY]`. | |
| `;r2=on` on the inner entry | FreeSWITCH direction only (§8.7). | presets |

**Fallback order in `route[TO_FS_INDIALOG]`**

| Tier | Profile port from | Works on |
|---|---|---|
| 1 | `;fs=` in a Route header (first or second) | any SBC |
| 2 | `;fs=` in the R-URI | any SBC |
| 3 | `$dlg_var(fs_port)` | the SBC that owns the dialog |
| 4 | guess `5090`, arm `failure_route[FS_PORT_FAILOVER]`: one retry on `5080` after a 481 | any SBC; not for ACK (no transaction) |

- The node is resolved the same way: `$dlg_var(fs_node)` → `;fsn=` → FS-1, with one retry on the other node.
- The R-URI user is `$rU`, else `$tU`. `$rU` is FreeSWITCH's own Contact user echoed back: the number on the A-leg, `mod_sofia` on the B-leg.
- `$du = sip:<FS>:<port>` makes `mhomed` pick the internal socket, so the request reaches FreeSWITCH from an internal source with one SBC Via.
- The `$dlg_var(fs_port)` read is an exact Call-ID + tags lookup and does not depend on `dlg_match_mode` (modparam comment in `kamailio.cfg`). `dlg_match_mode=1` is kept as the tolerant setting for paths that do run `loose_route()`.

### Message shape → route

| Shape | Branch in `route[WITHINDIALOG]` | Why `loose_route()` must or may see it |
|---|---|---|
| From a carrier or PBX, R-URI is ours, Route `[VIP;fs=…, inner;r2;fs=…]` | head arm → `FROM_NET_INDIALOG` → `TO_FS_INDIALOG` | Must not: `after_strict()` would fire. |
| From FreeSWITCH, R-URI = the carrier's Contact, Route `[inner;r2, VIP]` | `loose_route()` succeeds → hide Contact/SDP → BYE `forward()`, others `route[RELAY]` | Must: the r2 double-pop consumes both own Routes and sends from the VIP socket. |
| From a PBX on a trunk-delivery leg, R-URI = FreeSWITCH's real Contact (not ours) | `loose_route()` (head arm skipped) | May: R-URI is not ours, so no strict-router recovery. |
| SIPp test dialog (`$dlg_var(test_path)`) | TEST-PATH branches | Excluded from the head arm by both clauses (internal SIPp by `IS_INTERNAL_SOURCE`, external by `SIPP_TESTING_IP`). |
| No Route, R-URI is ours, from an internal source (a relay from a peer on an older config) | no-Route arm → `TO_FS_INDIALOG` | `loose_route()` already failed; the safety net delivers it. |
| No Route, from FreeSWITCH | no-Route arm → carrier | Degenerate; both legs are normally Record-Routed. |
| R-URI still ours after `loose_route()` | self-loop guard: from FreeSWITCH subnets → carrier; otherwise → `TO_FS_INDIALOG` | Guard for leftover shapes. |

### What the design keeps unchanged

Topology hiding; `bw_dedup`; no `route[NAT_DETECT]` on FreeSWITCH traffic (the head arm is external-source only); the TEST-PATH; the STIR hooks; the 422 and 5xx carrier failover; the Contact rewrite in `REPLY_HANDLER`; Contact before and Record-Route after `msg_apply_changes()`; no topoh; the `alias=` lines.

### Mixed config generations (deploy window)

| Case | Result |
|---|---|
| A carrier request hits an updated SBC directly | Handled correctly whatever the peer runs. |
| A peer on an older config relays its `after_strict()` output (no Route, R-URI = our address, internal source) | The no-Route `is_myself` safety net → `TO_FS_INDIALOG`. |
| Dialog set up before the marker, request lands on the owner | Tier 3 (`$dlg_var`) gives the port. |
| Same, on the non-owner | Tier 4: one internal 481, then 200 on the other port. |
| Same, a 2xx ACK on the non-owner | Cannot be retried; best effort. Before the fix it was always lost. |

Pre-marker dialogs age out within one session-timer cycle.

### Live test matrix

Run per zone after any change to in-dialog routing. Read the result in Homer.

- **Pass:** the BYE reaches FreeSWITCH as `BYE sip:<user>@<FS_IP>:<port>` (A-leg `:5080`, B-leg `:5090`) from an SBC internal `10.x` source, with exactly one SBC `Via: <VIP>`; FreeSWITCH answers 200; the phone drops at once.
- **Fail signatures:** an R-URI containing `:5060;lr` toward FreeSWITCH; three stacked `Via: <VIP>`; `received=<SBC public IP>` on the top Via FreeSWITCH received; a Sofia 481.

| Cell | Wire shape in | Branch | Expected |
|---|---|---|---|
| Callee hangup, either SBC, new dialog | R-URI `sip:mod_sofia@VIP`, Route `[VIP;fs=5090, inner;r2;fs=5090]` | head arm → tier 1 | FS `:5090`, 200, caller drops through the A-leg BYE |
| Caller hangup, either SBC, new dialog | R-URI `sip:<TN>@VIP`, Route `[VIP;fs=5080, inner;r2;fs=5080]` | head arm → tier 1 | FS `:5080`, 200, callee leg dropped |
| Either hangup, pre-marker dialog, owner | no `fs=` | head arm → tier 3 | right port first try |
| Either hangup, pre-marker dialog, non-owner | no `fs=`, no dialog state | head arm → tier 4 | at most one internal 481, then 200 |
| Carrier re-INVITE (session refresh) | INVITE, R-URI == VIP, Route pair | head arm → `FROM_NET_INDIALOG` (NAT_DETECT + record_route) → `TO_FS_INDIALOG` | FS answers 200 with SDP |
| Carrier 2xx ACK | ACK, R-URI == VIP, Route pair | head arm → `TO_FS_INDIALOG` | lands on the right profile; no 200 retransmissions |
| FreeSWITCH BYE or ACK, both legs | Route `[inner;r2, VIP]`, R-URI = carrier Contact | `loose_route()` double-pop | one pass, one `Via: <VIP>`, sent from the VIP socket |
| SIPp test in-dialog | one plain internal Record-Route | TEST-PATH | unchanged |
| PBX-side BYE on a trunk-delivery leg | R-URI = FS real Contact | `loose_route()` | unchanged |

Pulling the SIP text for two Call-IDs from Homer's ClickHouse (East `services` VM):

```
sudo docker exec voip-clickhouse clickhouse-client --query "SELECT timestamp_ns, string FROM qryn.samples_v3 WHERE string LIKE '%<callid-A>%' OR string LIKE '%<callid-B>%' ORDER BY timestamp_ns ASC FORMAT Vertical"
```

Do not pipe a failing query into `tee`: it truncates the output file even on error.

### History: superseded designs (do not resurrect)

| When | Design | Why it failed |
|---|---|---|
| 2026-04 | "`r2=on` is required; the inner Route reaches the owner SBC." | Half right. `r2` on the inner entry is needed for the FreeSWITCH → carrier direction only. The claim that the carrier direction pops only the VIP was false: with R-URI == self, `after_strict()` runs before any popping. Carrier-side teardown was broken from the start. |
| 2026-08-03, commit 34a7f70 | Drop `r2` from both presets; relay to the owner when `$dd` is in the VPC subnet. | Dropping `r2` changed nothing carrier-side and broke the FreeSWITCH-direction double-pop (wire hairpin, duplicate Via; in production until 08-21). The relay could never fire: `after_strict()` sets `$du` to the VIP, never to a peer address. Never verified live. |
| commit 2707a10 | On the owner, a no-Route `is_myself($rd)` → FreeSWITCH guard. | Right idea (decide by R-URI), wrong place: the failing packet stays in the `loose_route()`-success branch. It also read `$dlg_var(fs_port)` where it could not match and always defaulted to 5090, wrong for every A-leg BYE. Survives as the mixed-generation safety net. |
| commit b38f985 | Guard on the promoted R-URI in the `loose_route()`-success branch, with a non-owner → owner relay. | Kept chasing `after_strict()`'s outputs: one more traversal, one more dependency on the peer's config, the leftover `Route: [VIP]` still attached, and a self-loop redirect keyed on `IS_INTERNAL_SOURCE` that would bounce the BYE to Bandwidth. Never deployed. |

- The common mistake of the last three: treating the shapes `after_strict()` produces as the problem, instead of the fact that it runs at all.
- Why the defect came and went before the fix: teardown worked only when a Bandwidth PoP's NLB 5-tuple pin landed on the SBC that owned the B-leg. Restarts re-rolled the pin.
- 2026-08-24: the final design deployed to all zones; the matrix above passed in West, East and Central (owner record). It was reviewed against the 5.8 `rr/loose.c` source, the rr/tm/dialog documentation and RFC 3261.

## 8.11 Post-failover teardown (active/standby flip) — what an operator sees

Both SBCs of a zone run identical config. Dialog and transaction state is per SBC and never replicated (`db_mode=0`, no DMQ).

| After a flip | What happens | Why |
|---|---|---|
| Established calls | Tear down on either SBC. | Carrier-side BYE/ACK/re-INVITE are dispatched by the `;fs=` marker (§8.10). FreeSWITCH-side BYEs, carrier-bound and PBX-bound, are `forward()`ed statelessly at the tail of `route[WITHINDIALOG]`. No dialog lookup is on the call path. |
| Dialog entries on the ex-active | Age out silently at `default_timeout=7200` (2 h). | The BYE for those calls lands on the new active, so the ex-active never sees it. |
| Gauges on the ex-active (`dlg.stats_active`, `kamailio_dialog_active_dialogs`, the `carrier_trunk` profile) | Over-read for up to 2 h, then correct themselves. | Same reason. Expiry sends no BYE, by design: the call is over or was torn down through the peer. |
| Setups in flight at the flip | Lost. | Standard HA behaviour; the INVITE transaction lived on the SBC that went away. |
| The carrier's CANCEL for such a setup | `481` from the new active, for flag-5 sources. | It stops the carrier's retransmissions and the phantom ring on the forwarded leg (§4.1). |
| FreeSWITCH B-leg setups in flight | Fall through to FreeSWITCH's attempt loop (`progress_timeout`). | `docker/freeswitch/scripts/inbound_router.lua` |

Why 7200 s is safe as a dialog timeout:

- It is twice the largest `Session-Expires` we ever accept (3600 on the 422 retry; normally 1800 with a refresh at about 900 s).
- The dialog module re-arms the timer on every in-dialog request (its `timeout_noreset=0` default): carrier re-INVITEs through `dlg_manage()` in `route[FROM_NET_INDIALOG]`, FreeSWITCH re-INVITEs through the rr callback in `loose_route()`. A live long call never expires from bookkeeping.
- Real calls are bounded by FreeSWITCH (`max-duration` 43200 in `docker/freeswitch/conf/autoload_configs/switch.conf.xml`).
- `timeout_avp` (`$avp(dlg_timeout)`) is declared but never set; every dialog uses the default.

**The rule:** never clear the ex-active's entries with `dlg.end_dlg`. It sends BYEs.

**Verify after a drill:** `kamcmd dlg.stats_active` on the ex-active decays to about 0 within 2 h. Homer shows one `481` from the new active to the carrier's CANCEL and no CANCEL retransmissions.

## 8.12 Peer reply hand-off (active/standby pair) — `SBC_PEER_INTERNAL_IP`, default off

### What breaks without it

- **Where replies go:** a carrier reply to a VIP-sourced request (a `VIP_EGRESS` INVITE or CANCEL, the group 6/7 Sinch probes) returns through the external NLB to whichever SBC is active. Normally that is the sender.
- **When it is not:** during a failback (the ex-active is alive with transactions in flight) or a maintenance drain, it is the other SBC, which has no transaction for it.

| Reply | What the wrong SBC does | Result |
|---|---|---|
| To an INVITE | Core forwards it statelessly to FreeSWITCH by the second Via, raw: no `REPLY_HANDLER`, no session-timer normalisation. The owner's tm never sees it. | The owner retransmits, times out (local 408), and `failure_route[CARRIER_FAILURE]` re-INVITEs the alternate PoP with the same Call-ID: **the callee rings twice**. |
| To the standby's VIP-sourced OPTIONS probe | Dropped ("no 2nd via"). | The standby reads Sinch origination groups 6/7 Inactive for ever. |

### The mechanism

Compiled in only with `#!define SBC_PEER_HANDOFF`. In `reply_route`, inside the `!t_check_trans()` branch, after `sip_trace()`:

| Condition | Why |
|---|---|
| `$Ri == "ADVERTISE_IP"` (or `VERIZON_VIP` in Verizon mode) | The reply was received on a VIP bind. |
| `!route(IS_INTERNAL_SOURCE)` | It came from outside. This also makes a loop impossible. |
| `$rm` is INVITE, CANCEL or OPTIONS | See the method table. |
| `$sht(peerhealth=>up) == 1` | The peer is alive. |

Then `send_data("sip:SBC_PEER_IP:5060", "$mb")` sends the received datagram unchanged to the peer's VPC IP, and `drop` stops core's own stateless forward.

- The peer's tm matches it by the top-Via branch and CSeq method. It does not look at the packet source or the receive socket, so it processes the reply as if the carrier had sent it there.
- `send_data()`, not `send_udp()`: `send_udp()` is allowed only in request and failure routes and fails `kamailio -c` in a reply route.
- If `send_data()` fails, the code logs a WARN and falls through to the stateless forward.
- The upstream source references for all of this are in the comment block in `reply_route`.

| Method | Handed off | Why |
|---|---|---|
| INVITE | yes | The duplicate-ring case. |
| CANCEL | yes | Stops tm's CANCEL retransmissions. |
| OPTIONS | yes | The standby's dispatcher then reads real carrier health. |
| BYE | no | FreeSWITCH → carrier BYEs are forwarded statelessly; neither SBC has a transaction, so a hand-off would only add a hop. |

### The liveness gate

- **Why it is needed:** a UDP send to a dead host does not fail. Without the gate a reply would vanish.
- **How:** dispatcher group 10 (`sip:SBC_PEER_IP:5060`, probed from the NIC socket like group 1) is mirrored into `peerhealth=>up` by the dispatcher event routes, matched on `$ru` (exact URI). It is seeded to 1 at start-up.
- **Peer down:** the reply takes the stateless forward to FreeSWITCH, the raw copy that lets a setup survive an SBC death in the middle of an INVITE.
- **Residual:** after a silent peer death the probe takes about 40-45 s to notice (about 10-15 s if the peer answers with an error). Replies in that window are still handed to the dead peer.
- The peer answers our OPTIONS with 200 whatever its own FreeSWITCH health: the FS-aware 503 applies to external sources only. That is correct; what must be alive is its tm.
- Group 10 is not a carrier. The carrier-monitor's `CARRIER_SETIDS` excludes it; its flaps only bump the `dsmon` counter.

### Loop safety

- The copy reaches the peer from our `SBC_INTERNAL_IP`, which is an internal source, so the guard cannot fire again. `$Ri` there is the NIC bind, not the VIP.
- A peer with no transaction for it does the ordinary stateless forward.

### Receiver side — `route[REPLY_SRC]` (2026-10-30)

- **What broke:** on the owner, a handed-off reply arrives with `$si` = the peer's VPC IP, which `route(IS_INTERNAL_SOURCE)` matches. `onreply_route[REPLY_HANDLER]` treated every handed-off **carrier** reply as a FreeSWITCH reply: Contact rewritten to the VIP, RFC1918 SDP scrubbed to `FS_PUBLIC_IP`, the Verizon scrub gate and the `X-Stir-Outcome` hand-back skipped.
- **Why it went unnoticed:** for Bandwidth the self-loop reroute in `route[WITHINDIALOG]` masked it. For a Verizon dialog in the failback window it led to a `481` (`docker/kamailio/docs/VERIZON.md`, item 12).
- **The rule:** both onreply routes call `route[REPLY_SRC]` first, and every direction test reads its two variables. `$si` is used only in log lines.

| Variable | Value |
|---|---|
| `$var(reply_src)` | The original sender. `$si`, except when `$si == SBC_PEER_IP`: then `$avp(carrier_ip)`, else `$T_req($rd)`. |
| `$var(reply_internal)` | `1` when `route(IS_INTERNAL_SOURCE)` matches `$si`; forced to `0` for a hand-off. |

- `$avp(carrier_ip)` is transaction-scoped. `route[TO_CARRIER]` stamps it right before `t_relay()`; `failure_route[CARRIER_FAILURE]` refreshes it on every PoP flip.
- `$T_req($rd)` (the R-URI host of the transaction's request) covers transactions that `route[TO_CARRIER]` did not create: FreeSWITCH-originated in-dialog re-INVITEs relayed by `route[RELAY]`, and the `X-PBX-Dest` leg.
- If both are empty the reply is classified as an external carrier of unknown address, never as FreeSWITCH.
- Why a hand-off can be recognised: the sender hands off only replies from an external source, so a reply from the peer's VPC IP on a transaction this SBC owns can only be one. The peer's stateless forward goes to FreeSWITCH's Via, and group-10 probe replies are local transactions with no named onreply route.
- Consumers: the 183/200 pass-through log guard; the SDP scrub direction (FreeSWITCH → `FS_PUBLIC_IP`, Verizon → none, carrier → `ADVERTISE_IP`); the FreeSWITCH Contact rewrite; the session-timer exemption; both `X-Stir-Outcome` guards.
- One INFO line per handed-off reply: `handed-off reply from peer <peer> for carrier <ip>: <code> <reason> for <method> (<callid>)`.
- Without `SBC_PEER_HANDOFF` the helper reduces to `$si` / `IS_INTERNAL_SOURCE`, and the `$avp(carrier_ip)` stamps compile out. The helper itself renders in every mode.

### Off state

`SBC_PEER_INTERNAL_IP` unset, not a dotted-quad IPv4, or equal to `SBC_INTERNAL_IP` (WARNING) ⇒ every `#!ifdef SBC_PEER_HANDOFF` block compiles out, there is no `peerhealth` htable, and the group-10 line renders as a comment. It works in dedicated and in legacy signaling-VIP mode: the guard keys on the external VIP bind, which exists in both.

### Verify once it is on (passive)

| Check | Expected |
|---|---|
| Standby `kamcmd dispatcher.list`, groups 6 and 7 | `AP` (Active) instead of Inactive. |
| Group 10 on both SBCs | `AP`. |
| Active SBC log | `peer hand-off: … handed raw to peer` at INFO for INVITE/CANCEL, DBG for OPTIONS. |
| Homer | A handed-off reply appears twice, by design: once from the receiver's stateless trace, once from the owner's tm callback. |
| Drill: a call whose B-leg INVITE was VIP-sourced on the standby during a failback | Completes with one carrier INVITE: no `VIP_EGRESS tripwire`, no alternate-PoP re-INVITE. |

## Verification record

Docker harness, Kamailio 5.8.8 image; the harness is not in this repo. Carried over, not re-run on 2026-12-22.

| Date | What | Result |
|---|---|---|
| 2026-10 | Off render of the peer hand-off against the previous config. | Byte-identical. |
| 2026-10-30 | `route[REPLY_SRC]`, Verizon on, peer IP on `lo`: a Verizon 200 OK (RFC1918 SDP, `Session-Expires: 30`) delivered from the peer IP. | Reaches FreeSWITCH with SDP and Contact intact and SE 1800, the same as the direct case. |
| 2026-10-30 | A handed-off Bandwidth 200 OK. | Byte-identical (ids canonicalised) to the direct relay. |
| 2026-10-30 | A handed-off 200 to a FreeSWITCH-originated in-dialog re-INVITE. | Carrier resolved through `$T_req($rd)`; carrier SE 600 kept; Contact intact. |
| 2026-10-30 | The pre-fix config. | Fails the same checks (Contact → VIP, Verizon SDP scrubbed). |
