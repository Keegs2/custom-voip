# Kamailio Verizon mode reference (§8.15)

The SBC side of the Verizon interconnect: Verizon's SIP Gateway (DID, two-way) and ATF-IP (toll-free) reach each zone through a pair of strongSwan IPsec gateways.

This is section §8.15 of `docker/kamailio/CLAUDE.md`. Code comments and other guides cite it by that number. Do not renumber.

## Start here

**What it covers**

- What the `VERIZON_*` variables switch on in `docker/kamailio/kamailio.cfg`, `entrypoint.sh` and `dispatcher.list`.
- The addresses, the transport and session-timer options, and what was proved in the lab.
- Not covered: the gateways, tunnels and GCP routes. Those are in `docs/VERIZON_IPSEC_TRUNKS_PLAN.md`.

**State: dark.**

| Part | State |
|---|---|
| SBC code (`VERIZON_MODE`) | In code since 2026-10-30. Compiled out unless the `VERIZON_*` variables are set. |
| `VERIZON_TRANSPORT`, `VERIZON_REFRESHER`, `VERIZON_NUMBER_FORMAT` | In code since 2026-11-02. Defaults keep the base behaviour. |
| Gateways | Built 2026-10-30; no tunnels, no routes, no traffic (root guide). |
| `carrier_trunks` rows | Seeded disabled with placeholder IPs (`docker/postgres/init/62_verizon_trunks.sql`). |
| Lab proof | Docker harness only (not in this repo). Nothing is proved on the GCP path or against Verizon. |

**Rules**

| Rule | Why |
|---|---|
| Off must render byte-identical. Every Verizon line, comments included, lives in a `#!ifdef VERIZON_MODE` block; a changed line keeps the old one in `#!else`. | Zones are rolled one SBC at a time; an SBC without the variables must behave exactly as before. |
| A Verizon-bound INVITE must arrive on the signaling VIP. Anything else gets `503 Verizon Trunk Requires Signaling VIP`. | Verizon's replies land on `VERIZON_VIP` = the active SBC. Only signaling-VIP ingress proves this SBC is the active one. |
| Verizon mode needs dedicated signaling-VIP mode **and** the peer reply hand-off (`SBC_PEER_INTERNAL_IP`). The entrypoint forces it off otherwise. | The standby's probe replies and failback-window replies land on the active and must be handed over. |
| `VERIZON_SIP_IP` is advertise-only. Never bind it; never use `VERIZON_VIP` in a header. | The gateways translate one to the other; Verizon must only ever see `VERIZON_SIP_IP`. |
| `VERIZON_SIP_NETS` lists **every** Verizon signaling source, OPTIONS monitors included. | Untrusted OPTIONS are flood-blocked after 20 in 60 s. |
| Set every `VERIZON_*` variable on both SBCs of a zone, standby first. | Either SBC can become active. |
| Keep `RCF_FROM_PASSTHROUGH` off for Verizon legs. | Verizon expects an on-account number in From/PAI. |
| FreeSWITCH gives `carrier='verizon'` rows the signaling-VIP attempt only. | A direct-IP attempt would be rejected by the 503 above. |

**Read next**

| Task | Go to |
|---|---|
| Turn the mode on in a zone | [Environment](#environment), [Prerequisites and forced-off](#prerequisites-and-forced-off), `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` |
| Find the code for one behaviour | [What the blocks do](#what-the-blocks-do) |
| Switch to TCP | [Transport](#transport--verizon_transportudptcp) |
| Answer Verizon's questions on refresher or number format | [Verizon SE options](#verizon-se-options--verizon_refresher--verizon_number_format) |
| What still has to be proved on the real path | [Unverified](#unverified-in-the-lab-prove-in-the-zone-before-turn-up) |
| Dispatcher group 13 | `docker/kamailio/CLAUDE.md` §5 |

Checked against this repo on 2026-12-22: the entrypoint validation and forced-off rules, the listen/alias lines, the Step 1b guard and its 503, the `$fs` pins, `route[VZ_TCP_EGRESS]` call sites, the `reply_route` guard, and the MTU routes. Source-line citations into upstream Kamailio source are carried over from the original text and were **not re-checked** (that source is not in this repo).

## 8.15 Verizon mode — SIP Gateway (2-Way) + ATF-IP over self-built IPsec (`VERIZON_*`, default off)

Implements `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` §8.1 items 1 to 13. The gateways translate, statelessly and 1:1, Verizon-side addresses to VPC addresses.

### Addresses

Two addresses per zone, deliberately different in kind.

| | What Verizon sees | What the SBC has | Rendered as |
|---|---|---|---|
| SIP signaling | `VERIZON_SIP_IP`: a reserved public IP that is never attached to anything | `VERIZON_VIP`: the zone's third internal ILB forwarding rule on the same active/standby SBC backend | `listen=udp/tcp:VERIZON_VIP:5060 advertise VERIZON_SIP_IP:5060`, `listen=tcp:VERIZON_VIP:8080`, `alias=` for both, `ip addr add VERIZON_VIP/32 dev lo` |
| Media | The FreeSWITCH public IPs, unchanged | nothing | no SBC change (plan §8.2) |

| Zone | `VERIZON_VIP` | `VERIZON_SIP_IP` |
|---|---|---|
| East | 10.142.0.251 | 34.148.100.185 |
| West | 10.138.0.251 | 136.86.242.57 |
| Central | 10.128.0.251 | 35.184.132.124 |

### Environment

All optional. Every variable is passed through `docker-compose.sbc.yml`. Full descriptions: `docker/kamailio/CLAUDE.md` §6.

| Variable | Needed for on | Define | What it controls |
|---|---|---|---|
| `VERIZON_VIP` | yes | `VERIZON_MODE` | The bound address. |
| `VERIZON_SIP_IP` | yes | | The advertised address. |
| `VERIZON_SIP_NETS` | yes | | Verizon signaling sources: trust, ingress branch, egress selection, SDP scrub gate, MTU routes. |
| `VERIZON_TF_IPS` | no | `VERIZON_TF_SPLIT` | Toll-free (ATF-IP) sources, if distinct. |
| `VERIZON_PROBE_IPS` | no (WARNING when unset: no probe group) | | Dispatcher group 13 destinations. |
| `VERIZON_ZONE` | no (derived from `VERIZON_VIP`, else from `SBC_ID`) | | `duid=verizon-<zone>` and `X-Inbound-PoP: <zone>-orig`. |
| `VERIZON_TRANSPORT` | no (default `udp`) | `VERIZON_TCP` | Transport toward Verizon. |
| `VERIZON_REFRESHER` | no (default `uac`) | `VERIZON_REFRESHER_UAS` | Session refresher offered to Verizon. |
| `VERIZON_NUMBER_FORMAT` | no (default `asis`) | `VERIZON_NUMFMT`, `VERIZON_NUMFMT_E164` / `_11` / `_10` | Number form on Verizon-bound INVITEs. |

### Prerequisites and forced-off

The mode is on only when all of these hold. Otherwise the entrypoint forces it off and logs one WARNING that names every failed item (the same forcing `VIP_EGRESS` gets).

- `VERIZON_VIP` is a dotted-quad IPv4 and differs from `SBC_INTERNAL_IP`, `SBC_SIGNALING_VIP` and `EXTERNAL_SIP_IP`.
- `VERIZON_SIP_IP` is a dotted-quad IPv4 and differs from `EXTERNAL_SIP_IP` and `VERIZON_VIP`.
- `VERIZON_SIP_NETS` has at least one valid IPv4 or IPv4/prefix entry (bare IPs become /32; invalid entries are dropped with a WARNING).
- Dedicated signaling-VIP mode (`SBC_SIGNALING_VIP` set).
- Peer reply hand-off on (`SBC_PEER_INTERNAL_IP` set and valid).

An option set while the mode is off logs a NOTE and is inert. An invalid option value logs a WARNING and uses the default.

### Compiled out means byte-identical

- **What breaks if this is not kept:** an SBC without the variables stops rendering the pre-Verizon config, and the two SBCs of a pair differ during a roll.
- **How it works:** when the mode is off, the entrypoint deletes the `__VERIZON_MODE_DEFINE__` line and runs an awk pass (`vz_strip_blocks`) that removes every `#!ifdef VERIZON_MODE … #!endif` block from the rendered `kamailio.cfg`. It keeps each `#!else` branch verbatim and tracks nested `#!ifdef` depth. This is stronger than the other switches, which leave the blocks for Kamailio's preprocessor.
- **When on:** `#!define VERIZON_MODE` is emitted and Kamailio's own preprocessor resolves the blocks.
- **The rules for anyone editing the blocks:**
  1. Every new line of Verizon logic, comments included, lives inside a `#!ifdef VERIZON_MODE` block.
  2. A site that changes an existing line carries the old line in `#!else`.
  3. `VERIZON_TCP`, `VERIZON_REFRESHER_UAS` and `VERIZON_NUMFMT*` follow the same contract one level down: their placeholder lines sit in the Verizon define block; at the default the line is deleted and the blocks are removed, keeping `#!else`.
  4. A nested block (inside a `VERIZON_MODE` branch) may have an `#!else`. A standalone one (helper routes, new call sites) must not, or the off render changes.
- Consequence: the udp render keeps the pre-feature comment text verbatim (for example Step 1b's "Not implemented here"); the `VERIZON_TCP` branch next to it says so.
- `dispatcher.list` differs only by the group-13 comment block when off (the group-10 convention).
- One exception by design: `route[REPLY_SRC]` (§8.12) renders in every mode, so the off render differs from the pre-Verizon template (commit 29fd90f) by exactly that fix. The Verizon blocks themselves contribute zero bytes.

### What the blocks do

Plan §8.1 item → site in `kamailio.cfg`.

| # | Item | Where | What it does |
|---|---|---|---|
| 1 | Listen + loopback | the `listen=` lines after the `SBC_SIGVIP_DEDICATED` block; aliases after `alias=SIGNALING_VIP:5060` | Binds `.251`. The UDP listen forks 16 more workers; the compose 2 GB limit has headroom. |
| 2 | Every Verizon-visible address | `$var(adv_ip)` (per request), `$avp(adv_ip)` (per transaction) | See below. |
| 3 | Egress | `route[TO_CARRIER]` Step 1b and Step 9 | See below. |
| 4 | Peer hand-off guard | `reply_route` | `($Ri == "ADVERTISE_IP" \|\| $Ri == "VERIZON_VIP")`: probe replies and failback-window INVITE replies received on `.251` are handed to the peer like §8.12. |
| 5 | Static trust | flag-5 chain and the carrier-ingress INVITE condition | `$var(vz_src) == 1` in both. The two conditions are parallel; keep them in sync. |
| 6 | Attribution | carrier-ingress branch | `X-Inbound-TC: tc4` (metric label `verizon`), `X-Inbound-Carrier: verizon`, `X-Inbound-PoP: <zone>-orig`. See below. |
| 7 | Toll-free ingress class | carrier-ingress branch | See below. |
| 8 | RFC1918 scrub gate | `onreply_route[REPLY_HANDLER]` | An empty arm for Verizon sources: Verizon SDP `c=` lines in private space pass intact. Reads `$var(reply_src)`. |
| 9 | Dispatcher | group 13 (`__VERIZON_DISPATCHER_LINES__`) | A comment when off. |
| 10 | MTU hint | `entrypoint.sh` | `ip route replace <net> via <default gw> dev <iface> mtu lock 1400` per `VERIZON_SIP_NETS` entry. Idempotent, logged, non-fatal. |
| 11 | Transport | see [Transport](#transport--verizon_transportudptcp) | |
| 12 | Self-loop safety nets | three sites in `route[WITHINDIALOG]` | For a Verizon dialog (`$var(vz_dlg)`): `481` (drop for ACK) instead of bouncing to `BANDWIDTH_IP_1`. Logs the Route set and forced socket. Bandwidth and Sinch dialogs unchanged. |
| 13 | Caller ID | `route[TO_CARRIER]` | PAI host renders `VERIZON_SIP_IP`. `E164_EGRESS` and `RCF_FROM_PASSTHROUGH` are operator gates and are not touched. |

**Item 2: the advertised address**

- Set at the top of `request_route` from `is_in_subnet($si, VERIZON_SIP_NETS_DEF)` (ipops takes the comma list directly).
- Refined in `route[WITHINDIALOG]` for FreeSWITCH-originated in-dialog requests, from the echoed Route set or R-URI host, before `loose_route()`.
- Set in `route[TO_CARRIER]` Step 1b for Verizon destinations.
- Consumers: the outer entry of both Record-Route presets (5.8 rr accepts variables in `record_route_preset()`), `$fd`, Diversion, Contact and PAI in `route[TO_CARRIER]`, the three Contact rewrites in `route[WITHINDIALOG]`, and the Contact rewrite on FreeSWITCH replies in `REPLY_HANDLER` (`$avp(adv_ip)`, else `ADVERTISE_IP`).
- Non-Verizon traffic renders the identical `ADVERTISE_IP` strings.

**Item 3: egress**

- Step 1b (right after Step 1a): a validated carrier IP inside `VERIZON_SIP_NETS_DEF` sets `$var(vz_dst) = 1`.
- Ingress guard: `$Ri != "SIGNALING_VIP"` → immediate `503 Verizon Trunk Requires Signaling VIP` (`t_newtran()` + `t_reply()`, the same shape as the 8YY guard).
  - Why: a direct-IP attempt (`SBC_INTERNAL_IP`, 127.0.0.1, the external VIP) would strand its replies on the peer.
  - It is wider than the plan's `$Ri == SBC_INTERNAL_IP` on purpose.
- Step 9 (after and outside the `VIP_EGRESS` nest): `$fs = "udp:VERIZON_VIP:5060"`, so the Via renders the socket's advertise address.
- The 422 retry in `failure_route[CARRIER_FAILURE]` re-forces the socket from `$avp(adv_ip)`.
- The 5xx flips never target Verizon: Step 1a sets flags 8+9 for every validated `X-Carrier-IP`, and that is the only way into Step 1b.

**Item 6: attribution and probe naming**

- `X-Inbound-PoP: <zone>-orig` (substdef `VERIZON_POP`) is the key of migration 62's `carrier_trunk_health` `orig_map`: one origination row per zone, whatever gateway IP the call came from.
- Dispatcher `duid=verizon-<zone>` (then `-2`, …) is positional and only keys the `carrier_trunk_status` rows.
- The view maps group 13 to the Verizon `outbound`/`both` `carrier_trunks` row whose `source_ip` is the probed IP, shown as `verizon-<pop>`. No row → `verizon-unmapped-<ip>`, `trunk_enabled` NULL. So the order of `VERIZON_PROBE_IPS` never matters; put the IP on the row in TED first.
- The sidecar's `CARRIER_SETIDS` includes 13 and `DUID_NAMES` has the three zone duids.

**Item 7: toll-free ingress class**

| `VERIZON_TF_IPS` | Behaviour |
|---|---|
| set | `VERIZON_TF_SPLIT`: listed sources are the toll-free class (`$var(tf_src) = 1`), other Verizon sources are not. Ordinary `route[TF_INGRESS_CHECK]`. |
| unset | Mixed class: `$var(tf_skip) = 1`, the class check is skipped for Verizon sources (ATF-IP and the SIP Gateway share IPs). |

- FreeSWITCH's dialplan still answers 404 for unprovisioned numbers.
- Open (plan §8.1 item 7): whether the R-URI user is the dialed toll-free number or a translated DNIS.

**Item 13: number form.** The digit form Verizon wants is `VERIZON_NUMBER_FORMAT`, which applies to Verizon legs only. `E164_EGRESS` does not have to be decided for Verizon's sake.

### Transport — `VERIZON_TRANSPORT=udp|tcp`

Default `udp`. `tcp` (Verizon mode on only) emits `#!define VERIZON_TCP`.

| Site | udp (default) | tcp |
|---|---|---|
| `route[TO_CARRIER]` Step 9, Verizon destination | `$fs = udp:VERIZON_VIP:5060` | `$du = sip:<gw>:5060;transport=tcp` **and** `$fs = tcp:VERIZON_VIP:5060` |
| `failure_route[CARRIER_FAILURE]` 422 retry | re-forces `udp:` | re-pins `$du …;transport=tcp` + `tcp:` |
| Contact (B-leg INVITE, `REPLY_HANDLER` on FreeSWITCH replies, the three WITHINDIALOG rewrites) | `;transport=udp` | `route[VZ_TP]`: `;transport=tcp` when `$var(adv_ip)` is `VERIZON_SIP_IP`, `udp` otherwise |
| Outer Record-Route (both presets, all `fsn` variants) | `<sip:VERIZON_SIP_IP:5060;fs=…;lr>` | `<sip:VERIZON_SIP_IP:5060;transport=tcp;fs=…;lr>` (`$var(adv_rrtp)`, empty for non-Verizon) |
| FreeSWITCH-originated ACK, BYE, re-INVITE, UPDATE toward Verizon | r2-forced socket plus an explicit `$fs = udp:VERIZON_VIP:5060` pin | `route[VZ_TCP_EGRESS]`: next hop rebuilt as `sip:host:port;transport=tcp`, `$fs = tcp:VERIZON_VIP:5060` |
| Group-13 probes | `socket=udp:…` | `sip:<ip>:5060;transport=tcp`, `socket=tcp:VERIZON_VIP:5060` |
| Listens | udp + tcp on `.251` | unchanged: inbound from Verizon is accepted on either transport |

Why each tcp detail is there:

- **Both `$du` and `$fs`.** A tcp `$fs` with a UDP `$du` is a protocol mismatch that core `get_send_socket2()` silently resolves to the UDP sibling bind.
- **`;transport=tcp` on the outer Record-Route.** Verizon then sends its in-dialog requests over TCP, and the FreeSWITCH-side r2 double-pop resolves the second Route to the TCP bind.
- **`route[VZ_TCP_EGRESS]`.** Verizon's Contact may omit `;transport=tcp`. Without the rebuild the request falls back to UDP (proved by ablation). It runs at three sites (the `loose_route()` tail and both no-Route FreeSWITCH arms), gated on `$var(vz_dlg) == 1` and a non-self R-URI. The next hop is `$du` if `loose_route()` set one, else the R-URI.

Not changed by `tcp`: the 5xx flips, FreeSWITCH → SBC (UDP), and every Bandwidth, Sinch and PBX path.

**Probes over TCP (decided)**

- The probe follows the trunk's transport. Group 13 then exercises what calls use (Verizon's TCP listener, `tcp:5060` in the firewall rule, the gateway MSS clamp) and keeps a warm `.251` connection that the next INVITE reuses.
- The cost: **the standby reads group 13 Inactive for as long as it is standby.**
  - Why: its SYN leaves `.251`; the SYN-ACK returns through the gateway and the ILB to the **active** SBC, which has no such socket and answers RST.
  - The peer reply hand-off relays SIP replies; it cannot finish a TCP handshake.
  - One `dispatcher:dst-down` per boot. The zone signal stays correct because `carrier_trunk_health` is up when at least one SBC is up.
- UDP probes would keep the standby green but would monitor a path the calls no longer take.

**Peer hand-off and the stateless BYE with TCP**

| Situation | What happens |
|---|---|
| Steady state, reply to an INVITE | Arrives on the connection the sending SBC opened. Segments go to `VERIZON_VIP` = the active SBC = the sender. tm matches locally; no hand-off. |
| FreeSWITCH → Verizon BYE | `forward()`ed statelessly over TCP. Its 200 returns on that connection, has no transaction, and core sends it to FreeSWITCH by via2 over UDP. BYE is excluded from the hand-off. |
| After a flip | The ex-active's connections die (the new active RSTs their segments). Verizon opens a new connection to `VERIZON_SIP_IP:5060`, which reaches the new active. |
| Reply for a transaction the peer still owns (failback window) | The existing guard (`$Ri == VERIZON_VIP`) hands `$mb`, one framed SIP message, to the peer over UDP with `send_data()`. The peer's tm matches by branch and ignores the transport. |

- No hand-off code changed for TCP.
- A reply larger than the VPC MTU is IP-fragmented on that one internal hop.

**Before setting `tcp` in a zone**

1. Verizon accepts inbound TCP 5060 from `VERIZON_SIP_IP` (plan §10 #7). With `tcp_connection_lifetime=300` an idle connection closes after 5 minutes, and the next in-dialog request opens a new one from `.251`. Verizon must not rely on an existing connection.
2. The GCP firewall rule `vz-allow-verizon-sip` includes `tcp:5060`, not only `udp:5060`.
3. The gateways' MTU 1400 / TCP-MSS 1350 clamp (plan §3.3) applies in both directions. The SBC's `mtu lock 1400` routes also make the kernel advertise MSS 1360 on `.251` connections. Large INVITEs (Identity + div + SDP) then segment instead of fragmenting, which is the reason to choose TCP.
4. Set `VERIZON_TRANSPORT=tcp` on both SBCs (standby first) and recreate Kamailio. Check: the entrypoint log shows `TRANSPORT=tcp VERIZON_TCP=on`; `kamcmd dispatcher.list` shows group 13 with `;transport=tcp` / `socket=tcp:…` and `AP` on the active.

### U1: FreeSWITCH-side in-dialog requests leave from `.251`

- **The question:** for a FreeSWITCH → Verizon ACK or BYE (Route `[SIGNALING_VIP;r2=on, VERIZON_SIP_IP]`), does the r2 double-pop force the `.251` socket when the second Route's host is only *advertised*, not bound?
- **The answer: yes** (proved in the lab 2026-11-02, udp mode; see the verification record).
- **Why (5.8.8 source):**
  - `after_loose()` (`rr/loose.c` ~924-934) sees `r2` on the first Route, parses the second and calls `rr_do_force_send_socket(…, rr2on=1)` unconditionally.
  - That calls `grep_sock_info()` (`core/socket_info.c` ~712-790), which compares each socket's bind name, then its **advertise** name, then extra addresses.
  - The `.251` UDP bind is the only socket that advertises `VERIZON_SIP_IP`, so the first match can only be that bind (protocol 0 ⇒ the UDP list is searched first).
  - A miss would log `no socket found to match second RR` (WARN).

**The udp pin (added with the proof)**

- What: `route[WITHINDIALOG]` sets `$fs = "udp:VERIZON_VIP:5060"` in udp mode for FreeSWITCH-originated requests on Verizon dialogs (`$var(vz_dlg) == 1`, internal source, non-self R-URI), at the same three sites as the tcp `route[VZ_TCP_EGRESS]` calls.
- Shape of each site: `#!ifdef VERIZON_MODE` / `#!ifdef VERIZON_TCP` … `#!else` udp pin `#!endif` / `#!endif`.

| Site | What broke without the pin | Effect of the pin |
|---|---|---|
| No-Route FreeSWITCH arms | A no-Route ACK/BYE has no r2 pop, so `mhomed` chose the NIC socket with `Via: ADVERTISE_IP`, which Verizon cannot reach. | Fixed. FreeSWITCH normally cannot produce this shape (both legs are Record-Routed), so the pin costs nothing. |
| `loose_route()` tail | Nothing on the proved path. | Removes the dependency on the advertise-name lookup and on FreeSWITCH echoing the outer Route verbatim. |

### Verizon SE options — `VERIZON_REFRESHER` / `VERIZON_NUMBER_FORMAT`

Two open questions to Verizon's sales engineer (plan §8.6 U3, §10 #13 and #17) are `.env` settings, not code changes.

- Both apply only in Verizon mode and only to Verizon-bound requests (`$var(vz_dst)` / `$avp(adv_ip) == VERIZON_SIP_IP`).
- Both default to today's behaviour and follow the compile-out contract.
- Set them on both SBCs of a zone, then recreate Kamailio. The entrypoint log shows `REFRESHER=… VERIZON_REFRESHER_UAS=… NUMBER_FORMAT=… NUMFMT_EFFECTIVE=…`.

**`VERIZON_REFRESHER=uac|uas`**

| Site | Default (`uac`) | `uas` |
|---|---|---|
| `route[TO_CARRIER]` Step 3, Verizon destination | `Session-Expires: 1800;refresher=uac` | `1800;refresher=uas` (Bandwidth and Sinch keep uac) |
| `failure_route[CARRIER_FAILURE]` 422 retry toward Verizon | `3600;refresher=uac` | `3600;refresher=uas` (keyed on `$avp(adv_ip)`) |
| `REPLY_HANDLER`: Verizon answers `refresher=uas` with an interval we keep (90 to 1800) | relayed to FreeSWITCH as `;refresher=uac` | relayed as `;refresher=uas` |
| `REPLY_HANDLER`: an interval we clamp (below 90, above 1800, unparseable), or Verizon says uac | `1800` or kept, `;refresher=uac` | unchanged (uac) |

What `uas` means for us:

- RFC 4028 §7.4: the request's `refresher` is a preference; the answering side sets the final value in its 2xx.
- Why the reply rule changes too: today `REPLY_HANDLER` rewrites every carrier answer to `uac`, so FreeSWITCH always refreshes. If only the offer changed, FreeSWITCH's refresh re-INVITE would take the refresher role back from Verizon every time.
- With `uas`, FreeSWITCH (external profile, `enable-timer` on) does not refresh. It answers Verizon's refreshes, which arrive through `route[FROM_NET_INDIALOG]` (stateless, any SBC). It sends BYE only if no refresh arrives by expiry (interval − min(32, interval/3)).
- Why we keep `uac` when we change Verizon's interval: if Verizon answers `3600;uas` and we relay `1800;uas`, FreeSWITCH's expiry (about 1768 s) comes before Verizon's refresh (1800 s). FreeSWITCH must then be the refresher. This is the "lowering is always safe" rule.
- The trade-off: with `uas` the call depends on Verizon's refreshes reaching FreeSWITCH. A lost refresh ends the call at expiry.
- The B-leg dial-string variables (`sip_session_timeout`, `sip_minimum_session_expires`, `enable_timer`) are inert; the B-leg timer is whatever the 2xx says.

**`VERIZON_NUMBER_FORMAT=asis|e164|11|10`**

| Value | Form |
|---|---|
| `asis` | What FreeSWITCH sent (or the `E164_EGRESS` result when that is on) |
| `e164` | `+1NXXNXXXXXX` |
| `11` | `1NXXNXXXXXX` |
| `10` | `NXXNXXXXXX` |

- `route[VZ_NUMFMT]` converts a NANP user part in any of the three shapes. Everything else passes untouched: international numbers, short codes, `;npdi`-style user parameters, alpha users, empty values.
- What FreeSWITCH sends today on an RCF B-leg is mixed: R-URI and To = `forward_to` (+E.164), From and Diversion = the 10-digit RCF DID, `X-Original-CID` (the PAI user) = +E.164.
- The output depends only on the 10-digit national number, so `E164_EGRESS` plus a format gives the format.

Sites in `route[TO_CARRIER]`, all gated on `$var(vz_dst) == 1`:

| Step | What is rewritten | Why there |
|---|---|---|
| 2, after the `E164_EGRESS` block | `$var(from_e164)` (so the Contact user follows From) and the R-URI user | `$rU` sets the new URI, not a lump, so a second write is safe. |
| 3 | `$var(div_user)`, before the Diversion rebuild | |
| 5b, after `msg_apply_changes()` | The PAI user, then `$fU` and `$tU` | With `E164_EGRESS` on, `$fU`/`$tU` already carry a lump from Step 2. A second write before `msg_apply_changes()` would stack two lumps on the same bytes. |

- In-dialog requests are not rewritten; FreeSWITCH's ACK/BYE/re-INVITE carry its own From/To users. Dialogs match by tags (RFC 3261 §12), not by user parts.
- **STIR is unaffected.** Step 8.5 derives `orig`, `dest` and `div` through `route[STIR_TN_CANON]`, so all three wire forms sign as `1NXXNXXXXXX`. The inbound chain is re-emitted verbatim.
- **Inbound needs no setting.** Kamailio never rewrites the inbound R-URI. FreeSWITCH's dialplan admits all three shapes, and `inbound_router.lua` `normalize_did` plus `db_client` `validate_did` turn the lookup key into +E.164, which is what migration 31's CHECK constraints force stored DIDs to be.

### Unverified in the lab: prove in the zone before turn-up

| Item | What to prove | How to see it |
|---|---|---|
| U2 | `.251`-sourced packets take the next-hop-ILB route to the gateway and are translated to `VERIZON_SIP_IP`; gateway-forwarded packets with a Verizon source are delivered by the ILB to the active SBC. | Homer at turn-up: a FreeSWITCH-side hangup shows the BYE from `10.x.0.251` with one `Via: <VERIZON_SIP_IP>`, and its 200 OK. |
| U3 | Verizon's refresher expectation. | An answer from Verizon; then `VERIZON_REFRESHER`. |
| Health check | The ILB's VIP-addressed `/healthz` on `VERIZON_VIP:8080` (same check as the signaling ILB; expected to pass once the bind exists). | GCP backend health. |
| TCP | Verizon's TCP acceptance and timers; the firewall and ILB path for TCP (SYN-ACK return through the gateway translation); the standby-RST behaviour on the real ILB. | Group 13 `AP` on the active after switching. |
| `refresher=uas` on FreeSWITCH | That sofia-sip on the production build honours a relayed `refresher=uas` as described (the harness has no FreeSWITCH). | One call held past the interval: Homer shows Verizon's refresh, FreeSWITCH's 200, and no FreeSWITCH refresh. |
| What Verizon accepts | Number form, From/PAI rules. | Verizon's answer. |

## Verification record

Docker harness, Kamailio 5.8.8 image, all peers on `lo`. **The harness and the `kamcheck/…` suites are not in this repo.** Carried over, not re-run on 2026-12-22.

| Date | Scope | Result |
|---|---|---|
| 2026-10-30 | Base mode, udp. `kamailio -c` on both on-renders (mixed and split); real boot; throwaway Postgres. | 29/29 live SIP checks. |
| 2026-10-30 | Off renders against the pre-Verizon template (production env, legacy env, both forced-off envs). | `cmp` identical. |
| 2026-11-02 | `VERIZON_TRANSPORT`. | udp 46/46 + 5 log checks; tcp 49/49 + 2 log checks. |
| 2026-11-02 | U1 and the udp pin (`kamcheck/test_u1.py`). | 81/81 + 4/4 with the pin; 79/81 + 4/4 before it (only the two no-Route checks failed). |
| 2026-11-02 | SE options (`kamcheck/test_vzopts.py`). | Six configurations, 42 to 68 checks each, all pass. Inbound lookup Lua harness 46/46. |

**2026-10-30, base mode: what the 29 checks covered**

- `kamcmd dispatcher.list` shows group 13 on `socket=udp:10.128.0.251:5060`; `corex.list_sockets` shows the `.251` bind advertising the SIP IP.
- OPTIONS from a Verizon source → 200.
- Inbound 8YY INVITE from a mixed-class source delivered to FreeSWITCH `:5080` with Record-Route `[SIGNALING_VIP;r2;fs=5080, VERIZON_SIP_IP;fs=5080]`, `X-Inbound-Carrier: verizon`, `X-Inbound-PoP: central-orig`, `X-Inbound-TC: tc4`; spoofed attribution stripped.
- FreeSWITCH's 200 OK relayed with Contact host = `VERIZON_SIP_IP`.
- An INVITE from outside the nets is not admitted as carrier ingress.
- B-leg INVITE with a Verizon `X-Carrier-IP` leaves from UDP source `10.128.0.251` with Via, From, Contact, PAI, Diversion and outer Record-Route = `VERIZON_SIP_IP`; internal headers stripped.
- Verizon's 200 OK (RFC1918 SDP, `Session-Expires: 30`) relayed to FreeSWITCH with SDP intact, SE normalised to 1800, Contact untouched.
- The same B-leg through the direct SBC IP is rejected `503 Verizon Trunk Requires Signaling VIP` and never sent.
- A Bandwidth-bound control B-leg is unchanged (VIP-sourced, all `ADVERTISE_IP`).

**2026-11-02, transport**

- udp renders are `cmp`-identical to the pre-feature branch with Verizon on (`VERIZON_TRANSPORT` unset, `udp`, and garbage → WARNING). Off renders identical (legacy, dedicated, and `tcp` with the mode off → NOTE). `dispatcher.list` identical.
- tcp covered:
  - probes over TCP from `.251` (Via `SIP/2.0/TCP VERIZON_SIP_IP`, dispatcher `AP`);
  - the B-leg INVITE over TCP with Contact and outer Record-Route `;transport=tcp`, nothing on UDP; it rode the probe's connection;
  - Verizon's 200 on that connection relayed to FreeSWITCH (SDP intact, SE 1800);
  - FreeSWITCH ACK, re-INVITE and BYE over TCP with one SBC Via, even when Verizon's Contact had no `;transport`;
  - the BYE's 200 stateless to FreeSWITCH;
  - inbound INVITE over TCP with the 200 back on the same connection; the A-leg FreeSWITCH BYE over TCP; inbound over UDP still accepted;
  - the 422 retry over TCP;
  - the hand-off (byte-identical copy at the peer, no leak to FreeSWITCH; a BYE reply over TCP is not handed off);
  - the Bandwidth control leg unchanged.
- Negative controls: the pre-feature config fails 9 of 24 of the same checks; with `VZ_TCP_EGRESS` neutered, FreeSWITCH's ACK/re-INVITE/BYE leave over UDP.

**2026-11-02, U1**

- Setup: fake FreeSWITCH and Verizon on `lo`; `recvfrom()` gives the sending socket. `corex.list_sockets` shows `udp:10.128.0.251:5060 advertise udp:35.184.132.124:5060`; nothing binds the SIP IP.
- Cases: B-leg ACK, re-INVITE and BYE; A-leg BYE. Each with the Route set (a) hand-written and comma-joined (exact entries including `ftag`/`did`, and the minimal shape) and (b) derived the way a UA does (B-leg: the Record-Route Verizon echoed in its 200, reversed; A-leg: the INVITE's Record-Route in order).
- Result in every case: UDP source `10.128.0.251:5060`; top Via `SIP/2.0/UDP 35.184.132.124:5060`; exactly one SBC Via plus FreeSWITCH's; no Route left; R-URI = Verizon's Contact; Contact = `VERIZON_SIP_IP`; one transaction; no copy back toward FreeSWITCH; no `routed to self` or rr WARN. Verizon's 200 reached FreeSWITCH for both BYEs and the re-INVITE.
- This held on the config before the pin was added.
- Negative control: the same BYE with a second Route host that no socket binds or advertises left `udp:ADVERTISE_IP` with `Via: ADVERTISE_IP`, and rr logged the WARN. With the pin, that BYE leaves `.251` anyway.
- Renders with the pin: Verizon-off renders `cmp`-identical to before; udp renders gain only the pin; the tcp render changes only by directive lines and the inert `#!else`. `kamailio -c` rc=0 for every render.

**2026-11-02, SE options**

- Renders: every default env (legacy, dedicated, Verizon udp/tcp/bogus transport, explicit `uac`/`ASIS`, bogus values → WARNING, options set with Verizon off → NOTE) is `cmp`-identical to the pre-change config, for `kamailio.cfg` and `dispatcher.list`.
- `kamailio -c` rc=0 for uas/uac × e164/11/10/asis × udp/tcp, and with STIR + `E164_EGRESS` on.
- Live results (expectations read from the rendered defines): e164/udp/STIR 56/56; 11/udp/E164_EGRESS/STIR 56/56; 10/tcp/STIR 68/68; uac+e164/udp 42/42; uas+asis/tcp/STIR 68/68; default/udp/STIR 56/56.
- Covered: every header user per format on the INVITE and on the 422 retry (tcp); non-NANP untouched; the Bandwidth control leg unchanged in every mode (numbers, `refresher=uac`, a Bandwidth `uas` answer still relayed as uac); STIR base (gateway-C) and div claims canonical with the chain verbatim; the three `REPLY_HANDLER` refresher cases; inbound 10-digit, 11-digit and +E.164 DID/8YY from a Verizon source delivered unchanged.
- Negative control: the pre-change config with expectations forced to uas+e164 / uac+10 fails 10/50 and 9/62.
- Earlier suites unchanged: 46/46+5/5, 49/49+2/2, 81/81+4/4.
- Inbound lookup: a Lua harness drives the real `inbound_router.lua`, `db_client.lua` and `number_utils.lua` against a Postgres built from `docker/postgres/init`: 46/46 (all six shapes found and bridged to `forward_to`; unowned numbers 404 in every shape).

## History

| Date | Event |
|---|---|
| 2026-10-30 | Verizon mode merged, dark. Plan items 1 to 13; item 11 (TCP) left as an option. |
| 2026-10-30 | Pre-existing quirk found and fixed while building this: a carrier reply handed over by the peer SBC arrived with `$si` = the peer's VPC IP and was treated as a FreeSWITCH reply in `REPLY_HANDLER` (Contact rewritten to our VIP, SDP scrubbed, the item-8 gate never matching). For a Verizon dialog in the failback window that meant the item-12 `481` path. Fix: `route[REPLY_SRC]` (`docker/kamailio/CLAUDE.md` §8.12); the item-8 gate now reads `$var(reply_src)`. |
| 2026-11-02 | `VERIZON_TRANSPORT`; U1 proved and the udp pin added; `VERIZON_REFRESHER` and `VERIZON_NUMBER_FORMAT`. |
| 2026-11 | The 422 retry fix (#171) merged in: the retry leaves over UDP and TCP and carries exactly one Session-Expires pair (`docker/kamailio/CLAUDE.md` §4.8). |
