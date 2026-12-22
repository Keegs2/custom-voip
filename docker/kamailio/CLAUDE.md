# Kamailio SBC guide

Kamailio 5.8 is the Session Border Controller: the only way SIP gets into or out of a zone. It carries no media.

## Start here

**What it does**

- Admits SIP from carriers (static trust or the `carrier_trunks` table) and from customer PBXs (`trunk_auth_ips`), and drops or blocks everything else.
- Sends new calls to the zone's ACTIVE FreeSWITCH (dispatcher group 1, FS-1 first, FS-2 only while FS-1 is down).
- Sends FreeSWITCH's outbound legs to the carrier that FreeSWITCH picked (`X-Carrier-IP`), or to a customer PBX (`X-PBX-Dest`).
- Hides the topology: rewrites Contact, From/PAI hosts and SDP, strips internal `X-` headers, adds Record-Route.
- Signs STIR/SHAKEN on carrier-bound legs and hands the real outcome back to FreeSWITCH.
- Reports health: `GET /healthz` for the load balancers, `GET /metrics` for vmagent, HEP to Homer.

**Key files**

| Path | What it is |
|---|---|
| `docker/kamailio/kamailio.cfg` | The whole routing script. Mounted as a template; `__PLACEHOLDER__` tokens are filled at container start. |
| `docker/kamailio/entrypoint.sh` | Renders the template from env vars, adds the VIPs to loopback, starts Kamailio. **Copied into the image**, so a change needs a rebuild. |
| `docker/kamailio/dispatcher.list` | Dispatcher groups template (FreeSWITCH, carrier keepalives, peer SBC, Verizon). |
| `docker/kamailio/Dockerfile` | Debian bookworm + Kamailio 5.8 packages. |
| `docker-compose.sbc.yml` | Production SBC VM: `kamailio`, `vmagent`, `node-exporter`, `carrier-monitor`. Lists every env var the container may see. |
| `docker-compose.stir-key.yml` (untracked, on each SBC) | Mounts the STIR signing key. Must be on every recreate. |
| `docker-compose.stir-cafile.yml` | Mounts the STI-PA trust bundle directory for inbound verify. |
| `.env.sbc.example` | Template for `/opt/revup/.env` on an SBC. |
| `infra/stir/` | STIR tooling: `deploy-sbc-signing.sh`, `deploy-sbc-verify.sh`, trust-bundle refresh scripts, the public x5u certificate. |
| `docker/kamailio/docs/STIR.md` | Full reference for §8.13 and §8.14 (STIR/SHAKEN Identity handling, `X-Stir-Outcome`). |
| `docker/kamailio/docs/VERIZON.md` | Full reference for §8.15 (Verizon mode, dark). |
| `tests/test_kamailio_trunk_auth_strip.py` | Static check that every FreeSWITCH-bound ingress strips the trunk identity headers (runs in CI). |

**Commands** (on the SBC VM, repo at `/opt/revup`, one line each)

```bash
# Deploy: recreate with the SAME compose files the container was started with (keeps the STIR key overlay)
cd /opt/revup && sudo git pull
F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' | sed 's/,/ -f /g') && sudo docker compose -f $F up -d --build kamailio
# Gate: wait for the entrypoint to finish rendering, then check the rendered config
sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg
# What the entrypoint decided (modes, forced-off features, warnings)
sudo docker logs voip-kamailio 2>&1 | grep -E 'templated|hand-off|Verizon mode|VIP egress|WARNING|NOTE'
# Drain this SBC (both load balancers move to the peer in about 10-12 s; auto-expires after 1 h) and restore
sudo docker exec voip-kamailio kamcmd htable.seti maint drain 1
sudo docker exec voip-kamailio kamcmd htable.delete maint drain
curl -s http://127.0.0.1:8080/healthz
# Reads
sudo docker exec voip-kamailio kamcmd dispatcher.list
sudo docker exec voip-kamailio kamcmd dlg.stats_active
sudo docker exec voip-kamailio kamcmd htable.dump blocked
sudo docker exec voip-kamailio kamcmd corex.list_sockets
```

There is no Kamailio unit-test suite in this repo. The docker harness suites named in §4.8 and in `docker/kamailio/docs/VERIZON.md` (`kamcheck/…`) are not in the repo.

**Rules**

| Rule | Why |
|---|---|
| Recreate Kamailio with the container's own compose file list (command above). | `docker-compose.sbc.yml` alone drops the STIR key mount; signing fails open and calls go out unsigned (outage 2026-10-15 → 10-23). |
| `sleep 20` before `kamailio -c`. | The entrypoint runs its `sed -i` passes one after another; an early check reports a bogus parse error near the `__STIR_SHAKEN_SIGN_DEFINE__` line. |
| Standby SBC first, then the active. Both SBCs of a zone get the same `.env` feature settings. | Each active recreate is one load-balancer flip (about 10-12 s); setups in flight are lost. |
| In `route[TO_CARRIER]`: add Contact and Session-Expires, then `msg_apply_changes()`, then `record_route_preset()`. Never touch Via. | Wrong order silently discards all header cleanup, or creates no dialog (BYE 404), or corrupts the message (§8.1, §8.2, §8.4). |
| Never give a carrier or PBX in-dialog request to `loose_route()`. | R-URI is our own VIP, so rr runs strict-router recovery and destroys the route set: BYE loops, 481/408 (§8.10). |
| Never run `route[NAT_DETECT]` on FreeSWITCH traffic. | It leaks private IPs into Via and overwrites FreeSWITCH's Contact (§8.3). |
| A new env-gated feature must render byte-identical when off. | Zones are rolled one SBC at a time; an unset variable must change nothing (§3.2). |
| Every lookup in `carrier_trunks` by IP filters `direction`. | One IP can hold an inbound row and an outbound row (Sinch `.25`); the wrong row would validate (§4.3). |
| Any header FreeSWITCH trusts (`X-Trunk-ID`, `X-Inbound-*`, `X-Stir-Outcome`, …) is stripped at every ingress before it is stamped. | mod_sofia keeps the first copy of a repeated header, so a sender's copy would win (§4.6, §8.14). |
| Do not load `topoh`, and do not sweep dialogs with `dlg.end_dlg` after a flip. | topoh fights the manual cleanup (§8.8); the sweep sends BYEs to live calls (§8.11). |
| A `dispatcher.list` change needs a container restart; `kamcmd dispatcher.reload` alone is not enough. | The repo file is a template that is rendered only at container start; `dispatcher.reload` re-reads the old rendered file (§5). |

**Read next**

| Task | Go to |
|---|---|
| Which route handles a given message | [Request path through kamailio.cfg](#request-path-through-kamailiocfg) |
| Meaning of a flag, htable, dialog variable or compile-time switch | [Lookup tables](#lookup-tables) |
| Add or change an env variable, or add an env-gated feature | §3.2, §6 |
| Add a carrier (runtime row or static IP) | §9 "Adding a carrier", §4.6.1, §5 |
| Change carrier egress, failover or the 422 retry | §4.3, §4.8 |
| Change in-dialog routing (BYE/ACK/re-INVITE) | §4.2, §8.7, §8.10 |
| Session timers | §4.9, §8.6 |
| Active/standby behaviour, drain, peer reply hand-off | §8.11, §8.12, `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` |
| STIR/SHAKEN signing, verify, outcome hand-back | §8.13, §8.14 (rules here), `docker/kamailio/docs/STIR.md` (full reference), `docs/STIR_SHAKEN_IMPLEMENTATION_PLAN.md` |
| Verizon mode (dark) | §8.15 (rules here), `docker/kamailio/docs/VERIZON.md` (full reference), `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` |
| The whole call path across SBC, FreeSWITCH and carriers | `docs/agents/TELEPHONY.md` |
| What FreeSWITCH sends and expects | `docker/freeswitch/CLAUDE.md`, `docker/freeswitch/scripts/CLAUDE.md` |
| Per-VM env values, IPs, deploy steps | `docs/agents/ENVIRONMENT.md`, `docs/agents/GCP.md`, `docs/agents/DEPLOY.md` |

Section numbers below (§1 to §9, §4.6.1, §8.10 to §8.15, …) are cited from code comments and other guides. Do not renumber them.

**Where §8.13, §8.14 and §8.15 live.** This guide keeps each of those headings with its state and its rules. The full text is in `docker/kamailio/docs/STIR.md` (§8.13, §8.14) and `docker/kamailio/docs/VERIZON.md` (§8.15), under the same numbers and headings. A citation of "`docker/kamailio/CLAUDE.md` §8.13/§8.14/§8.15" resolves here first and continues there.

## Request path through kamailio.cfg

Route names are exactly as in `docker/kamailio/kamailio.cfg`. Every request first runs the common head of `request_route`:

`sip_trace()` + flag 22 → Max-Forwards → trust classification (flag 5) → `blocked` htable → `sanity_check` → (untrusted only) pike + `route[SCANNER_DETECT]` → CANCEL handling → retransmission absorb → `has_totag()` → `route[WITHINDIALOG]`.

| Message | Recognised by | Routes, in order | Ends at |
|---|---|---|---|
| Carrier INVITE, static trust (Bandwidth, Sinch; Verizon when `VERIZON_MODE`) | `$si` matches the carrier defines | `request_route` (A-leg `record_route_preset`) → `route[TF_INGRESS_CHECK]` → `bw_dedup` → `bw_cps` → `dlg_manage()` → strip and stamp `X-` headers, capture Identity, optional `secsipid_check_identity` → `route[NAT_DETECT]` → `route[DISPATCH]` → `route[RELAY]` | FreeSWITCH `:5080` |
| Carrier INVITE, DB trust | no static match, row in `carrier_trunks` (`inbound`/`both`, enabled) | `request_route` (untrusted gates, A-leg preset) → `route[TRUNK_AUTH]` (no row, returns) → `route[CARRIER_TRUST]` → `route[TF_INGRESS_CHECK]` → `bw_dedup` → `carrier_cps` → `route[NAT_DETECT]` → `route[DISPATCH]` → `route[RELAY]` | FreeSWITCH `:5080` |
| Customer trunk INVITE | row in `trunk_auth_ips` joined to an enabled `sip_trunks` row | `request_route` (untrusted gates, A-leg preset) → `route[TRUNK_AUTH]` (`trunk_cps`, stamp `X-Trunk-ID`/`X-Customer-ID`/`X-Max-Channels`) → `route[DISPATCH]` → `route[RELAY]` | FreeSWITCH `:5080` |
| Unknown source INVITE | neither table matches | `request_route` → `route[TRUNK_AUTH]` → `route[CARRIER_TRUST]` → `403 Forbidden` | reply |
| FreeSWITCH INVITE to a carrier | internal source, User-Agent matches `VoicePlatform` or `FreeSWITCH`, no `X-PBX-Dest` | `request_route` (no preset here) → `route[TO_CARRIER]` (Steps 1a, 1, 1b, 2 … 9; uses `route[TF_CLASSIFY]`, `route[TN_E164]`, `route[STIR_TN_CANON]`, `route[STIR_BASE_ORIG]`, `route[STIR_EMIT_CHAIN]`, `route[VZ_NUMFMT]`) → `branch_route[TO_CARRIER_BRANCH]` | carrier PoP |
| FreeSWITCH INVITE to a customer PBX | same, with `X-PBX-Dest` | `request_route` PBX branch (inline: `$du`, header fixes, Identity ownership, `record_route()`, SDP) → `t_relay()` | PBX `:5060` |
| Internal non-FreeSWITCH INVITE, or `SIPP_TESTING_IP` | internal source without the FreeSWITCH User-Agent, or `$si == SIPP_TESTING_IP` | `request_route` test branch (`$dlg_var(test_path)`) → `route[NAT_DETECT]` → `route[DISPATCH]` | FreeSWITCH `:5080` |
| In-dialog from a carrier or PBX (BYE, ACK, re-INVITE, UPDATE) | has To-tag, external source, R-URI is ours | `route[WITHINDIALOG]` head arm → `route[FROM_NET_INDIALOG]` → `route[TO_FS_INDIALOG]` → `route[RELAY]`. **No `loose_route()`.** | owning FreeSWITCH, port from `;fs=` |
| In-dialog from FreeSWITCH | has To-tag, internal source | `route[WITHINDIALOG]` → `loose_route()` (r2 double-pop) → Contact/SDP hiding → BYE: `forward()` stateless; other methods: `route[RELAY]` | carrier or PBX, from the VIP socket |
| In-dialog without Route (degenerate) | `loose_route()` fails | `route[WITHINDIALOG]` no-Route arms: R-URI ours → `route[TO_FS_INDIALOG]`; from FreeSWITCH → carrier; else `404` | see §4.2 |
| CANCEL | method | `request_route`: `t_check_trans()` → `route[RELAY]`; else `481` to flag-5 sources, silent drop for others | §4.1 |
| OPTIONS | method, no To-tag | `request_route`: untrusted flood count (`ipcalls`) → `503` if no FreeSWITCH is up and the source is external (`FS_AWARE_OPTIONS`) → `200 OK` | reply |
| REGISTER | method | `request_route` → `403` | reply |
| Reply (any) | — | `reply_route` (strip `X-Stir-Outcome`; trace and peer hand-off for transaction-less replies) → tm → `onreply_route[REPLY_HANDLER]` or `onreply_route[PBX_REPLY_HANDLER]` (both call `route[REPLY_SRC]`) | §4.9 |
| Carrier leg fails | negative final or timeout on a `TO_CARRIER` branch | `failure_route[CARRIER_FAILURE]` (422 retry, then flag 8 / flag 9 flips for legacy legs) | §4.8 |
| FreeSWITCH fails a new call | 500/503/408 from the dispatched FreeSWITCH | `failure_route[DISPATCH_FAILURE]` (`ds_next_dst()`) | §4.8 |
| In-dialog request hits the wrong FreeSWITCH profile or node | 481 after a guessed port or node | `failure_route[FS_PORT_FAILOVER]` (one retry) | §8.9 |
| PBX delivery fails | any failure on the `X-PBX-Dest` leg | `failure_route[TRUNK_DELIVERY_FAILURE]` → `503` | §4.8 |
| HTTP `GET /healthz`, `GET /metrics` on `:8080` | xhttp | `event_route[xhttp:request]` | §3.4 |
| Dispatcher destination up or down | dispatcher | `event_route[dispatcher:dst-up]`, `event_route[dispatcher:dst-down]` (set `fshealth`, `peerhealth`, `dsmon`) | §5 |

## Lookup tables

### Routes

| Route | Purpose | Detail |
|---|---|---|
| `request_route` | Entry for every request | §4.1 |
| `route[IS_INTERNAL_SOURCE]` | True when `$si` is in the Docker, loopback, VPC or media subnet | §4.1 |
| `route[REPLY_SRC]` | Classifies a reply's real sender (handles peer hand-off) | §8.12 |
| `route[WITHINDIALOG]`, `route[FROM_NET_INDIALOG]`, `route[TO_FS_INDIALOG]` | In-dialog routing | §4.2, §8.10 |
| `route[VZ_TP]`, `route[VZ_TCP_EGRESS]`, `route[VZ_NUMFMT]` | Verizon helpers (compiled only in Verizon mode) | §8.15 |
| `route[NAT_DETECT]` | `force_rport()` + Contact fix for external sources | §4.7 |
| `route[SCANNER_DETECT]` | INVITE flood block for untrusted sources | §4.10 |
| `route[TRUNK_AUTH]` | Customer PBX IP authentication | §4.6 |
| `route[CARRIER_TRUST]` | DB-backed carrier admission | §4.6.1 |
| `route[TF_CLASSIFY]`, `route[TF_INGRESS_CHECK]` | Toll-free (8YY) classification and ingress class check | §4.6.2 |
| `route[DISPATCH]` | Pick the FreeSWITCH for a new call | §4.5 |
| `route[TO_CARRIER]` | Outbound leg to a carrier | §4.3 |
| `route[TN_E164]` | Normalises one number to +E.164 (`E164_EGRESS` only) | §4.3 |
| `route[STIR_TN_CANON]`, `route[STIR_EMIT_CHAIN]`, `route[STIR_BASE_ORIG]` | STIR helpers | §8.13 |
| `route[RELAY]` | Generic stateful relay | §4.4 |
| `failure_route[CARRIER_FAILURE]`, `[DISPATCH_FAILURE]`, `[FS_PORT_FAILOVER]`, `[TRUNK_DELIVERY_FAILURE]` | Failure handling | §4.8, §8.9 |
| `reply_route`, `onreply_route[REPLY_HANDLER]`, `onreply_route[PBX_REPLY_HANDLER]` | Reply handling | §4.9 |
| `branch_route[BRANCH_FAILURE]`, `branch_route[TO_CARRIER_BRANCH]` | Debug log only | — |
| `event_route[xhttp:request]` | `/healthz` and `/metrics` | §3.4 |
| `event_route[dispatcher:dst-up]`, `[dispatcher:dst-down]`, `[htable:mod-init]`, `[dialog:end]` | Health mirrors and table seeding | §5 |

### Flags

| Flag | Set where | Meaning |
|---|---|---|
| 4 | `request_route`, every initial INVITE | Dialog tracking (`dlg_flag`). |
| 5 | `request_route` trust block; `route[CARRIER_TRUST]` on a hit | Trusted source: skips the blocklist, pike and scanner detection. |
| 8 | `route[TO_CARRIER]` Step 1a (validated `X-Carrier-IP`); `failure_route[CARRIER_FAILURE]` | In-trunk failover already used. Set up front for table-driven legs so Kamailio never flips. |
| 9 | Same two places | Cross-trunk fallback to TC4 already used. |
| 22 | `request_route`, first line | siptrace `trace_flag`: tm callbacks trace forwarded branches and replies. |
| branch flag 6 | `route[NAT_DETECT]` | Source looked NATed. Nothing reads it today. |

### Hash tables

| Table | Key | TTL | Used for |
|---|---|---|---|
| `blocked` | source IP | 300 s | Blocklist: requests from the IP are dropped silently. |
| `ipreputation` | source IP | 24 h | Malformed-SIP count; more than 10 blocks the IP. |
| `ipcalls` | `<ip>::inv`, `<ip>::options` | 60 s | INVITE and OPTIONS flood counters for untrusted sources. |
| `failedauth` | — | 1 h | Declared, never read or written. |
| `bw_dedup` | `<From user>::<To user>` | 3 s | Carrier duplicate-INVITE suppression (482). Shared by all carriers. |
| `bw_cps` | source IP | 1 s window | Static-carrier CPS backstop (`BW_CPS_LIMIT`). |
| `carrier_cps` | `<carrier>::<pop>` | 1 s window | DB-trusted carrier CPS (row `cps_limit`). |
| `trunk_cps` | `<trunk id>::cps` | 1 s window | Customer trunk CPS (`sip_trunks.cps_limit`). |
| `maint` | `drain` | 1 h | Maintenance drain flag; present ⇒ `/healthz` 503. |
| `fshealth` | `fs_up` (+ `fs1_up`, `fs2_up` with `FS_HA_PAIR`) | none | Mirror of dispatcher group 1; drives `/healthz`, FS-aware OPTIONS and the `;fsn=` choice. |
| `peerhealth` | `up` | none | Mirror of dispatcher group 10 (only with `SBC_PEER_HANDOFF`). |
| `dsmon` | `gen` | none | Counter bumped on every dispatcher state change; the carrier-monitor sidecar polls it. |

### Per-call state

| Name | Kind | Meaning |
|---|---|---|
| `$dlg_var(fs_port)` | dialog | `5080` (A-leg, internal profile) or `5090` (B-leg, external profile). Fallback only; the `;fs=` marker is authoritative (§8.9). |
| `$dlg_var(fs_node)` | dialog | `1` or `2`: which FreeSWITCH owns the call (`FS_HA_PAIR`). The `;fsn=` marker carries the same across SBCs. |
| `$dlg_var(test_path)` | dialog | `1` for SIPp/test dialogs; they use the TEST-PATH branches in `route[WITHINDIALOG]`. |
| `$dlg_var(inbound_identity)`, `verstat`, `verstat_source`, `inbound_attest` | dialog | STIR data captured at carrier ingress (§8.13). |
| `$avp(stir_outcome)` | transaction | The `X-Stir-Outcome` value for this leg (§8.14). |
| `$avp(carrier_ip)`, `$avp(cf_ru)`, `$avp(cf_du)` | transaction | Current carrier destination and the last flip target (§4.8, §8.12). |
| `$avp(adv_ip)` | transaction | The advertised address for this leg (Verizon mode, §8.15). |
| `$avp(fs_port_guess)`, `fs_host_guess`, `fs_port_used`, `fs_node_used`, `fs_port_retried` | transaction | State for the one-shot 481 retry (§8.9). |
| dialog profile `carrier_trunk` | dialog profile | `<label>:inbound` / `<label>:outbound`; read by `/metrics` as `trunk_active_calls`. |

Dispatcher groups are in §5. Environment variables are in §6. Compile-time switches are in §3.2.

## 1. Component Role

Kamailio is the SBC for the RCF-V1 platform: the single entry and exit point for SIP between the public network and FreeSWITCH.

- **Topology hiding.** Strips internal IPs (Docker, VPC, loopback) from outbound headers and SDP. Done by hand with `remove_hf()`, `append_hf()` and `subst_body()`; the topoh module is not loaded (§8.8).
- **Attack protection.** pike (50 requests/s per IP), the `blocked` htable, `route[SCANNER_DETECT]`, OPTIONS flood counting. Flag-5 sources skip all of it.
- **FreeSWITCH selection.** Dispatcher group 1. With `FREESWITCH_IP_2` set (LIVE in all zones since 2026-08-31): `ds_select_dst("1", "8")`, FS-1 priority 10, FS-2 priority 5, strict active/standby with automatic failback. With it unset: one destination, `ds_select_dst("1", "4")`. It is never load-sharing (§4.5).
- **Carrier keepalive.** Dispatcher OPTIONS every 5 s to the carrier IPs (§5). This keeps the GCE UDP pinhole open (30 s idle timeout) and feeds carrier health reporting.
- **Customer trunk authentication.** Source IP against `trunk_auth_ips` → `sip_trunks`, with per-trunk CPS (§4.6).
- **Session timers.** Adds `Session-Expires`/`Min-SE` on carrier-bound INVITEs and normalises carrier replies (§4.9, §8.6).
- **HEP capture.** All SIP goes to Homer (HEP3, capture ID `HEP_CAPTURE_ID`). Each message is traced exactly once:
  - `sip_trace()` in `request_route` traces the received request.
  - Flag 22 makes the tm callbacks trace forwarded branches and replies.
  - `reply_route` traces only transaction-less replies. An unconditional `sip_trace()` there duplicates every reply.
- **Carrier failover.** FreeSWITCH owns it for table-driven legs (`X-Carrier-IP`); Kamailio flips PoPs itself only for legacy `X-Carrier` legs (§4.8).
- **STIR/SHAKEN.** Owns the Identity header at every egress and signs carrier-bound legs (§8.13).

Kamailio does **not** handle media. RTP flows directly between the carrier and FreeSWITCH. There is no RTPEngine or RTPProxy.

## 2. Docker Image Build

File: `docker/kamailio/Dockerfile`. Base `debian:bookworm-slim`, Kamailio 5.8.x from `deb.kamailio.org/kamailio58`.

| Package | Used for |
|---|---|
| `kamailio` | Core |
| `kamailio-tls-modules` | TLS. Loaded only under `#!ifdef WITH_TLS`, which nothing defines: TLS is off. |
| `kamailio-redis-modules` | Installed, not used |
| `kamailio-json-modules` | JSON |
| `kamailio-secsipid-modules` | STIR/SHAKEN signing and verification (`secsipid.so`) |
| `kamailio-utils-modules` | Utility modules |
| `kamailio-extra-modules` | Extra modules (uac and others) |
| `kamailio-presence-modules`, `kamailio-xml-modules`, `kamailio-outbound-modules`, `kamailio-websocket-modules` | Installed, not used by the current config |
| `kamailio-postgres-modules` | `db_postgres` + `sqlops` for trunk auth and `carrier_trunks` |

Build facts:

1. `kamailio.cfg` and `dispatcher.list` are copied (and, in compose, bind-mounted read-only) as `.tmpl` files. `entrypoint.sh` is copied into the image and is **not** mounted.
2. A self-signed TLS certificate is generated at build time (dev only, unused while TLS is off).
3. The image runs the entrypoint as `root` (it needs `ip addr`). Kamailio then drops to the `kamailio` user through `-u kamailio -g kamailio`.
4. Healthcheck: `kamcmd -s unix:/var/run/kamailio/kamailio_ctl core.uptime` every 30 s.
5. CMD: `-DD -E -f /etc/kamailio/kamailio.cfg -M 512 -m 16 -u kamailio -g kamailio` (no daemonise, log to stderr, 512 MB shared memory, 16 MB private memory per process).
6. `/var/lib/kamailio/secsipid_cache` is created for the secsipid certificate cache.

What needs what after `git pull`:

| Changed file | Needed |
|---|---|
| `kamailio.cfg`, `dispatcher.list` | Recreate or restart the `kamailio` container (the entrypoint re-renders). No image build. |
| `entrypoint.sh`, `Dockerfile` | `up -d --build kamailio`. |
| `.env` value | Recreate the container (`up -d`); a plain `restart` keeps the old environment. |

## 3. Entrypoint Templating System

File: `docker/kamailio/entrypoint.sh`.

Kamailio's `#!substdef` and `modparam` cannot read environment variables. The entrypoint fills them in before Kamailio starts.

### 3.1 Flow

1. Check the two required variables (`EXTERNAL_SIP_IP`, `FREESWITCH_IP`); the container exits if either is missing.
2. Apply defaults and validate the optional ones (§6). Invalid values log a `WARNING` and fall back; inert settings log a `NOTE`.
3. Copy `kamailio.cfg.tmpl` → `kamailio.cfg` and `dispatcher.list.tmpl` → `dispatcher.list`.
4. Replace every `__PLACEHOLDER__` with `sed -i`, one pass per token.
5. Remove the Verizon blocks when Verizon mode is off (awk pass `vz_strip_blocks`, §8.15).
6. Print the summary lines (`Kamailio config templated: …`, peer hand-off, Verizon mode, VIP egress).
7. Add the VIPs to loopback (§3.3).
8. `exec /usr/sbin/kamailio "$@"`.

A variable reaches the entrypoint only if it is listed under `environment:` of the `kamailio` service in `docker-compose.sbc.yml`. A value that is only in `.env` is invisible to the container.

### 3.2 Compile-time switches

Each switch is one placeholder line that renders as `#!define NAME` (on) or as a comment (off). The blocks are `#!ifdef NAME … #!endif` in `kamailio.cfg`.

| Env variable | Define | On when | Off state |
|---|---|---|---|
| `SBC_SIGNALING_VIP` | `SBC_SIGVIP_DEDICATED` | set and different from `SBC_INTERNAL_IP` | `SIGNALING_VIP` renders as `SBC_INTERNAL_IP`; no extra listen or alias |
| `SBC_PEER_INTERNAL_IP` | `SBC_PEER_HANDOFF` | a dotted-quad IPv4 different from `SBC_INTERNAL_IP` | no hand-off blocks, no `peerhealth` table, group 10 line is a comment |
| `FREESWITCH_IP_2` | `FS_HA_PAIR` | set and different from `FREESWITCH_IP` | single-FS render, FS-1 priority 0, alg 4 |
| `FS_AWARE_OPTIONS` | `FS_AWARE_OPTIONS` | anything except exactly `0` (default on) | OPTIONS always answers 200 |
| `TF_INGRESS_ENFORCE` | `TF_INGRESS_ENFORCE` | anything except exactly `off` (default on) | no toll-free ingress class check |
| `TF_TEST_TNS` | `TF_TEST_TNS_RE` (a regex) | at least one valid 10-digit entry | no test-number exemption |
| `E164_EGRESS` | `E164_EGRESS` | `on`, `true` or `1` (default off) | egress numbers relayed as FreeSWITCH sent them |
| `VIP_EGRESS` | `VIP_EGRESS` | `on`, `true` or `1`, and dedicated signaling-VIP mode | carrier INVITEs leave from the NIC socket (own public IP) |
| `UDP_MTU` | `UDP_MTU_FALLBACK` | a number above 0 (default 0) | no `udp_mtu`; oversized UDP fragments as before |
| `STIR_SHAKEN_SIGN` | `STIR_SHAKEN_SIGN` | exactly `on` (default off) | no signing; Identity ownership still runs |
| `STIR_SHAKEN_VERIFY` | `STIR_SHAKEN_VERIFY` | exactly `on` (default off) | no own-crypto inbound verify |
| `STIR_MASKED_REORIG` | `STIR_MASKED_REORIG` | anything except `off`, `false`, `0` (default on) | masked forwards keep chain + div |
| `VERIZON_VIP` + `VERIZON_SIP_IP` + `VERIZON_SIP_NETS` | `VERIZON_MODE` | all three valid, dedicated signaling-VIP mode, peer hand-off on | every Verizon block removed from the render |
| `VERIZON_TF_IPS` | `VERIZON_TF_SPLIT` | Verizon mode on and the list is not empty | Verizon sources are a mixed class |
| `VERIZON_TRANSPORT` | `VERIZON_TCP` | `tcp` and Verizon mode on | UDP |
| `VERIZON_REFRESHER` | `VERIZON_REFRESHER_UAS` | `uas` and Verizon mode on | `refresher=uac` |
| `VERIZON_NUMBER_FORMAT` | `VERIZON_NUMFMT` + `VERIZON_NUMFMT_E164` / `_11` / `_10` | `e164`, `11` or `10` and Verizon mode on | numbers as is |

**The rule for a new switch: the off render must be byte-identical to the config before the feature.**

- Why: zones are rolled one SBC at a time, and both SBCs of a pair must behave the same until both are switched.
- How: put every new line, comments included, inside the `#!ifdef`. A site that changes an existing line keeps the old line in `#!else`.
- Add the variable in four places: `entrypoint.sh` (default, validation, `sed`), `kamailio.cfg` (placeholder line and blocks), `docker-compose.sbc.yml` (`environment:`), and §6 of this guide.
- Check: render with the variable unset and `diff` against the previous render; run `kamailio -c` on both renders.

### 3.3 Listen sockets and loopback addresses

| Socket | Advertises | Purpose |
|---|---|---|
| `udp`/`tcp:ADVERTISE_IP:5060` | `ADVERTISE_IP` | Carrier-facing: the external NLB VIP. |
| `udp`/`tcp:SBC_INTERNAL_IP:5060` | `ADVERTISE_IP` | This SBC's VPC address: FreeSWITCH direct-IP attempts, and the socket outbound packets leave from (`mhomed=1`). |
| `udp`/`tcp:SIGNALING_VIP:5060` (dedicated mode) | `ADVERTISE_IP` | The zone's internal signaling ILB VIP: what FreeSWITCH targets. |
| `udp`/`tcp:VERIZON_VIP:5060` (Verizon mode) | `VERIZON_SIP_IP` | Verizon signaling through the IPsec gateways (§8.15). |
| `udp:127.0.0.1:5060` | — | Local tools. |
| `tcp:8080` on `SBC_INTERNAL_IP`, `127.0.0.1`, `ADVERTISE_IP`, and `SIGNALING_VIP` / `VERIZON_VIP` when present | — | HTTP only: `/healthz` and `/metrics` (§3.4). |

- `alias=` lines make `SBC_INTERNAL_IP:5060`, `SIGNALING_VIP:5060` and the Verizon addresses count as "myself".
- The signaling-VIP socket advertises the **external** VIP on purpose. Reason: plain `record_route()` on the `X-PBX-Dest` leg renders socket advertise addresses, and a customer PBX must never see the private ILB address. Full reasoning is in the comment above that `listen=` line in `kamailio.cfg`.

**VIPs on loopback.** GCP passthrough load balancers deliver packets with the destination still set to the VIP. The kernel accepts them, and Kamailio can bind the VIP, only if the VIP is a local address.

- The entrypoint runs `ip addr add <VIP>/32 dev lo` for `EXTERNAL_SIP_IP`, for `SBC_SIGNALING_VIP` (dedicated mode) and for `VERIZON_VIP` (Verizon mode).
- It is idempotent: it skips an address that is already present. With host networking the address survives a container restart.
- It needs the `NET_ADMIN` capability (set in `docker-compose.sbc.yml`) and a root entrypoint.
- It also solves GCE hairpin NAT: traffic to the SBC's own advertised address is delivered locally.
- Verify: `sudo docker logs voip-kamailio` shows `Adding <VIP>/32 to loopback` or `NLB VIP <VIP> already on interface`; `ip -br addr show lo` lists it.

### 3.4 Health and metrics endpoint (`event_route[xhttp:request]`)

| Request | Answer |
|---|---|
| `GET /healthz`, `maint=>drain` present | `503 DRAINING maint=1` |
| `GET /healthz`, `fshealth=>fs_up` is 1 | `200 OK fs_up=1` |
| `GET /healthz`, no FreeSWITCH up | `503 UNAVAILABLE fs_up=0` |
| `GET /metrics` | Prometheus text: core stats, `trunk_cps`, `trunk_active_calls`, `stir_attest_signed`, `stir_inbound_verstat`, `maint_drain` |
| anything else | `404` |

- Load-balancer health probes are addressed to the forwarding-rule IP (the VIP), from `209.85.152.0/22`, `209.85.204.0/22` and `35.191.0.0/16`. That is why `:8080` is bound on the VIPs. Proven with tcpdump in West on 2026-08-26 (comment in `kamailio.cfg`).
- The drain flag is written by the `carrier-monitor` sidecar (`sbc.drain` / `sbc.restore` verbs) or by hand with `kamcmd`. It expires by itself after 1 hour and is cleared by a Kamailio restart.

## 4. Routing Logic Walkthrough

### 4.1 request_route (Main Entry Point)

Every SIP request enters here. Order of processing:

| # | Step | Detail |
|---|---|---|
| 1 | Trace | `setflag(22)`, `sip_trace()`. |
| 2 | Max-Forwards | `483 Too Many Hops` when exhausted. |
| 3 | Trust classification | Sets flag 5 for the static trust list (table below). |
| 4 | Blocklist | Untrusted source in `blocked` → dropped, no reply. |
| 5 | Sanity | `sanity_check` failure → processing stops. Untrusted: `ipreputation` +1, more than 10 → blocked. |
| 6 | Rate limit (untrusted) | pike, 50 requests/s per IP. Over → blocked + `503`. |
| 7 | Scanner detection (untrusted) | `route[SCANNER_DETECT]`: more than 30 INVITEs in 60 s → blocked + `503`. |
| 8 | CANCEL | `t_check_trans()` true → `route[RELAY]`. False → `481` to flag-5 sources, silent drop for others. |
| 9 | Retransmissions | `t_precheck_trans()` + `t_check_trans()` absorb them (not for ACK). |
| 10 | In-dialog | `has_totag()` → `route[WITHINDIALOG]`. |
| 11 | Record-Route | INVITE/SUBSCRIBE not from FreeSWITCH: the A-leg `record_route_preset()` (§8.7). FreeSWITCH-originated INVITEs skip it; `route[TO_CARRIER]` adds its own after `msg_apply_changes()`. `SIPP_TESTING_IP` gets a single plain entry. |
| 12 | REGISTER | `403 Forbidden - Registration Not Accepted` (carriers and trunks are IP-authenticated). |
| 13 | OPTIONS | Untrusted: counted in `ipcalls`; more than 20 in 60 s → blocked. With `FS_AWARE_OPTIONS`: `503` + `Retry-After: 30` when no FreeSWITCH is up and the source is external. Otherwise `200 OK`. |
| 14 | Method filter | Anything outside INVITE, ACK, BYE, CANCEL, PRACK, NOTIFY, REFER, MESSAGE, SUBSCRIBE, UPDATE, INFO → `405`. |
| 15 | INVITE routing | By source (table below). |
| 16 | Other initial requests | Untrusted → `403`. Trusted → `route[DISPATCH]`. |

**Step 3: who gets flag 5**

| Source | Match | Notes |
|---|---|---|
| Bandwidth | `BANDWIDTH_IP_1`, `BANDWIDTH_IP_2`, `67.231.0.0/16`, `216.82.224.0/19` | |
| Sinch origination | `SINCH_DENVER_IP`, `SINCH_CHICAGO_IP` | Origination only. |
| Sinch toll-free origination | `SINCH_TF_ATL_IP`, `SINCH_TF_DEN_IP` | 8XX-T trunks. Static on purpose: as DB-only rows they would run pike and scanner detection and be blocked within minutes, after which even BYE and ACK are dropped. |
| Verizon | `VERIZON_SIP_NETS` | Verizon mode only (§8.15). |
| Internal | `route[IS_INTERNAL_SOURCE]`: Docker `172.28.0.0/16`, loopback, `GCE_INTERNAL_NETWORK` (`INTERNAL_SUBNET`), `VOIP_SUBNET` (`MEDIA_SUBNET`) | FreeSWITCH, the peer SBC, the services VM. Each SBC trusts only its own zone's subnets. |
| SIPp test source | `SIPP_TESTING_IP` (`TESTING_IP`) | Unset in production; the default `255.255.255.255` can never match. |
| Everything else | — | Untrusted. Runtime-added carriers are authenticated per INVITE in `route[CARRIER_TRUST]` (§4.6.1). |

The Sinch `.25` addresses are shared. `SINCH_TF_ATL_IP` / `SINCH_TF_DEN_IP` (inbound 8XX-T origination) are the same IPs as the redundant termination trunks (dispatcher groups 11/12, §5).

- Sinch picks the trunk group from **our** source IP: the 8XX-T origination groups know our zone VIPs, the termination groups know the 6 SBC public IPs.
- Nothing is handled twice on our side. The static trust admits probe replies, in-dialog requests and 8XX-T INVITEs. Ingress attribution stays `atlanta-tf-orig` / `denver-tf-orig`. Egress validation filters `direction IN ('outbound','both')` (§4.3).
- Do not confuse them with `SINCH_TF_IP` (206.146.100.26, the 8YY termination trunk).

**Step 8: why CANCEL without a transaction gets 481.** After an SBC flip the INVITE transaction lived on the SBC that died. `481` (RFC 3261 §9.2) stops the carrier's CANCEL retransmissions (about 32 s) and the phantom ring on the forwarded leg. Untrusted sources get no reply, so the SBC never reflects traffic to an unauthenticated address. See §8.11.

**Step 15: INVITE routing by source**

| Source | Path |
|---|---|
| Static carrier (the flag-5 carrier list above) | Carrier-ingress branch (below) → `route[DISPATCH]` → FreeSWITCH `:5080`. |
| Internal, User-Agent matches `VoicePlatform` or `FreeSWITCH`, with `X-PBX-Dest` | Trunk inbound delivery to the customer PBX (§7.4). |
| Internal, FreeSWITCH User-Agent, no `X-PBX-Dest` | `route[TO_CARRIER]` (§4.3). |
| Internal, other User-Agent | Test inbound: strip trunk headers, `route[NAT_DETECT]`, `route[DISPATCH]`. |
| `SIPP_TESTING_IP` | Test inbound, `$dlg_var(test_path) = "1"`. |
| Unknown | `route[TRUNK_AUTH]`, then `route[CARRIER_TRUST]`, then `403`. |

**The carrier-ingress branch, in order**

1. Toll-free ingress class check (`route[TF_INGRESS_CHECK]`, §4.6.2). A mismatch is `404`, before dedup, so a reject never sets a `bw_dedup` key.
2. Dedup: `bw_dedup` key `$fU::$tU`, 3 s. A duplicate gets `482 Loop Detected - Merged` (§8.5).
3. CPS backstop: `bw_cps` per source IP against `BW_CPS_LIMIT`. Over → the dedup key is removed and the reply is `503` + `Retry-After: 5`.
4. `dlg_manage()`, `$dlg_var(fs_port) = "5080"`.
5. Strip `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels`, `X-SBC-ID`; stamp `X-SBC-ID`.
6. Strip the internal STIR and caller-ID headers a sender could forge (`X-In-Identity`, `X-Attestation`, `X-Verstat`, `X-Verstat-Source`, `X-Inbound-Attest`, `X-Stir-Outcome`, `X-From-Name`, `X-Original-CID`, `X-Original-CID-Name`).
7. Capture up to 4 `Identity` headers into `X-In-Identity` (joined with `|`) and `$dlg_var(inbound_identity)`.
8. `STIR_SHAKEN_VERIFY` only: `secsipid_check_identity()` → `X-Verstat` / `X-Verstat-Source: self`.
9. Otherwise read the carrier's `verstat` from P-Asserted-Identity and the attestation from `P-Attestation-Indicator` → `X-Verstat`, `X-Inbound-Attest`. Count in `stir_inbound_verstat`.
10. `X-Inbound-TC` (`tc1`, `tc2`, `tc4`; Sinch and Verizon get `tc4`), `trunk_cps` counter, `carrier_trunk` dialog profile.
11. Strip then stamp `X-Inbound-Carrier` / `X-Inbound-PoP` from the matched IP. Strip `X-Carrier-IP` / `X-Carrier-Label`.
12. `route[NAT_DETECT]`, `route[DISPATCH]`.

### 4.2 route[WITHINDIALOG]

Handles BYE, ACK, re-INVITE, UPDATE and the rest for established calls. CANCEL never gets here (§4.1 step 8).

**First: the network-side head arm, before `loose_route()`** (§8.10)

- Condition: external source (`!IS_INTERNAL_SOURCE`, not `SIPP_TESTING_IP`) and the R-URI is one of our own addresses (`is_myself("$rd")`).
- That is every carrier or PBX in-dialog request, because topology hiding rewrote FreeSWITCH's Contact to the VIP.
- Path: `route[FROM_NET_INDIALOG]` (`dlg_manage()`; for a re-INVITE also `route[NAT_DETECT]` + `record_route()`) → `route[TO_FS_INDIALOG]`.
- `loose_route()` never runs for these requests.

**`route[TO_FS_INDIALOG]`: the one delivery path to FreeSWITCH**

| What | Resolved from, in order |
|---|---|
| Profile port | `;fs=` in a Route header → `;fs=` in the R-URI → `$dlg_var(fs_port)` → guess `5090` and arm `failure_route[FS_PORT_FAILOVER]` (not for ACK). |
| FreeSWITCH node (`FS_HA_PAIR`) | `$dlg_var(fs_node)` → `;fsn=` in a Route header or the R-URI → FS-1 and arm the same failure route. |
| R-URI user | `$rU` (it is FreeSWITCH's own Contact user echoed back), else `$tU`. |

Then: `remove_hf("Route")`, R-URI = `sip:<user>@<FS>:<port>`, `$du` the same host and port, `route[RELAY]`. The request reaches FreeSWITCH from the internal socket with one SBC Via. It works the same on both SBCs with no dialog state.

**When `loose_route()` fails (no Route header)**: internal-plane and degenerate shapes only

| Method | Case | Action |
|---|---|---|
| ACK | matches a transaction | `route[RELAY]`. |
| ACK, BYE, UPDATE, … | test dialog (`$dlg_var(test_path)`) | To FreeSWITCH on `$dlg_var(fs_port)`. |
| ACK, BYE, UPDATE, … | R-URI is ours (a relay from a stale peer, §8.10) | `route[TO_FS_INDIALOG]`. |
| ACK, BYE, UPDATE, … | from an internal source | Hide Contact, forward to the carrier. If the R-URI still points at us: `$du` = `BANDWIDTH_IP_1` (Verizon dialogs: `481`, or drop for ACK). |
| ACK | from an external source | `route[TO_FS_INDIALOG]`. |
| BYE, UPDATE, … | from a flag-5 external source | `route[TO_FS_INDIALOG]`. |
| anything else | | `404 Not Found`. |

**When `loose_route()` succeeds**: FreeSWITCH-originated requests, the SIPp test path and trunk-delivery legs only

1. FreeSWITCH-originated: `after_loose()` pops the inner Route, sees `;r2=on`, consumes the VIP Route too and forces the VIP send socket. One traversal to the carrier (§8.7).
2. Test dialogs go to FreeSWITCH on `$dlg_var(fs_port)`.
3. Re-INVITE: `route[NAT_DETECT]` only for external sources, then `record_route()`.
4. Requests from an internal source get topology hiding: Contact replaced with our address, SDP scrubbed, and for an INVITE the `Identity` header removed (§8.13).
5. Self-loop guard: if the R-URI still points at us after `loose_route()`:
   - from FreeSWITCH (media, Docker or loopback subnet) → carrier (`$du` = `BANDWIDTH_IP_1`; Verizon dialogs get `481`);
   - from anything else (for example a stale peer SBC relay) → `route[TO_FS_INDIALOG]`.
   - Never key this on `IS_INTERNAL_SOURCE` alone: a peer SBC is internal too, and bouncing its relayed carrier BYE to Bandwidth was one of the §8.10 failures.
6. A BYE from an internal source with a foreign R-URI is `forward()`ed statelessly. This is what lets either SBC tear down a call after a flip (§8.11).
7. Everything else: `route[RELAY]`.

### 4.3 route[TO_CARRIER] (Outbound: FS -> carrier)

The step names below are the labels in `kamailio.cfg`.

| Step | What it does |
|---|---|
| (entry) | `dlg_manage()`, `$dlg_var(fs_port) = "5090"`, `$dlg_var(fs_node)` from the source IP (`FS_HA_PAIR`). |
| 1a | Table-driven carrier selection from `X-Carrier-IP` (below). Takes precedence. |
| 1 | Legacy selection from the `X-Carrier` enum (below). |
| 1b | Verizon destination checks (Verizon mode only, §8.15). |
| (metrics) | `trunk_cps` counter and `carrier_trunk` dialog profile with the carrier label. Strip `X-Inbound-TC`, `X-Inbound-Carrier`, `X-Inbound-PoP`. `$rd`/`$du` = the carrier IP, port 5060. |
| 2 | From host = our advertised address, To host = the carrier IP. `E164_EGRESS`: normalise the numbers through `route[TN_E164]`. |
| 3 | Remove FreeSWITCH's headers: P-Asserted-Identity, User-Agent, `X-FS-Support`, `X-SBC-ID`, Content-Disposition, Privacy, Supported, Allow-Events, Allow, Contact, Remote-Party-ID, Session-Expires, Min-SE. Rebuild Diversion with our address. Add `Session-Expires: 1800;refresher=uac` + `Min-SE: 90`. Add the clean Contact. Then **`msg_apply_changes()`**, then the B-leg **`record_route_preset()`** (§8.7). |
| 4 | Via: nothing. FreeSWITCH's Via stays (§8.1). |
| 5 | P-Asserted-Identity built from `X-Original-CID` (RCF caller-ID pass-through), else the From user. `X-Original-CID` and `X-Original-CID-Name` are removed. |
| 5b | `VERIZON_NUMBER_FORMAT` rewrite of the PAI/From/To users (Verizon destination only). |
| 6 | Add `User-Agent: VoicePlatform-SBC/1.0`, `Allow`, `Supported: timer,replaces`. |
| 7 | SDP: `172.28.x`, `10.x` and `127.x` addresses become `FS_PUBLIC_IP`. Not `ADVERTISE_IP`: RTP goes to FreeSWITCH directly, not through the load balancer. |
| 8 | `X-CID`: the A-leg Call-ID, for Homer A/B correlation. |
| 8.5 | STIR/SHAKEN: remove every FreeSWITCH `Identity`, strip the internal STIR headers, compose the wire Identity set, sign (§8.13). Compose `$avp(stir_outcome)` (§8.14). |
| 9 | Optional forced send socket (`VIP_EGRESS` §5, Verizon §8.15). `t_on_branch("TO_CARRIER_BRANCH")`, `t_on_failure("CARRIER_FAILURE")`, `t_on_reply("REPLY_HANDLER")`, `t_relay()`. |

**Order rules inside Step 3** (each has caused a production bug)

| Rule | What breaks otherwise |
|---|---|
| Session-Expires / Min-SE are appended **before** `msg_apply_changes()`. | After it they are lumps that tm re-applies to every branch; the 422 retry would carry two pairs (§4.8). |
| Contact is re-added **before** `msg_apply_changes()`. | The dialog module finds no Contact: no dialog, ACK routing breaks, BYE returns 404 (§8.4). |
| `record_route_preset()` comes **after** `msg_apply_changes()`. | `msg_apply_changes()` fails silently and all header cleanup is ignored (§8.2). |

**Step 1a: table-driven egress (`X-Carrier-IP`)**

- Who sends it: `inbound_router.lua` on every table-driven RCF attempt; `trunk_outbound.lua` and `api_outbound.lua` for NANP 8YY destinations only.
- Validation:
  1. `X-Carrier-IP` equals `BANDWIDTH_IP_1` or `BANDWIDTH_IP_2` → valid, no SQL.
  2. Otherwise, if it is a dotted quad: `SELECT 1 FROM carrier_trunks WHERE host(source_ip) = X AND direction IN ('outbound','both') AND enabled = true LIMIT 1` on the zone's database.
- Valid ⇒ that IP is the carrier, **flags 8 and 9 are set** (FreeSWITCH owns failover), label `db`.
- Not valid (unknown, disabled, malformed, DB error):
  - non-8YY R-URI → falls back to the legacy Step 1 mapping;
  - 8YY R-URI (`route[TF_CLASSIFY]`) → **fail closed**: stateful `503 Toll-Free Trunk Unavailable` (`t_newtran()` + `t_reply()`, so the dialog closes like any failed B-leg). Toll-free never reaches Bandwidth, even when a trunk is disabled inside FreeSWITCH's 60 s cache window.
- The `direction` filter is load-bearing since migration 53: `source_ip` is unique per direction, and the Sinch `.25` IPs hold an enabled inbound row next to an outbound row. The inbound row must never validate egress.
- `X-Carrier-IP`, `X-Carrier-Label` and `X-Carrier` are removed before the INVITE leaves.

**Step 1: legacy `X-Carrier` mapping**

| `X-Carrier` | Carrier IP |
|---|---|
| `primary`, `tc4`, absent or unknown | `BANDWIDTH_IP_1` (this zone's nearest TC4 PoP: East/Central Dallas, West LA) |
| `secondary` | `BANDWIDTH_IP_2` |
| `tc1` | `BANDWIDTH_TC1_NY` |
| `tc2` | `BANDWIDTH_TC2_DAL` |

- Used today by non-8YY trunk and API legs and by the RCF fallback loop (`docs/agents/TELEPHONY.md`).
- The second IPs of TC1 and TC2 (Atlanta, LA) are failover targets only (§4.8).

### 4.4 route[RELAY]

Generic stateful relay for everything that is not a carrier-bound INVITE.

- INVITE: `t_on_branch("BRANCH_FAILURE")`.
- INVITE and UPDATE: `t_on_reply("REPLY_HANDLER")`. UPDATE is a target refresh, so FreeSWITCH's 200 needs the same Contact rewrite.
- `t_relay()`; on failure `sl_reply_error()`.

### 4.5 route[DISPATCH]

Selects the FreeSWITCH for a new call from dispatcher group 1.

| Render | Selection | Behaviour |
|---|---|---|
| `FS_HA_PAIR` (FS-2 set) | `ds_select_dst("1", "8")` | Alg 8 always starts at the highest priority (FS-1, 10) and skips only INACTIVE or DISABLED destinations. FS-2 (5) gets new calls only while FS-1 is marked down. Failback is automatic. `$dlg_var(fs_node)` records the choice. |
| single FS | `ds_select_dst("1", "4")` | One destination. |

- No destination → `503 Service Unavailable - No Media Servers`.
- `t_on_failure("DISPATCH_FAILURE")`: a 500/503/408 from the chosen FreeSWITCH retries the next destination (§4.8).
- A destination in TRYING state (fewer failed probes than `ds_probing_threshold`) is still selected: no traffic moves early.

### 4.6 route[TRUNK_AUTH]

IP authentication for customer PBXs.

1. `SELECT t.id, t.customer_id, t.enabled, t.cps_limit, t.max_channels FROM trunk_auth_ips i JOIN sip_trunks t … WHERE i.ip_address = '$si' AND t.enabled = true LIMIT 1`.
2. No row → `return` (the caller goes on to `route[CARRIER_TRUST]`, then `403`).
3. CPS: `trunk_cps` per trunk against `cps_limit`. Over → `503 Service Unavailable - CPS Limit Exceeded`.
4. Capture a PBX-supplied `Identity` into `X-In-Identity` (§8.13).
5. `remove_hf()` then append `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels`, `X-SBC-ID`.
6. `dlg_manage()`, `$dlg_var(fs_port) = "5080"`, `route[DISPATCH]`.

**Why step 5 strips first (2026-11).**

- What breaks: mod_sofia keeps the **first** copy of a repeated `X-` header as `sip_h_<name>`. Our appended copy lands after the PBX's, so a PBX-sent copy would set FreeSWITCH's trunk id, customer id and channel limit.
- The rule: every FreeSWITCH-bound INVITE ingress (static carriers, `route[CARRIER_TRUST]`, both test branches) strips the same four headers before stamping `X-SBC-ID`. Only `route[TRUNK_AUTH]` can produce `X-Trunk-ID`.
- Why it matters: `docker/freeswitch/conf/dialplan/public.xml` sends any INVITE with a numeric `X-Trunk-ID` to `trunk_outbound.lua`.
- Check: `tests/test_kamailio_trunk_auth_strip.py`.

### 4.6.1 route[CARRIER_TRUST] (DB-backed carrier trust)

Runtime carrier admission. A new origination carrier or PoP is one `carrier_trunks` row (managed in TED): no config change, no redeploy, no restart.

- Table: migration 40 (`carrier, pop, trunk_group, source_ip inet, test_tn, direction, cps_limit, enabled`); later migrations add `priority*` (42), `traffic_class` (44), `tier1` (64).
- Lookup: `WHERE source_ip = '$si'::inet AND direction IN ('inbound','both') AND enabled = true LIMIT 1`, on the zone's local replica.

**Static vs DB trust model:**

| | Static (Bandwidth, Sinch) | DB (`carrier_trunks`) |
|---|---|---|
| Trust point | Top of request_route (flag 5), compile-time defines | Per initial INVITE, SQL point lookup on the zone's local replica |
| Protection cost | Skips pike/scanner (carrier-grade volume) | Runs AFTER the full untrusted gauntlet: blocked htable, sanity, pike (50 req/s/IP), SCANNER_DETECT (30 INVITE/min) — same profile as TRUNK_AUTH, so scanners cannot cheaply farm SQL |
| CPS limit | `bw_cps` htable, global `BW_CPS_LIMIT` per source IP | `carrier_cps` htable (key `carrier::pop`, fixed 1s window, autoexpire=1 + updateexpire=0), limit = the row's `cps_limit` (NULL/0 = no per-row limit) |
| OPTIONS / non-INVITE | Trusted (no flood tracking) | Untrusted handling — keep DB-carrier OPTIONS probes >= 5s apart (OPTIONS_FLOOD_THRESHOLD is 20/60s) |
| Ceiling | None (static IPs bypass pike) | pike bounds EVERY request at 50/s/IP — promote a permanent/high-CPS carrier to a static define |
| DB down | Unaffected (no DB on path) | **Fail-closed**: query error/no row -> return -> 403. A DB outage can never admit an unknown source |

**On a hit** (enabled row, `direction IN ('inbound','both')`), in order:

1. Toll-free class check when `TF_INGRESS_ENFORCE` is on (§4.6.2). The SELECT then also returns `COALESCE(traffic_class, 'any')` (migration 44).
2. `setflag(5)`.
3. Dedup in the shared `bw_dedup` table (`482`), with the same rollback of the key on a CPS reject as the static branch.
4. CPS: `carrier_cps` against the row's `cps_limit` (`503` + `Retry-After: 5`).
5. `dlg_manage()`, `$dlg_var(fs_port) = "5080"`.
6. Strip the trunk identity headers; stamp `X-SBC-ID`.
7. Strip then stamp `X-Inbound-Carrier` / `X-Inbound-PoP` from the row.
8. Capture `Identity` into `X-In-Identity` (§8.13).
9. `route[NAT_DETECT]`, `route[DISPATCH]`, exit.

- Record-Route: the A-leg preset was already applied in `request_route` (unknown sources take the non-FreeSWITCH branch). In-dialog routing is therefore the same as for static carriers.
- Not done on this path, on purpose: reading the carrier's `verstat`/attestation headers (Bandwidth-format), and the closed-enum Prometheus trunk metrics (a DB-sourced name is not a bounded label).
- Fail closed: a query error or no row returns before any of the above, and the caller answers `403`.

### 4.6.2 Toll-free ingress enforcement (`TF_INGRESS_ENFORCE`, default on)

Applies to carrier ingress only: the static carrier branch and `route[CARRIER_TRUST]`. Customer trunks and FreeSWITCH-originated traffic are never checked.

**What counts as toll-free.** `route[TF_CLASSIFY]` matches `$rU` against `^[+]?1?8(00|33|44|55|66|77|88)[0-9]{7}(;.*)?$` (trailing user parameters tolerated).

- The same NPA set is in `docker/freeswitch/scripts/lib/number_utils.lua` (`TOLLFREE_NPAS`) and `lib/term_trunks.lua` (`TOLLFREE_NPAS_FALLBACK`). Change all three together; `tests/test_classify_destination.py` pins them.
- Toll-free RCF DIDs are identified by NPA only. There is no column.
- `route[TF_CLASSIFY]` is always compiled in (it also backs the §4.3 Step 1a fail-closed guard). Only `route[TF_INGRESS_CHECK]` and its call sites are gated by the switch.

| Source | R-URI user | Result |
|---|---|---|
| Toll-free origination trunk (`SINCH_TF_ATL_IP` / `SINCH_TF_DEN_IP`, or a DB row with `traffic_class='tollfree'`) | 8YY | admitted |
| Toll-free origination trunk | non-8YY listed in `TF_TEST_TNS` | admitted, `L_INFO` rule=tf-test-tn-exempt |
| Toll-free origination trunk | non-8YY, not listed | `404 Not Found`, `L_WARN` rule=tf-trunk-non-8yy |
| Any other carrier (Bandwidth, Sinch Denver/Chicago, DB rows with another class) | 8YY | `404 Not Found`, `L_WARN` rule=8yy-on-non-tf-carrier |
| Any other carrier | non-8YY | admitted |

- **Why 404:** it is what the platform already answers for an unprovisioned DID. It is terminal per number and not in either carrier's reroute set (unlike 5xx/408), so there is no retry storm. It is a stateless `sl_send_reply`: no dialog, no dedup key.
- **Rollout risk:** any 8YY DID still delivered by Bandwidth is rejected once this is on. Move the 8YY RespOrg routing to the Sinch toll-free trunks first.
- `TF_INGRESS_ENFORCE=off` (exactly `off`) compiles the ingress check out. Emergency rollback only.

**Test-number allowlist `TF_TEST_TNS` (2026-10)**

- Why it exists: Sinch's 8XX-T test numbers (5595335873 Atlanta, 5595335908 Denver) are not 8YY. Before the allowlist every SBC ran `TF_INGRESS_ENFORCE=off`.
- What it does: exempts only rule tf-trunk-non-8yy, for the listed numbers. Default empty.
- Validation in `entrypoint.sh`: exactly 10 digits, NPA and NXX 2-9. `+1`, 11-digit, garbage and `*` are dropped with a WARNING; duplicates are collapsed; `set -f` prevents globbing.
- Render: `#!define TF_TEST_TNS_RE "^[+]?1?(tn1|tn2)(;.*)?$"`, the same normalisation as `route[TF_CLASSIFY]`. Empty or all-invalid ⇒ a comment, and the `#!ifdef TF_TEST_TNS_RE` arm compiles out.
- Inert (logged NOTE) with `TF_INGRESS_ENFORCE=off`.
- Verified at runtime on the 5.8 image (2026-10): from a toll-free source `5595335873`, `+15595335873`, `15595335908` and `5595335873;npdi` are admitted; `5595335874`, `55953358731`, `25595335873` get 404; 8YY from a non-toll-free carrier still gets 404; an empty list ⇒ every non-8YY gets 404.

**Deploy** (per SBC `.env`, standby first, then recreate Kamailio with the container's own compose files):

1. Replace the line `TF_INGRESS_ENFORCE=off` with `TF_TEST_TNS=5595335873,5595335908`.
2. Confirm in `docker logs voip-kamailio`: `TF_INGRESS_ENFORCE=on, TF_TEST_TNS=5595335873,5595335908`.
3. When real toll-free numbers are live: delete the `TF_TEST_TNS` line, recreate Kamailio, and disable the two test `rcf_numbers` rows.

### 4.7 route[NAT_DETECT]

Called only for inbound traffic from carriers, PBXs and test sources, and for re-INVITEs from external sources. **Never for FreeSWITCH traffic** (§8.3).

- `force_rport()`: reply to the real source port.
- `nat_uac_test("19")`: private address in Contact or Via → branch flag 6, and for INVITE/REGISTER/SUBSCRIBE `fix_nated_contact()`.
- `$avp(RECEIVED) = $su`.

### 4.8 Failure Routes

#### failure_route[CARRIER_FAILURE]

Runs when a `route[TO_CARRIER]` branch ends with a negative final reply or a timeout. A cancelled transaction exits at once.

| Reply | Condition | Action |
|---|---|---|
| 422 | always, checked first | One retry to the PoP that sent the 422, with `Session-Expires: 3600;refresher=uac` + `Min-SE: 900`. `t_on_failure` is not re-armed. |
| 500, 503, 408, 480, 404 | flag 8 not set | In-trunk flip to the other IP of the same Bandwidth trunk config; set flag 8; re-arm the failure route. |
| 500, 503, 408, 480, 404 | flag 8 set, flag 9 not set, not already on TC4 | Cross-trunk fallback to `BANDWIDTH_IP_1`; set flag 9; re-arm. |
| anything else, or both flags set | | The reply goes back to FreeSWITCH. |

In-trunk pairs: TC4 `BANDWIDTH_IP_1` ↔ `BANDWIDTH_IP_2`; TC1 New York ↔ Atlanta; TC2 Dallas ↔ LA; unknown `$rd` → `BANDWIDTH_IP_1`.

**Table-driven legs never flip here.** A validated `X-Carrier-IP` sets flags 8 and 9 in Step 1a, so the 5xx goes straight back to FreeSWITCH's attempt loop. Only the 422 retry applies to them.

A local 408 with no reply at all logs a `VIP_EGRESS tripwire` WARN (§5).

**The 422 retry in detail**

- Fixed values. The 422's own `Min-SE` is not parsed.
- Same Call-ID, From-tag and CSeq, new Via branch: it is a new branch of the same transaction.
- Whatever the retry gets (a second 422, a 5xx, a 408, a 486) is relayed to FreeSWITCH as the final reply. No loop and no flip after a 422 retry.
- Toward Verizon: `refresher=uas` under `VERIZON_REFRESHER=uas`, and the retry re-pins the `.251` socket (§8.15).
- After a flip, the retry goes to the flipped PoP: the flip arms record their target in `$avp(cf_ru)` / `$avp(cf_du)`, and the 422 arm re-targets there when they are set.

Three traps that this code avoids. Do not undo them.

| Trap | What breaks | Why | The rule |
|---|---|---|---|
| The retry never leaves | FreeSWITCH just sees the 422; tm logs `no branches for forwarding` | tm marks the R-URI consumed before every failure route (`faked_env()` → `ruri_mark_consumed()`), and `t_forward_nonack()` adds a branch only for a new R-URI. | The 422 arm assigns the R-URI (`$ru = $ru`, or the recorded flip target). Not `$du = $du` (no effect when `$du` is empty) and not `append_branch()` (snapshots `$du`; a later `$du` write would add a second stale branch). |
| The retry carries two Session-Expires pairs | 1800/90 rides next to 3600/900 | A header appended after `msg_apply_changes()` is a request-route lump. tm saves those lumps and re-applies them to every branch; the failure route's `remove_hf()` only sees parsed headers. | The 1800/90 pair is appended in Step 3, **before** `msg_apply_changes()`, so it is a real header that the retry can remove. |
| The retry goes to the PoP that just failed | A 422 from the alternate PoP is retried at the first one | `fake_req()` clones `$ru`/`$du` as `route[TO_CARRIER]` left them; a flip's writes live only in that failure route's copy. | Flip arms store `$avp(cf_ru)` / `$avp(cf_du)`; the 422 arm uses them. |

- Bounded: the original 422 branch cannot be picked again because tm's default `failure_reply_mode=3` drops earlier branches' replies once a failure route adds a branch. Do not set `failure_reply_mode` without re-checking this.
- Cosmetic: the `Carrier delivery failed … to $ru` WARN in a second failure route still prints the original R-URI.
- Rejected design: moving the pair into `branch_route[TO_CARRIER_BRANCH]` with an AVP. tm resets `t->on_branch` after the first forward, so every re-relay would need its own `t_on_branch()` or lose the pair.
- Source references for all of the above (tm `t_reply.c`, `t_fwd.c`, core `action.c`) are in the comments of `failure_route[CARRIER_FAILURE]`.
- Verified 2026-11 on a docker harness (suite `kamcheck/test_422.py`, **not in this repo**): 422 retry wire shape, double 422, 503 flip, 503 then 422 at the alternate PoP, table-driven 422, normal call.

#### failure_route[DISPATCH_FAILURE]

- 500/503/408 from FreeSWITCH: `ds_next_dst()` to the next destination, mark the failed one probing (`ds_mark_dst("p")`), update `$dlg_var(fs_node)`, re-arm, relay.
- Any 4xx: relayed as is.
- Otherwise: `503 Service Unavailable`.

#### failure_route[FS_PORT_FAILOVER]

One retry on a 481 after `route[TO_FS_INDIALOG]` had to guess the profile port or the FreeSWITCH node: the other port (5080 ↔ 5090), or the other node. See §8.9.

#### failure_route[TRUNK_DELIVERY_FAILURE]

Customer PBX delivery failed: `503 Service Unavailable - PBX Unreachable`.

### 4.9 reply_route and onreply_route[REPLY_HANDLER]

#### reply_route (every received reply, before tm)

1. Remove any `X-Stir-Outcome` header (§8.14).
2. `if (!t_check_trans()) sip_trace();`: trace only transaction-less replies. Matched replies are already traced by the tm callbacks.
3. `SBC_PEER_HANDOFF` only: hand a transaction-less carrier reply to the peer SBC (§8.12).

- 100 Trying is **not** dropped here. A `drop` of late 100s was removed on 2026-09-10: it stopped tm from ever seeing a 100, so Timer A kept retransmitting INVITEs.
- 200s to the dispatcher's own OPTIONS probes are not traced.
- No `fix_nated_contact()` on replies.

#### onreply_route[REPLY_HANDLER] (INVITE and UPDATE transactions)

It first calls `route[REPLY_SRC]`, which sets `$var(reply_src)` (the real sender) and `$var(reply_internal)` (1 = from FreeSWITCH or another internal source). Every direction test reads these, never `$si` (§8.12).

| Block | Applies to | What it does |
|---|---|---|
| 183 / 200 with SDP | carrier replies | Passed through intact. The 183 body gives PSTN early media and ringback. |
| SDP scrub | 1xx/2xx with SDP | From FreeSWITCH: private addresses → `FS_PUBLIC_IP`. From a carrier: private addresses → `ADVERTISE_IP`. From Verizon: untouched (§8.15). |
| Contact rewrite | replies from FreeSWITCH | Contact becomes `<sip:$fU@ADVERTISE_IP:5060;transport=udp>` (the Verizon address in Verizon mode). |
| Session timer normalisation | carrier replies only | Table below. |
| `X-Stir-Outcome` | carrier replies, not 100, when `$avp(stir_outcome)` exists | Appended for FreeSWITCH (§8.14). |

**Session timer normalisation**

| Carrier `Session-Expires` | Relayed to FreeSWITCH as |
|---|---|
| below 90, or not parseable | `1800;refresher=uac` |
| 90 to 1800 | the carrier's value, `refresher=uac` |
| above 1800 | `1800;refresher=uac` |

- `Min-SE: 90` is appended when absent.
- "Carrier" here means the reply's real sender is not in `VOIP_SUBNET`, the Docker network or loopback. This is narrower than `IS_INTERNAL_SOURCE` on purpose, so a carrier reply handed over by the peer SBC is still normalised.
- **FreeSWITCH's own replies are never rewritten** (§8.6).
- Verizon with `VERIZON_REFRESHER=uas`: a `refresher=uas` answer with a kept interval is relayed unchanged (§8.15).

#### onreply_route[PBX_REPLY_HANDLER]

Armed on the `X-PBX-Dest` leg. Calls `route[REPLY_SRC]` and appends `X-Stir-Outcome` on non-100 replies from the PBX.

### 4.10 route[SCANNER_DETECT]

Untrusted sources only. Counts INVITEs per source IP in `ipcalls` (60 s window). More than 30 → the IP goes into `blocked` (300 s) and gets `503`.

## 5. Dispatcher Configuration

File: `docker/kamailio/dispatcher.list` (a template; the entrypoint fills the placeholders).

**Only group 1 routes calls.** Every other group exists for keepalive and health. Carrier egress is chosen in `route[TO_CARRIER]` (§4.3).

| Group | Destination | duid | What it is |
|---|---|---|---|
| 1 | `sip:FREESWITCH_IP:5080` (priority 10, or 0 without FS-2) and `sip:FREESWITCH_IP_2:5080` (priority 5) | `fs-primary`, `fs-standby` | FreeSWITCH selection (§4.5). The FS-2 line is rendered only when `FREESWITCH_IP_2` is set. |
| 2 | `sip:67.231.2.12:5060` | `bw-dallas-primary` | Bandwidth TC4 Dallas |
| 3 | `sip:216.82.238.134:5060` | `bw-la-secondary` | Bandwidth TC4 LA |
| 4 | `BANDWIDTH_TC1_NY`, `BANDWIDTH_TC1_ATL` | `bw-tc1-ny`, `bw-tc1-atl` | Bandwidth TC1 |
| 5 | `BANDWIDTH_TC2_DAL`, `BANDWIDTH_TC2_LA` | `bw-tc2-dal`, `bw-tc2-la` | Bandwidth TC2 |
| 6 | `SINCH_DENVER_IP` (206.146.100.24) | `sinch-denver` | Sinch Denver origination. VIP-sourced probe. |
| 7 | `SINCH_CHICAGO_IP` (206.146.101.39) | `sinch-chicago` | Sinch Chicago origination. VIP-sourced probe. |
| 8 | `SINCH_LD_IP` (206.146.98.26) | `sinch-atlanta-ld` | Sinch Atlanta long-distance termination |
| 9 | `SINCH_TF_IP` (206.146.100.26) | `sinch-denver-tf` | Sinch Denver toll-free termination |
| 10 | `sip:SBC_PEER_INTERNAL_IP:5060` | `sbc-peer` | Peer SBC liveness (§8.12). Not a carrier. Rendered only with `SBC_PEER_INTERNAL_IP`. |
| 11 | `SINCH_LD2_IP` (206.146.100.25) | `sinch-denver-ld` | Sinch Denver long-distance **redundant** termination |
| 12 | `SINCH_TF2_IP` (206.146.98.25) | `sinch-atlanta-tf` | Sinch Atlanta toll-free **redundant** termination |
| 13 | one line per `VERIZON_PROBE_IPS` entry | `verizon-<zone>`, `verizon-<zone>-2`, … | Verizon SIP Gateway. Verizon mode only (§8.15). Sourced from `VERIZON_VIP`. |

Notes on the table:

- Groups 2 and 3 are fixed IPs in the template; they do not follow `BANDWIDTH_PRIMARY_IP` / `_SECONDARY_IP`.
- The next free group is 14.
- The carrier-monitor sidecar reports groups 2, 3, 6-9 and 11-13 to the East API (`CARRIER_SETIDS` in `docker/carrier-monitor/carrier_monitor.py`). The `carrier_trunk_health` view filters the same set (migration 53; 62 adds 13).
- The `weight` and `maxload` attributes on group 1 are unused (they need algorithm 9 or 10).

**Probe parameters**

| Parameter | Value | Meaning |
|---|---|---|
| `ds_ping_interval` | 5 | OPTIONS every 5 s, all groups |
| `ds_probing_mode` | 1 | Probe every destination all the time |
| `ds_probing_threshold` | 3 | 3 failures → inactive |
| `ds_inactive_threshold` | 3 | 3 successes → active |
| `ds_ping_reply_codes` | 2xx, 404, 405, 480, 500 | Replies that count as alive |
| `flags` | 2 | Failover on: `ds_next_dst()` works |

- `500` counts as alive since 2026-09-02: Sinch's origination trunk groups answer `500` to every OPTIONS. The trade-off is in the modparam comment in `kamailio.cfg`.
- No pager or alert rule keys on dispatcher state (checked in `infra/monitoring` and `docker/vmalert/rules`).

**Reloading.** `kamcmd dispatcher.reload` re-reads the rendered `/etc/kamailio/dispatcher.list` inside the container. The repo file is mounted as a template and rendered only at container start, so a `git pull` of `dispatcher.list` takes effect on the next container restart. `kamcmd dispatcher.list` shows the live state.

### Which source IP the probes and INVITEs use

This decides whether a carrier recognises us, so it is the part of this file most easily broken.

| Traffic | Send socket | Source IP on the wire |
|---|---|---|
| Probes for groups 2-5, 8, 9, 11, 12 | `udp:SBC_INTERNAL_IP:5060` (no `socket=`, `mhomed=1` picks the NIC) | This SBC's **own public IP** (GCE 1:1 NAT) |
| Probes for groups 6, 7 | `socket=udp:ADVERTISE_IP:5060`, `ping_from=sip:ping@ADVERTISE_IP` | The external **VIP** |
| Probes for group 13 | `socket=udp:VERIZON_VIP:5060` (or `tcp:`) | `VERIZON_VIP`, translated by the IPsec gateway |
| Carrier-bound INVITE, default | NIC socket | This SBC's own public IP |
| Carrier-bound INVITE with `VIP_EGRESS=on`, received on the signaling VIP, Bandwidth destination | `$fs = udp:ADVERTISE_IP:5060` | The external VIP |
| FreeSWITCH-originated ACK, BYE, re-INVITE (r2 double-pop) and every reply | VIP socket | The external VIP |

Rules and reasons:

- **Sinch termination (groups 8, 9, 11, 12) must leave from the SBC's own public IP.**
  - Why: Sinch picks the trunk group from our source IP. Its termination groups know only the 6 SBC public IPs. On the `.25` addresses the VIP is the inbound-only 8XX-T origination group.
  - So those lines carry no `socket=` and no `ping_from=`, and `VIP_EGRESS` never applies to a non-Bandwidth destination.
- **Sinch origination (groups 6, 7) probes leave from the VIP.**
  - Why: those trunk groups are registered with our VIPs, the addresses Sinch sends calls to.
  - Consequence: replies to the VIP reach the ACTIVE SBC only. The standby's groups 6/7 read Inactive unless the peer reply hand-off is on (§8.12). The zone signal stays correct because `carrier_trunk_health` is up when at least one SBC reports up.
- **A `socket=` value must match a `listen=` line exactly**, or dispatcher rejects the list at load and Kamailio does not start.
- The Via of a NIC-sourced probe shows `ADVERTISE_IP` (that socket advertises it). Peers reply to the packet source (RFC 3261 §18.2.2), so replies come straight back to this SBC.
- The receive-socket variable is `$Ri`. There is no `$Rip` in 5.8.

Redundant Sinch trunks (groups 11, 12):

- The matching `carrier_trunks` rows (`sinch/denver-ld`, `sinch/atlanta-tf`, migration 53) are **seeded `enabled=false`**. The live state is in the table, not in the migration.
- The probes run regardless, to keep the pinhole open and show health before enabling.
- Their replies, and any inbound request from these IPs, are covered by the static trust of the 8XX-T origination IPs. The replies land on the NIC socket (`$Ri` = `SBC_INTERNAL_IP`), so the peer hand-off (§8.12, keyed on the VIP bind) never touches them.
- Until Sinch builds the trunk groups the probes may read down, or up if Sinch answers 500. The NOC greys them out through `carrier_trunk_health.trunk_enabled = false`.

### `VIP_EGRESS` (default off)

| | |
|---|---|
| What it does | In `route[TO_CARRIER]` Step 9: `if ($Ri == "SIGNALING_VIP") { $fs = "udp:ADVERTISE_IP:5060"; }` for Bandwidth destinations (`BANDWIDTH_IP_1/2` or the Bandwidth nets). The whole INVITE transaction (CANCEL, ACK for errors, failure-route re-relays) then leaves from the VIP. |
| Why it is safe | An INVITE that arrived on the signaling ILB VIP is on the ILB-active SBC. That SBC shares backends, health check and failover policy with the external NLB, so the carrier's replies return to it. |
| When it applies | Only in dedicated signaling-VIP mode. The entrypoint forces it off with a WARNING when `SBC_SIGNALING_VIP` is unset. |
| What does not change | INVITEs that arrived on the SBC's direct VPC IP (`SBC_PROXY_IP_FAILOVER` attempts, direct ESL originates, ops tests) keep own-public-IP egress. Probes stay NIC-sourced. So the **6 SBC public IPs must stay whitelisted** at the carriers. |
| Non-Bandwidth destinations | Always the NIC socket, with an INFO log `VIP_EGRESS: non-Bandwidth carrier`. |
| Residual risk | A split between the ILB and the external NLB for one health-check interval during a flip. A `VIP_EGRESS tripwire` WARN in `failure_route[CARRIER_FAILURE]` (local 408, no reply at all) flags it. |
| Enable | On both SBCs of a zone. |
| Open question | FreeSWITCH-originated in-dialog requests leave from the VIP for every carrier, Sinch included. Whether Sinch matches such a request to a termination dialog on `.25` must be confirmed on the first redundant-trunk test call (Homer: 200 OK to our BYE from `206.146.x.25`). |

Source citations (core `get_send_socket2()`, tm, `fake_req()`) are in the `$fs` comment block in `kamailio.cfg`. Verified on a docker harness in 2026-10 (dedicated mode, `VIP_EGRESS=on`): signaling-VIP ingress → Bandwidth INVITE from the VIP, non-Bandwidth INVITE from the NIC; direct-IP ingress → both from the NIC.

## 6. Key Environment Variables

Set in `/opt/revup/.env` on each SBC VM and passed through `docker-compose.sbc.yml`. A variable missing from the compose `environment:` list never reaches the container. Per-zone values are in `docs/agents/ENVIRONMENT.md`.

"Entrypoint default" is what `entrypoint.sh` uses when the variable is empty. The compose file passes empty strings for unset variables, except `DB_PORT`, which it defaults to `6432`.

| Variable | Required / entrypoint default | Example | Purpose |
|---|---|---|---|
| `EXTERNAL_SIP_IP` | Yes | 34.24.133.82 | ADVERTISE_IP — the NLB VIP. Used in listen advertise, Contact, From domain, and the OUTER Record-Route. NOT used for SDP. |
| `FREESWITCH_IP` | Yes | 192.168.10.2 | The zone's FS-1 IP (GCE internal VPC/media-subnet IP, not 127.0.0.1, because FS binds to `local_ip_v4`). Dispatcher group 1 primary (priority 10 when FS-2 is set). |
| `FREESWITCH_IP_2` | No (unset = single-FS) | 192.168.10.3 | The zone's FS-2 (hot standby) IP. It is rendered as the group-1 priority-5 line, and it enables the `FS_HA_PAIR` blocks (`fshealth` fs1/fs2 flags, `;fsn=` marker). It must differ from `FREESWITCH_IP`. Set it on BOTH SBCs of the zone. |
| `SBC_INTERNAL_IP` | No (default 127.0.0.1) | 10.142.0.100 | This SBC's VPC IP. FS-facing listen socket, `alias=`, the socket outbound packets leave from, and FreeSWITCH's direct-IP fallback target. It is the INNER Record-Route address only in legacy mode (`SBC_SIGNALING_VIP` unset). |
| `SBC_SIGNALING_VIP` | No (unset = legacy per-SBC behaviour) | 10.142.0.250 | The zone's internal signaling ILB VIP. Set and different from `SBC_INTERNAL_IP` ⇒ `#!define SBC_SIGVIP_DEDICATED`: extra `listen=`/`alias=`, loopback add, `:8080` bind, and the inner Record-Route renders this address. Unset ⇒ `SIGNALING_VIP` renders as `SBC_INTERNAL_IP`, byte-identical legacy config. Prerequisite for `VIP_EGRESS` and Verizon mode. Never set it before the zone's ILB exists; set it on BOTH SBCs before repointing FreeSWITCH. |
| `SBC_PEER_INTERNAL_IP` | No (unset = compiled out) | 10.142.0.101 | The OTHER SBC's VPC IP (sbc-1 → sbc-2 and vice versa). Enables the peer reply hand-off (§8.12): `#!define SBC_PEER_HANDOFF`, `peerhealth` htable, dispatcher group 10 liveness probe. Must be a dotted-quad IPv4 and differ from `SBC_INTERNAL_IP` (else WARNING, treated as unset). Set on BOTH SBCs. |
| `FS_PUBLIC_IP` | No (default `$EXTERNAL_SIP_IP`) | 34.139.119.135 | FS VM's OWN public IP, used in SDP body rewrites (RTP target). Distinct from the NLB VIP. |
| `HEP_CAPTURE_ID` | No (default 100) | 110 | siptrace HEP capture ID (East=100, West=110, Central=120). |
| `SBC_ID` | No (default east-sbc-1) | east-sbc-2 | Per-SBC identifier appended as `X-SBC-ID` header for Homer/log correlation. |
| `DB_HOST` | No | 127.0.0.1 | PostgreSQL host for trunk auth. Default: 127.0.0.1. |
| `DB_PORT` | No | 6432 | PostgreSQL port (compose default 6432 = PgBouncer). Entrypoint default is 5432. |
| `DB_USER` | No | freeswitch | Database user. |
| `DB_PASS` | No | fs_secret | Database password. |
| `HOMER_IP` | No | 127.0.0.1 | Homer SIP capture server. |
| `BANDWIDTH_PRIMARY_IP` | No (default 67.231.2.12) | 216.82.238.134 | This zone's nearest Bandwidth PoP → `BANDWIDTH_IP_1` (`X-Carrier=primary`). East=Dallas, West=LA. |
| `BANDWIDTH_SECONDARY_IP` | No (default 216.82.238.134) | 67.231.2.12 | This zone's secondary Bandwidth PoP → `BANDWIDTH_IP_2` (`X-Carrier=secondary`). East=LA, West=Dallas. |
| `INTERNAL_SUBNET` | No (default 10.142.0.0/20) | 10.138.0.0/20 | This zone's trusted VPC subnet → `GCE_INTERNAL_NETWORK`. |
| `MEDIA_SUBNET` | No (default 192.168.10.0/24) | 192.168.20.0/24 | This zone's trusted FS media subnet → `VOIP_SUBNET`. |
| `BW_CPS_LIMIT` | No (default 100) | 100 | Per-carrier-IP inbound CPS backstop. New INVITEs from a Bandwidth IP above this rate get 503 + Retry-After: 5 (`bw_cps` htable, fixed 1s window). Flood protection, not a traffic shaper. |
| `TESTING_IP` | No (default 255.255.255.255 = disabled) | 72.74.134.146 | Trusted SIPp test source IP. Leave UNSET in production — the default can never match a real source. |
| `BANDWIDTH_TC1_NY` | No (default 67.231.9.142) | — | TC1 New York PoP (`X-Carrier=tc1`, in-trunk failover, dispatcher group 4 keepalive). |
| `BANDWIDTH_TC1_ATL` | No (default 67.231.13.185) | — | TC1 Atlanta PoP (TC1 in-trunk failover target, dispatcher group 4 keepalive). |
| `BANDWIDTH_TC2_DAL` | No (default 67.231.1.188) | — | TC2 Dallas PoP (`X-Carrier=tc2`, in-trunk failover, dispatcher group 5 keepalive). |
| `BANDWIDTH_TC2_LA` | No (default 67.231.4.138) | — | TC2 Los Angeles PoP (TC2 in-trunk failover target, dispatcher group 5 keepalive). |
| `SINCH_DENVER_IP` | No (default 206.146.100.24) | — | Sinch Denver origination PoP (Trunk Group DNVTCOZIGR2_3278, test TN 5305480845). Static inbound trust + attribution + dispatcher group 6 keepalive. Origination-only — never an egress target. |
| `SINCH_CHICAGO_IP` | No (default 206.146.101.39) | — | Sinch Chicago origination PoP (Trunk Group CHCGIL24GR4_7412, test TN 5305480846). Static inbound trust + attribution + dispatcher group 7 keepalive. Origination-only — never an egress target. |
| `SINCH_TF_ATL_IP` | No (default 206.146.98.25) | — | Sinch Atlanta TOLL-FREE origination (8XX-T, TG ATLNGAQSGR2_7284, SBX ATLSBX21, pop `atlanta-tf-orig`). Static inbound trust + attribution + TF-only ingress class. No dispatcher group. |
| `SINCH_TF_DEN_IP` | No (default 206.146.100.25) | — | Sinch Denver TOLL-FREE origination (8XX-T, TG DNVTCOZIGR2_3327, SBX DENSBX21, pop `denver-tf-orig`). Static inbound trust + attribution + TF-only ingress class. No dispatcher group. |
| `SINCH_LD_IP` / `SINCH_TF_IP` | No (defaults 206.146.98.26 / 206.146.100.26) | — | Sinch Atlanta LD / Denver TF termination — dispatcher groups 8/9 ONLY (egress is table-driven). |
| `SINCH_LD2_IP` | No (default 206.146.100.25) | — | Sinch Denver LD REDUNDANT termination (DENSBX21) — dispatcher group 11 ONLY. Validated dotted-quad; garbage ⇒ WARNING + default. Same IP as `SINCH_TF_DEN_IP`. |
| `SINCH_TF2_IP` | No (default 206.146.98.25) | — | Sinch Atlanta TF (OSAO 8YY) REDUNDANT termination (ATLSBX21) — dispatcher group 12 ONLY. Validated dotted-quad; garbage ⇒ WARNING + default. Same IP as `SINCH_TF_ATL_IP`. |
| `TF_TEST_TNS` | No (default empty) | 5595335873,5595335908 | Toll-free ingress test-TN allowlist (§4.6.2): listed non-8YY TNs are admitted from TF orig trunks (rule=tf-test-tn-exempt). Strict 10-digit NANP validation; garbage dropped with WARNING. Delete once real TFNs are live. |
| `TF_INGRESS_ENFORCE` | No (default on) | off | Toll-free ingress class split (§4.6.2): TF orig trunks accept only 8YY R-URIs, every other carrier accepts no 8YY R-URIs (404). Only exactly `off` disables (compiles out the ingress check; `route[TF_CLASSIFY]` stays for the Step 1a 8YY egress guard). Emergency rollback only — use `TF_TEST_TNS` for test TNs. |
| `FS_AWARE_OPTIONS` | No (default 1) | 0 | OPTIONS from external sources answer `503` + `Retry-After: 30` while no FreeSWITCH in the zone is up. Exactly `0` = always `200`. `/healthz` is FS-aware regardless (§3.4). |
| `E164_EGRESS` | No (default off) | on | `on`/`true`/`1` ⇒ `#!define E164_EGRESS`: carrier-bound INVITEs get NANP numbers in From, Contact, PAI, Diversion and the R-URI normalised to +E.164 by `route[TN_E164]` (anything that is not clearly NANP is left untouched). STIR claims are canonicalised separately (§8.13). |
| `UDP_MTU` | No (default 0 = off) | 1300 | A number above 0 ⇒ `#!define UDP_MTU_FALLBACK`: core `udp_mtu=<value>` + `udp_mtu_try_proto=TCP`. **Global**: it affects every UDP send (carrier, FreeSWITCH, PBX). Ships dark; the activation criteria (carrier TCP confirmed, canary on one SBC) are in the comment above `__UDP_MTU_DEFINE__` in `kamailio.cfg`. |
| `STIR_SHAKEN_SIGN` | No (default off) | on | Exactly `on` ⇒ `#!define STIR_SHAKEN_SIGN`: outbound PASSporT signing in `route[TO_CARRIER]` Step 8.5 and the `div` on the PBX leg (§8.13). Production sets `on` in each SBC `.env` (owner record; not visible in the repo). Needs the key mount from `docker-compose.stir-key.yml`; a missing key fails open (unsigned). |
| `STIR_CERT_URL` | No (default an `.invalid` placeholder URL) | https://fs-cert.granitevoip.com/stir/8052-2026.pem | The x5u URL embedded in every PASSporT we sign. Only read inside the signing blocks. |
| `STIR_KEY_PATH` | No (default a placeholder path) | /etc/kamailio/stir/… | Container path of the EC P-256 signing key. A secret: mounted at runtime, never in git. |
| `STIR_MASKED_REORIG` | No (default on) | off | `off`/`false`/`0` disables masked-forward re-origination (§8.13 invariant 4). Only matters with signing on. |
| `STIR_SHAKEN_VERIFY` | No (default off) | on | Exactly `on` ⇒ `#!define STIR_SHAKEN_VERIFY`: `secsipid_check_identity()` on static-carrier ingress, annotate-only (`X-Verstat-Source: self`), never rejects. Built, dark by default; deployed with `infra/stir/deploy-sbc-verify.sh`. |
| `STIR_VERIFY_CERT_MODE` | No (default 0) | 5 | libsecsipid `CertVerify` bitmask: 0 = signature only, no chain validation; 1 = certificate validity time; 2 = system CA pool; 4 = `CertCAFile`; 8 = `CertCAInter`; 16 = CRL (`CertCRLFile`). 5 = time + STI-PA bundle. |
| `STIR_VERIFY_CA_FILE` / `STIR_VERIFY_CA_INTER` / `STIR_VERIFY_CRL_FILE` | No (default empty) | /etc/kamailio/stir/ca/sti-pa-trust-bundle.pem | Container paths for the trust bundle, intermediates and CRL. The bundle directory is mounted by `docker-compose.stir-cafile.yml`; `STIR_VERIFY_CA_FILE` must equal the fixed container path in that file. Only the refresh tooling in `infra/stir/` may write the CRL file (a corrupt CRL would crash Kamailio, see the modparam comment). |
| `VERIZON_VIP` | No (unset = Verizon mode off, compiled out) | 10.128.0.251 | Verizon mode (§8.15): this zone's Verizon INTERNAL ILB address (third forwarding rule on the SBC active/standby backend). BOUND — loopback add + `listen=udp/tcp:VERIZON_VIP:5060 advertise VERIZON_SIP_IP:5060` + `listen=tcp:VERIZON_VIP:8080` (ILB /healthz) + `alias=`. Validated IPv4, must differ from every existing bind. |
| `VERIZON_SIP_IP` | No (required for Verizon mode) | 35.184.132.124 | This zone's inside-tunnel public SIP address — ADVERTISE-ONLY, never bound (the IPsec gateways translate it to `VERIZON_VIP`). Every Verizon-visible address (Via from the forced socket, From/PAI/Diversion/Contact hosts, outer Record-Route, the Contact rewritten into FS replies/in-dialog requests) renders it. East 34.148.100.185 / West 136.86.242.57 / Central 35.184.132.124. |
| `VERIZON_SIP_NETS` | No (required for Verizon mode) | 203.0.113.0/28,198.51.100.7 | Comma list of EVERY Verizon signaling source (SIP Gateway + ATF-IP SBCs + OPTIONS monitors) as IPv4 or IPv4/prefix (bare IPs → /32; invalid entries dropped with WARNING). Static trust (flag 5), carrier-ingress branch, `TO_CARRIER` egress selection, REPLY_HANDLER scrub gate, entrypoint MTU-hint routes (`mtu lock 1400`). |
| `VERIZON_TF_IPS` | No (unset = MIXED class) | 198.51.100.7 | Optional ATF-IP (toll-free) sources if distinct from the SIP Gateway ones → `#!define VERIZON_TF_SPLIT`: those are the TF ingress class, other Verizon sources non-TF. Unset ⇒ the toll-free ingress class check is SKIPPED for Verizon sources (both products on shared IPs). |
| `VERIZON_PROBE_IPS` | No (unset = no probe group, WARNING) | 203.0.113.10,203.0.113.11 | Verizon SIP Gateway HOST IPs to OPTIONS-probe — dispatcher group 13, one line per IP, VERIZON_VIP-sourced, any order (first gets `duid=verizon-<zone>`, then `-2`, …; the NOC identity comes from the `carrier_trunks` row carrying the IP — put the IP on that row in TED first, or the probe reads `verizon-unmapped-…`). |
| `VERIZON_ZONE` | No (default from `VERIZON_VIP` octet: 10.142→east, 10.138→west, 10.128→central; else SBC_ID prefix) | central | Zone label → dispatcher `duid=verizon-<zone>` (status-row key only; migration 62 maps group 13 by IP) and `X-Inbound-PoP: <zone>-orig` on Verizon-originated calls (the `carrier_trunk_health` `orig_map` key). |
| `VERIZON_TRANSPORT` | No (default udp) | tcp | Verizon mode only (§8.15 "Transport"): `tcp` ⇒ `#!define VERIZON_TCP` — every Verizon-bound request (Step 1b INVITE, 422 retry, FS-originated ACK/BYE/re-INVITE via `route[VZ_TCP_EGRESS]`, group-13 probes) leaves `tcp:VERIZON_VIP:5060`, and every Verizon-visible Contact / outer Record-Route carries `;transport=tcp`. `udp`/unset ⇒ every `#!ifdef VERIZON_TCP` block removed, render byte-identical. Anything else ⇒ WARNING + udp. With Verizon mode off: NOTE, inert. Inbound from Verizon is accepted on both transports in either mode. Set on BOTH SBCs of a zone. |
| `VERIZON_REFRESHER` | No (default uac) | uas | Verizon mode only (§8.15 "Verizon SE options"): `uas` ⇒ `#!define VERIZON_REFRESHER_UAS` — a Verizon-bound INVITE offers `Session-Expires: 1800;refresher=uas` (Bandwidth/Sinch keep uac), the 422 retry toward Verizon `3600;refresher=uas`, and `REPLY_HANDLER` relays a Verizon answer that says `refresher=uas` with an interval we keep (90..1800) to FS unchanged, so FS does not refresh (a clamped interval still goes to FS as uac). `uac`/unset ⇒ every `#!ifdef VERIZON_REFRESHER_UAS` block removed, render byte-identical. Anything else ⇒ WARNING + uac. With Verizon mode off: NOTE, inert. Set on BOTH SBCs of a zone. |
| `VERIZON_NUMBER_FORMAT` | No (default asis) | e164 | Verizon mode only (§8.15 "Verizon SE options"): `e164` (+1NXXNXXXXXX) / `11` (1NXXNXXXXXX) / `10` (NXXNXXXXXX) ⇒ `#!define VERIZON_NUMFMT` + `VERIZON_NUMFMT_E164`/`_11`/`_10` — on a Verizon-bound INVITE `route[VZ_NUMFMT]` rewrites the NANP user part of the R-URI, To, From, Contact, PAI and Diversion (non-NANP, short codes, user params: untouched); applied after `E164_EGRESS`, so it wins for Verizon. STIR claims stay canonical (`route[STIR_TN_CANON]`). Inbound and non-Verizon legs never change. `asis`/unset ⇒ every `VERIZON_NUMFMT*` block removed, render byte-identical. Anything else ⇒ WARNING + asis. With Verizon mode off: NOTE, inert. Set on BOTH SBCs of a zone. |
| `VIP_EGRESS` | No (default off) | on | Carrier-bound INVITE egress from the external NLB VIP for INVITEs received on the signaling ILB VIP (`if ($Ri == "SIGNALING_VIP") { $fs = "udp:ADVERTISE_IP:5060"; }` in `route[TO_CARRIER]` Step 9, compiled in via `#!define VIP_EGRESS` + `SBC_SIGVIP_DEDICATED`). on/true/1 = ON, anything else = OFF; entrypoint forces OFF (warning) when `SBC_SIGNALING_VIP` is unset. Direct-IP ingress keeps own-public-IP egress — the 6 SBC public IPs stay whitelisted. BANDWIDTH destinations only: Sinch (any non-Bandwidth) INVITEs always keep own-public-IP egress. Enable on both SBCs of a zone. See "Carrier-bound INVITE egress" in §5 Dispatcher Configuration. |

The `carrier-monitor`, `vmagent` and `node-exporter` sidecars in `docker-compose.sbc.yml` have their own variables (`CARRIER_STATUS_URL`, `OPS_AGENT_TOKEN`, `METRICS_ZONE`, …). They are listed in `.env.sbc.example`, not here.

## 7. SIP Call Flows

Addresses are written as roles: `VIP` = `ADVERTISE_IP` (the zone's external NLB VIP), `SIGVIP` = `SIGNALING_VIP` (the internal signaling VIP, or `SBC_INTERNAL_IP` in legacy mode), `FS` = the selected FreeSWITCH VPC address. The cross-component view is in `docs/agents/TELEPHONY.md`.

### 7.1 Inbound: carrier -> Kamailio -> FreeSWITCH

```
Carrier PoP (for example Bandwidth 67.231.2.12)
  |  INVITE sip:+1NXXNXXXXXX@VIP:5060
  v
Kamailio (listen VIP:5060)
  - flag 5 (static carrier)           -> no pike / scanner checks
  - TF_INGRESS_CHECK                  -> 404 on a class mismatch
  - bw_dedup (3 s)                    -> 482 for a duplicate
  - bw_cps (BW_CPS_LIMIT per second)  -> 503 + Retry-After: 5
  - A-leg record_route_preset("SIGVIP;r2=on;fs=5080", "VIP;fs=5080")
  - dlg_manage(), $dlg_var(fs_port) = 5080
  - strip + stamp X- headers, capture Identity
  - NAT_DETECT (force_rport, fix_nated_contact)
  - DISPATCH: ds_select_dst("1", "8")  (FS-1 unless it is down)
  |  INVITE sip:+1NXXNXXXXXX@FS:5080
  v
FreeSWITCH internal profile (:5080)
  - 200 OK goes back through Kamailio
  - REPLY_HANDLER: SDP scrub, Contact -> VIP; FreeSWITCH's Session-Expires untouched
  - carrier BYE / re-INVITE: WITHINDIALOG head arm -> TO_FS_INDIALOG -> FS:5080
```

### 7.2 Outbound: FreeSWITCH -> Kamailio -> carrier

```
FreeSWITCH external profile (:5090)
  |  INVITE sip:+1NXXNXXXXXX@SIGVIP:5060
  |  X-Carrier-IP: <trunk IP>  (or legacy X-Carrier: primary)
  |  X-Original-CID: +1NXXNXXXXXX     User-Agent: VoicePlatform/…
  v
Kamailio (listen SIGVIP:5060)
  - flag 5 (internal), User-Agent matches -> TO_CARRIER, no Record-Route yet
  - Step 1a/1: pick the carrier IP; validated X-Carrier-IP sets flags 8+9
  - Step 2:   From host = VIP, To host = carrier IP
  - Step 3:   strip FS headers; add Session-Expires 1800 / Min-SE 90; add Contact (VIP)
              msg_apply_changes()
              record_route_preset("VIP;fs=5090", "SIGVIP;r2=on;fs=5090")
  - Step 4:   Via untouched (two Vias is valid)
  - Step 5:   PAI from X-Original-CID
  - Step 6:   User-Agent, Allow, Supported: timer,replaces
  - Step 7:   SDP private IPs -> FS_PUBLIC_IP
  - Step 8:   X-CID (A-leg Call-ID)
  - Step 8.5: STIR Identity set, $avp(stir_outcome)
  - Step 9:   t_relay(), failure_route CARRIER_FAILURE, onreply REPLY_HANDLER
  |  INVITE sip:+1NXXNXXXXXX@<carrier IP>:5060
  v
Carrier
  - 200 OK back through Kamailio
  - REPLY_HANDLER: carrier Session-Expires normalised; X-Stir-Outcome added for FS
  - carrier BYE / re-INVITE: WITHINDIALOG head arm -> TO_FS_INDIALOG -> FS:5090
  - FS BYE / ACK: loose_route() r2 double-pop -> carrier, from the VIP socket
```

### 7.3 SIP Trunk: customer PBX -> Kamailio -> FreeSWITCH

```
Customer PBX (203.0.113.50)
  |  INVITE sip:+1NXXNXXXXXX@VIP:5060
  v
Kamailio
  - untrusted: blocklist, sanity, pike, SCANNER_DETECT
  - A-leg record_route_preset (same as 7.1)
  - TRUNK_AUTH:
      1. trunk_auth_ips JOIN sip_trunks WHERE ip_address = source AND enabled
      2. trunk_cps limit
      3. strip, then append X-Trunk-ID, X-Customer-ID, X-Max-Channels, X-SBC-ID
      4. dlg_manage(), $dlg_var(fs_port) = 5080
      5. DISPATCH
  |  INVITE sip:+1NXXNXXXXXX@FS:5080  + X-Trunk-ID …
  v
FreeSWITCH internal profile: public.xml sees a numeric X-Trunk-ID -> trunk_outbound.lua
```

### 7.4 Trunk Inbound Delivery: FreeSWITCH -> Kamailio -> customer PBX

```
FreeSWITCH external profile (:5090)
  |  INVITE with X-PBX-Dest: 203.0.113.50
  v
Kamailio (request_route PBX branch, inline)
  - $du / $rd = PBX IP, port 5060
  - To / From / PAI hosts: 127.0.0.1 and 10.142.x.x -> VIP
  - Identity ownership: remove FS copies, re-emit the inbound chain once,
    optional div (§8.13); then remove every X- header (remove_hf_re "^[Xx]-")
  - $avp(stir_outcome), t_on_reply PBX_REPLY_HANDLER
  - record_route()   (plain, not the preset)
  - SDP: 10.142.x.x and 127.x -> FS_PUBLIC_IP
  - t_relay(), failure_route TRUNK_DELIVERY_FAILURE
  |  INVITE sip:+1NXXNXXXXXX@203.0.113.50:5060
  v
Customer PBX
```

The From/PAI and SDP substitutions on this leg match the literal `10.142.` prefix (the East VPC range), not `INTERNAL_SUBNET`. See "Known issues" at the end of this guide.

## 8. Critical Gotchas

Each entry: what breaks, why, the rule.

### 8.1 subst() Cannot Fix Via Corruption

- **What breaks:** removing FreeSWITCH's Via (`remove_hf("Via")` + `msg_apply_changes()`, or `subst()`) leaves orphaned text that merges with the next header:
  ```
  ;received=10.142.0.100;rport=5090Max-Forwards: 69
  ```
- **Why:** tm re-applies `;received=` and `;rport=` from transaction state **after** the routing script runs.
- **The rule:** leave FreeSWITCH's Via in place. Two Vias is valid (RFC 3261). Use `remove_hf()`/`append_hf()` for other headers, never `subst()` on Via.

### 8.2 record_route() vs msg_apply_changes() Order

- **What breaks:** all header cleanup in `route[TO_CARRIER]` is silently ignored.
- **Why:** adding Record-Route before `msg_apply_changes()` makes it fail with "cannot apply msg changes after adding record-route header".
- **The rule:** in `route[TO_CARRIER]`, `record_route_preset()` comes **after** `msg_apply_changes()`. For that reason `request_route` skips its own preset for FreeSWITCH-originated INVITEs (the `!(isflagset(5) && $ua =~ …)` guard).

### 8.3 NAT Detection Must NOT Apply to FreeSWITCH Traffic

- **What breaks:** private addresses leak to the carrier, and FreeSWITCH's Contact is replaced with a private source IP.
- **Why:** `force_rport()` adds `;received=<private IP>;rport=5090` to FreeSWITCH's Via. `fix_nated_contact()` overwrites a Contact that already carries the public IP (`ext-sip-ip`).
- **The rule:** `route[NAT_DETECT]` runs only for inbound traffic from external sources and for their re-INVITEs.

### 8.4 Contact Header in TO_CARRIER Must Be Added Before msg_apply_changes()

- **What breaks:** "bad sip message or missing Contact hdr" → no dialog → ACK routing breaks → BYE returns 404.
- **Why:** the dialog module reads Contact when the Record-Route is added. After `remove_hf("Contact")` there is none until the new one is appended.
- **The rule:** `remove_hf("Contact")`, append the new Contact at once, then `msg_apply_changes()`, then `record_route_preset()`.

### 8.5 Bandwidth Sends Duplicate INVITEs

- **What breaks:** without dedup the platform creates two call legs for one call.
- **Why:** Bandwidth sends the same inbound call from several edge proxies at once: different source IPs, different Call-IDs, same From and To.
- **The rule:** `bw_dedup` (key `$fU::$tU`, 3 s) answers duplicates with `482 Loop Detected - Merged`. The key is source-independent on purpose and is shared by every carrier. A reject for class or CPS must not leave a key behind (§4.1).
- With one active SBC per zone the dedup is deterministic across carrier edges.

### 8.6 Session Timer Normalization is Required

- **What breaks (1):** Bandwidth sometimes answers `Session-Expires: 30`. FreeSWITCH (`minimum-session-expires=90`) ignores it and arms no refresh. Bandwidth ends the call when its 30 s timer expires.
  - **The rule:** `REPLY_HANDLER` rewrites carrier values below 90, unparseable, or above 1800 to `1800;refresher=uac`.
- **What breaks (2):** raising a legitimate carrier interval. FreeSWITCH as B-leg UAC refreshes at half of what it is told; told 1800 for a carrier's 600, it refreshes at about 900 s, after the carrier has expired the session.
  - **The rule:** 90 to 1800 is kept. Lowering is always safe; raising never is.
- **What breaks (3):** rewriting FreeSWITCH's own replies. Until 2026-09-24 the normalisation ran on all replies. FreeSWITCH's A-leg 200 said `Session-Expires: 120;refresher=uac`; Kamailio told the carrier 1800; Sinch (the refresher) planned its refresh at about 900 s; FreeSWITCH's real timer expired at about 108 s and it sent BYE `Reason: SIP;cause=408;text="Session timeout"`.
  - **The rule:** only carrier replies are normalised. FreeSWITCH answers 1800 itself (`sofia_session_timeout` in `docker/freeswitch/scripts/inbound_router.lua` and `trunk_outbound.lua`), so the carrier always sees the interval FreeSWITCH really armed.

### 8.7 Double Record-Route for Multi-SBC NLB

`enable_double_rr=1`, and both legs use `record_route_preset()` with two URIs:

```
Record-Route: <sip:ADVERTISE_IP:5060;fs=509x[;fsn=N];lr>            outer: the external VIP, what the carrier sees
Record-Route: <sip:SIGNALING_VIP:5060;r2=on;fs=509x[;fsn=N];lr>     inner: what FreeSWITCH sees
```

| Leg | Call |
|---|---|
| B-leg (`route[TO_CARRIER]`) | `record_route_preset("ADVERTISE_IP:5060;fs=5090;lr", "SIGNALING_VIP:5060;r2=on;fs=5090;lr")` |
| A-leg (`request_route`) | `record_route_preset("SIGNALING_VIP:5060;r2=on;fs=5080;lr", "ADVERTISE_IP:5060;fs=5080;lr")`: reversed, so the outer and inner roles come out right for the inbound direction |

- `SIGNALING_VIP` is the zone's internal signaling VIP in dedicated mode and `SBC_INTERNAL_IP` otherwise (§3.2).
- With `FS_HA_PAIR` every entry also carries `;fsn=1` or `;fsn=2`: the FreeSWITCH that owns the call. On the A-leg, `fsn=2` is stamped when `fshealth` says FS-1 is down and FS-2 is up; on the B-leg it follows the source IP of the INVITE.
- In Verizon mode the outer entry renders `$var(adv_ip)` (§8.15).

**The `;r2=on` marker (FreeSWITCH direction only)**

- What it does: `r2=on` is rr's own double-Record-Route marker. When `loose_route()` pops an own first Route that carries `r2`, it also consumes the next Route and forces the send socket to that URI's listen socket (5.8 `loose.c` `after_loose()` / `is_2rr()`; the check reads the first Route only).
- Where it goes: on the FreeSWITCH-facing entry only, because that entry is the first Route only in the FreeSWITCH → carrier direction.
- What breaks without it: the leftover VIP Route makes the SBC send the request to itself over loopback (the VIP is a local address), process it again, and stack a second own Via on the carrier-bound BYE. Production did exactly this from 2026-08-03 to 08-21.
- In the carrier → FreeSWITCH direction the VIP is the first Route and never carries `r2`. The marker neither helps nor harms there. Those requests are not routed by `loose_route()` at all (§8.10).

**The `;fs=` marker (stateless carrier-side dispatch)**

- `fs=5080` on the A-leg preset, `fs=5090` on the B-leg preset, on both entries.
- The peer echoes our Record-Route set in its Route headers (some shapes echo an entry as the R-URI). Any SBC can therefore read the target FreeSWITCH profile port from the request itself, with no dialog state.
- URI parameters on our own entries are inert to rr (`is_myself` matches host and port; `is_2rr`/`is_strict` look only at `r2`/`lr`) and must be echoed unchanged per RFC 3261. Bandwidth already echoes `ftag` and `did`.

**Why the inner entry exists.** The load balancers are pass-through. FreeSWITCH sends its in-dialog ACK/BYE to its first Route, the inner entry, which leads to the ACTIVE SBC without touching the external NLB. This needs `alias=` for that address so `loose_route()` treats it as local.

**Contact versus SDP.** Contact and From use `ADVERTISE_IP` (for SIP routing). SDP `c=` uses `FS_PUBLIC_IP` (where RTP really flows). Mixing them breaks either signaling or audio.

### 8.8 Topology Hiding is Manual, Not via topoh Module

- **What breaks:** topoh adds `TH=` markers that the manual cleanup in `route[TO_CARRIER]` then has to remove, and it masks instead of stripping.
- **The rule:** `topoh.so` stays commented out. Hiding is `remove_hf()` + `append_hf()` + `subst_body()` on the SDP.

### 8.9 FS Profile Port Selection (fs= marker first, dialog variable as fallback)

- **What breaks:** an in-dialog request sent to the wrong FreeSWITCH profile gets a Sofia `481`. The two profiles (`:5080`, `:5090`) are independent SIP agents.
- **Order of sources** (in `route[TO_FS_INDIALOG]`):
  1. The `;fs=` marker in a Route header or the R-URI. Stateless; works on any SBC.
  2. `$dlg_var(fs_port)`, set at INVITE time (5080 inbound/trunk, 5090 outbound). Only the SBC that owns the dialog has it. The read is an exact Call-ID + tags lookup and does not depend on `dlg_match_mode` (see the modparam comment in `kamailio.cfg`; `dlg_match_mode=1` is kept as the tolerant setting for paths that do run `loose_route()`).
  3. Guess 5090 and retry once on 5080 after a `481` (`failure_route[FS_PORT_FAILOVER]`). Not possible for ACK (no transaction).
- The FreeSWITCH node is resolved the same way: `$dlg_var(fs_node)`, then `;fsn=`, then FS-1 with one retry on the other node.

### 8.10 Carrier-side in-dialog routing (BYE/ACK/re-INVITE 481) — FINAL DESIGN: stateless dispatch, no loose_route() for network-side requests

**The rule: a carrier or PBX in-dialog request never reaches `loose_route()`.** `route[WITHINDIALOG]` hands it to `route[FROM_NET_INDIALOG]` → `route[TO_FS_INDIALOG]` first.

Status:

- LIVE on all 6 SBCs in 3 zones since 2026-08-24 (PR #65). The live test matrix below passed in West, East and Central: far-end and caller-side hangups tear down at once, no 481, one VIP Via, BYEs reach FreeSWITCH on the right profile port. This is the owner's record of the rollout; the repo holds no log of it.
- Reviewed against the 5.8 `rr/loose.c` source, the rr/tm/dialog documentation and RFC 3261.
- Wording: in the text below "SBC_INTERNAL" / "inner" means the inner Record-Route entry. Since the active/standby cutover it renders `SIGNALING_VIP` (§8.7); the logic is the same.
- Why the defect came and went before the fix: whether teardown worked depended on each Bandwidth PoP's NLB 5-tuple pin landing on the SBC that owned the B-leg. Restarts re-rolled the pin. With this design the pin does not matter.

#### The disease (source-verified against Kamailio 5.8 `rr/loose.c`)

Topology hiding rewrites FreeSWITCH's Contact to the NLB VIP (`ADVERTISE_IP`), so EVERY
carrier/PBX in-dialog request arrives with **R-URI == one of our own addresses** — on
BOTH SBCs (both listen on/advertise the VIP) — plus `Route: [VIP, SBC_INTERNAL_owner]`.
`loose_route_mode()` dispatches on exactly that shape: *R-URI is myself + Route header
present + to-tag* → **`after_strict()`** — the RFC 2543 strict-router recovery — fires
**unconditionally** (r2 plays no role in the trigger). `after_strict()` then:

1. sets **`$du` = the FIRST Route** — our own VIP → a guaranteed loopback self-hairpin
   (the VIP is a local address on every SBC), one stacked `Via:<VIP>` per pass;
2. **promotes the LAST Route into the R-URI verbatim** (`rewrite_uri()` via
   `find_rem_target()`) — the owner SBC's private `sip:10.138.0.x:5060;lr;ftag;did`
   becomes the R-URI, params and all — and removes only that last Route.

The route set is destroyed and the packet's fate then depends on which SBC re-receives
it, its dialog state, and which patch generation it runs — the captured result was a
3×`Via:<VIP>` BYE egressing an SBC **public** interface to FS with an SBC R-URI, and
Sofia answering **481** (wrong port or an R-URI Sofia can't associate → 481 every time;
the two FS profiles :5080/:5090 are independent SIP agents). `after_strict()` is correct
for a genuine upstream strict router; our R-URI==self comes from topology hiding, and
rr has no way to know the difference. **Conclusion: carrier-side in-dialog requests must
never be given to `loose_route()` at all.**

#### The fix (design A — stateless deterministic dispatch)

1. **`;fs=` dispatch marker in both Record-Route presets** (§8.7): A-leg preset carries
   `;fs=5080`, TO_CARRIER preset `;fs=5090`, on BOTH entries. The peer echoes the RR set
   verbatim in its Route headers on every in-dialog request (Bandwidth demonstrably echoes
   `ftag`/`did` already), and RR-URI-as-R-URI shapes carry it in the R-URI. The target FS
   profile port is therefore IN THE REQUEST — readable by ANY SBC with zero dialog state.
2. **`route[WITHINDIALOG]` head arm, BEFORE `loose_route()`:**
   `!IS_INTERNAL_SOURCE && $si != SIPP_TESTING_IP && is_myself($rd)` →
   `route[FROM_NET_INDIALOG]` (re-INVITE: `NAT_DETECT` + `record_route()`, mirroring the
   legacy in-dialog INVITE handling) → `route[TO_FS_INDIALOG]`.
3. **`route[TO_FS_INDIALOG]`** (the ONE terminal FS delivery path, also used by the
   no-Route safety nets and the self-loop redirect): resolve port `;fs=` in Route (either
   header) → `;fs=` in R-URI → `$dlg_var(fs_port)` (owner-only fallback for pre-marker
   dialogs) → guess 5090 + one-shot 481 retry on 5080
   (`failure_route[FS_PORT_FAILOVER]`, non-ACK). Build a clean `sip:<user>@FS_IP:port`
   (preserve `$rU` — it IS FS's Contact user echoed back: the TN on the A-leg,
   `mod_sofia` on the B-leg; fall back to `$tU`), `remove_hf("Route")` (we terminate the
   route set — FS must never see Route headers), `$du = sip:FS_IP:port` → mhomed picks
   the internal socket (192.168.x is only reachable via the VPC interface — same
   mechanism as every DISPATCH INVITE, so the BYE reaches FS from an internal `10.x`
   source, single SBC Via, never the public path).
4. **`;r2=on` RESTORED on the inner (SBC_INTERNAL) preset entries** — FS-direction only
   (§8.7). Carrier-side it was always invisible; FS-side it restores the April
   single-traversal behavior (`after_loose()` double-pop + VIP send socket).
5. **`dlg_match_mode=1`** is kept as the tolerant setting for paths that run
   `loose_route()`. It does NOT affect the `$dlg_var(fs_port)` fallback: that read is an
   unconditional exact Call-ID + tags lookup (see the modparam comment in `kamailio.cfg`).

Invariants preserved: topology hiding, `bw_dedup`, NAT_DETECT never on FS traffic
(head arm is external-source-only, matching the old conditional exactly), TEST-PATH
(SIPp is excluded from the head arm by BOTH clauses — internal SIPp via
`IS_INTERNAL_SOURCE`, external SIPp via `$si != SIPP_TESTING_IP` — so test dialogs
always reach their dedicated TEST-PATH machinery), STIR hooks, 422/5xx carrier
failover, REPLY_HANDLER Contact rewriting, Contact-before-`msg_apply_changes`,
`record_route`-after-`msg_apply_changes`, no topoh, `alias=SBC_INTERNAL_IP:5060`.

#### Mixed-state / transition behavior (deploy-window safety)

Each updated SBC is **self-sufficient**: a carrier request hitting it directly is
handled correctly regardless of the peer's config generation. Shapes relayed BY a
stale peer (its `after_strict()` output: no-Route + R-URI == our SBC_INTERNAL, from an
internal source) land in the no-Route arms' `is_myself($rd)` safety net → same
`TO_FS_INDIALOG` delivery. Dialogs **established before** the marker deploy have no
`;fs=`: at the owner, `$dlg_var(fs_port)` resolves the port; at the non-owner, the
5090-guess + 481-retry recovers BYE/UPDATE/INFO (one ~1ms internal round-trip); a
pre-marker 2xx **ACK** on the non-owner cannot be retried (no transaction) and is
best-effort — strictly better than the prior state, where it was 100% lost. These
old dialogs age out within one session-timer cycle.

#### Live test matrix (run per zone before calling it fixed; Homer signatures)

For each cell: **PASS** = the BYE reaches FS as `BYE sip:<user>@<FS_IP>:<port>` (A-leg
`:5080`, B-leg `:5090`) from an SBC **internal** `10.x` source, exactly ONE SBC
`Via:<VIP>` on the FS leg, FS answers `200 OK`, and the phone drops immediately.
**FAIL** signatures to grep: R-URI containing `:5060;lr` toward FS, 3× stacked
`Via:<VIP>`, `received=<SBC public IP>` on the FS-received top Via, Sofia `481`.

| Cell | Wire shape in | cfg branch | Expected |
|---|---|---|---|
| Callee hangup, NLB→either SBC, new dialog | R-URI `sip:mod_sofia@VIP`, Route `[VIP;fs=5090, inner;r2;fs=5090]` | head arm → TO_FS_INDIALOG (tier 1) | FS :5090, 200 OK, caller phone drops via FS A-leg BYE |
| Caller hangup, NLB→either SBC, new dialog | R-URI `sip:<TN>@VIP`, Route `[VIP;fs=5080, inner;r2;fs=5080]` | head arm → TO_FS_INDIALOG (tier 1) | FS :5080, 200 OK, callee leg dropped by FS |
| Either hangup, pre-marker dialog, NLB→owner | no `fs=` in Routes | head arm → tier 3 (`$dlg_var`) | correct port first try |
| Either hangup, pre-marker dialog, NLB→non-owner | no `fs=`, no dialog state | head arm → tier 4 guess+retry | ≤1 internal 481 then 200 on the other port |
| Carrier re-INVITE (session refresh) | INVITE, R-URI==VIP, Route pair | head arm → FROM_NET_INDIALOG (NAT_DETECT+record_route) → TO_FS_INDIALOG | FS answers 200 w/ SDP; refresh completes |
| Carrier 2xx ACK | ACK, R-URI==VIP, Route pair | head arm → TO_FS_INDIALOG | ACK lands on correct profile; no 200-retransmit storm |
| FS-originated BYE/ACK (both legs) | Route `[inner;r2, VIP]`, R-URI=carrier Contact | loose_route → after_loose double-pop | single traversal, ONE `Via:<VIP>`, egress from VIP socket to Bandwidth |
| SIPp test in-dialog | single plain internal RR | TEST-PATH fast exit | unchanged |
| Trunk PBX-side BYE (trunk-delivery leg) | R-URI = FS real Contact (not ours) | loose_route (head arm skipped: R-URI not myself) | unchanged |

#### HEP extraction used to diagnose (qryn/ClickHouse on the East `services` VM)
```
sudo docker exec voip-clickhouse clickhouse-client --query "SELECT timestamp_ns, string FROM qryn.samples_v3 WHERE string LIKE '%<callid-A>%' OR string LIKE '%<callid-B>%' ORDER BY timestamp_ns ASC FORMAT Vertical"
```
(SIP text is in `qryn.samples_v3.string`; do NOT `| tee` a failing query — `tee` truncates the output file even on error.)

#### History: superseded iterations (kept for the record — do NOT resurrect)

1. **April design ("r2=on required, inner Route reaches the owner")** — half right.
   `r2` on the inner entry is correct and necessary **for the FS→carrier direction
   only** (`is_2rr()` reads the FIRST Route; inner is first only in FS's route set).
   The claim that the carrier direction "pops ONLY the VIP, leaving the inner Route
   to reach the dialog-owning SBC" was **false**: with R-URI==self, `after_strict()`
   fires before any popping logic and destroys the set. Carrier-side teardowns were
   structurally broken from day one.
2. **Option A, 34a7f70 (2026-08-03): drop r2 from both presets + `$dd`-keyed
   non-owner relay** — attacked the wrong lever twice. Dropping `r2` changed nothing
   carrier-side (it was never consulted there) and broke the FS-direction double-pop
   (re-introducing the wire hairpin + duplicate Via it had fixed). The relay keyed on
   `$dd ∈ GCE_INTERNAL_NETWORK`, but `after_strict()` sets `$du` to the **VIP** (first
   Route) — never a peer-internal address — so the relay **could not fire** on the
   real shape; the BYE self-hairpinned instead. Never live-verified.
3. **2707a10 (owner no-Route `is_myself($rd)`→FS guard)** — right instinct (decide by
   R-URI, not source), wrong location: the failing packet stays in the
   loose_route()-SUCCESS branch (promotion returns RR_DRIVEN), so the no-Route guard
   was unreachable for the primary shape. Also read `$dlg_var(fs_port)` in a context
   where `dlg_match_mode=0` (did-only) could never match a no-Route request → always
   defaulted to 5090, wrong for every A-leg (caller-side) BYE. The guard survives in
   spirit as the mixed-state safety net (now delivering via `TO_FS_INDIALOG`).
4. **b38f985 (loose_route-SUCCESS promoted-R-URI guard)** — correctly identified the
   promotion but kept chasing its outputs: owner/non-owner branching on `$rd`, a
   non-owner→owner relay (another traversal, another config-generation dependency),
   `$dlg_var` reads with the same `dlg_match_mode=0` flaw, and its relay left the
   leftover `Route:[VIP]` attached (per 5.8 `after_strict()` only the LAST Route is
   removed), handing the owner a shape whose self-loop redirect (keyed on
   `IS_INTERNAL_SOURCE`) would bounce it to Bandwidth. Never deployed.

   The common failure mode of 2-4: **treating `after_strict()`'s output shapes as the
   problem instead of the fact that `after_strict()` runs at all.** The final design
   removes the generator; there are no shapes left to chase.

### 8.11 Post-failover teardown (active/standby flip) — what an operator sees

Each zone's SBC pair is active/standby by NLB health check (identical config on both; `db_mode=0`, no DMQ — dialog and transaction state is per-SBC and never replicated). After a flip:

- **Established calls tear down on EITHER SBC.** Carrier-side BYE/ACK/re-INVITE are dispatched statelessly by the `;fs=` Route marker (§8.10); FS-side BYEs (carrier-bound AND trunk-PBX-bound) are `forward()`ed statelessly in the WITHINDIALOG tail. No dialog lookup is on the call path, so the new active needs nothing from the old one.
- **Ghost dialog entries on the ex-active age out at `default_timeout=7200` (2h).** Every call the ex-active owned at the flip never sees its BYE there (it landed on the new active), so `dlg.stats_active`, `kamailio_dialog_active_dialogs` and the `carrier_trunk` profile gauges on THAT SBC over-read for up to 2h, then self-correct. Gauges/shm only — expiry is silent (no `send_bye`, by design: the call is over or was torn down via the peer; a generated BYE would be wrong). 7200 = 2× the largest Session-Expires we ever accept (3600 on the 422 retry; normal 1800, refresh ~900s), and the dialog module re-arms the timer on every sequential request (`timeout_noreset=0` default — carrier re-INVITEs via `dlg_manage()` in FROM_NET_INDIALOG, FS re-INVITEs via the rr callback in `loose_route()`), so a live long call never expires from bookkeeping; FS `max-duration=43200` bounds real calls. `timeout_avp` (`$avp(dlg_timeout)`) is declared but never set — all dialogs use the default.
- **Setups in flight at the flip are lost** (standard HA semantic). The carrier's CANCEL for such an INVITE reaches the new active with no transaction: it now gets `481` (flag-5 trusted sources only) instead of a silent drop, so the carrier stops retransmitting immediately and the forwarded leg stops phantom-ringing. FS-side B-leg setups in flight fall through to `inbound_router.lua`'s `progress_timeout` failover loop.
- **Verify after a drill:** `kamcmd dlg.stats_active` on the ex-active decays to ~0 within 2h; Homer shows a single `481` from the new active to the carrier's CANCEL, no CANCEL retransmit train.

### 8.12 Peer reply hand-off (active/standby pair) — `SBC_PEER_INTERNAL_IP`, default off

**Problem.** Carrier replies to VIP-sourced requests (VIP-egress INVITE/CANCEL, the group-6/7 VIP-sourced Sinch OPTIONS probes) return through the external NLB to whichever SBC is NLB-ACTIVE. In steady state that is the sender; during **failback** (ex-active still alive with in-flight transactions) or a **maintenance drain** it is the OTHER SBC, which has no tm transaction: core stateless-forwards the reply to FS by via2 (raw — no REPLY_HANDLER, no Session-Expires normalization) while the owner's tm never sees it → Timer A retransmits, fr_inv_timer → local 408 → `failure_route[CARRIER_FAILURE]` re-INVITEs the alternate PoP with the same Call-ID → duplicate ring at the callee. The standby's VIP-sourced OPTIONS replies are dropped the same way ("no 2nd via"), so it reads Sinch orig groups 6/7 Inactive forever.

**Mechanism** (`reply_route`, inside the existing `!t_check_trans()` branch after `sip_trace()`; compiled in only by `#!define SBC_PEER_HANDOFF`): when `$Ri == ADVERTISE_IP` (received on the external VIP bind) AND `!route(IS_INTERNAL_SOURCE)` AND `$rm` ∈ {INVITE, CANCEL, OPTIONS} AND `$sht(peerhealth=>up) == 1`, `send_data("sip:SBC_PEER_IP:5060", "$mb")` ships the received datagram VERBATIM (corex `udp_send` of `$mb` = `msg->buf`; no Via touched) to the peer's VPC IP and `drop` stops core's own via2 forward. The peer's tm matches it by the top-Via branch (`t_reply_matching` keys on hash/md5/branch + CSeq method and never reads the packet source or receive socket) and processes it exactly as if the carrier had sent it there. `send_data` — NOT `send_udp`, which is `REQUEST_ROUTE|FAILURE_ROUTE` only and fails `kamailio -c` in reply_route. All 5.8.8 file:line citations are in the cfg comment.

**Method scope.** INVITE (the duplicate-ring case), CANCEL (stops tm's CANCEL retransmit train), OPTIONS (probe replies → the standby's dispatcher reads real carrier health). **BYE excluded on purpose:** FS→carrier BYEs are stateless-forwarded (§8.10 WITHINDIALOG tail) — no transaction on either SBC — a hand-off would only add a hop.

**Liveness gate.** Dispatcher group 10 (`sip:SBC_PEER_IP:5060`, NIC-sourced OPTIONS, same probing as group 1) is mirrored into `peerhealth=>up` by `event_route[dispatcher:dst-up|dst-down]` exactly like `fshealth` (matched on `$ru` — the 5.8 event-route gotcha; exact-URI match; seeded 1 at mod-init). A UDP send to a dead host does not fail, so without the gate a reply would simply vanish; peer DOWN ⇒ fall through to today's stateless via2 forward — the raw copy that lets a setup survive an SBC death mid-INVITE. Residual: the probe detection window after a SILENT peer death (~40-45s, fr_timer-bound; ~10-15s if it answers with an error) still hands those replies to the dead peer. The peer answers our OPTIONS from an internal source with 200 regardless of its own FS health (the FS-aware 503 arm is `!IS_INTERNAL_SOURCE`) — correct, its tm is what must be alive. Group 10 is NOT a carrier: carrier-monitor `CARRIER_SETIDS` excludes it; its flaps only bump the `dsmon` gen counter (one extra snapshot).

**Loop safety.** The copy reaches the peer from our `SBC_INTERNAL_IP` ⇒ `IS_INTERNAL_SOURCE` ⇒ the guard cannot fire again (and `$Ri` there is the NIC bind, not the VIP); a peer with no transaction either does today's via2 forward. A `send_data` failure also falls through (WARN).

**Receiver-side classification — `route[REPLY_SRC]` (2026-10-30).**

- What broke: on the owner, a handed-off reply arrives with `$si` = the peer's VPC IP, which `route(IS_INTERNAL_SOURCE)` matches. `onreply_route[REPLY_HANDLER]` therefore treated every handed-off **carrier** reply as a FreeSWITCH reply: Contact rewritten to the VIP, RFC1918 SDP scrubbed to `FS_PUBLIC_IP`, the Verizon scrub gate (§8.15 item 8) and the `X-Stir-Outcome` hand-back (§8.14) skipped.
- Why it went unnoticed: for Bandwidth the WITHINDIALOG self-loop reroute masked it. For a Verizon dialog in the failback window it led to the §8.15 item-12 `481` path.
- The rule: both onreply routes (`REPLY_HANDLER`, `PBX_REPLY_HANDLER`) call `route[REPLY_SRC]` first, and **every direction test reads its two variables**. `$si` is used only in wire-source log lines.

| Variable | Value |
|---|---|
| `$var(reply_src)` | The original sender. `$si`, except when `$si == SBC_PEER_IP`: then `$avp(carrier_ip)`, else `$T_req($rd)`. A null fallback leaves `0`: an external carrier of unknown address, never FreeSWITCH. |
| `$var(reply_internal)` | `1` when `route(IS_INTERNAL_SOURCE)` matches `$si`; forced to `0` for a hand-off (the sender only hands off replies from an external source, so the peer's VPC IP can never be the real origin). |

- `$avp(carrier_ip)` is transaction-scoped. `route[TO_CARRIER]` stamps it right before `t_relay()`, and `failure_route[CARRIER_FAILURE]` refreshes it on every PoP flip.
- `$T_req($rd)` (tmx: the R-URI host of the transaction's request) covers transactions `route[TO_CARRIER]` did not create: FreeSWITCH-originated in-dialog re-INVITEs relayed by `route[RELAY]`, and the `X-PBX-Dest` leg.
- Consumers: the 183/200 pass-through log guard, the SDP scrub direction (FreeSWITCH → `FS_PUBLIC_IP`, Verizon → none, carrier → `ADVERTISE_IP`), the FreeSWITCH Contact rewrite, the narrow session-timer exemption, and both `X-Stir-Outcome` guards. A handed-off carrier reply now carries the hand-back too (§8.14 blind spot 2 is closed).
- A reply from the peer's VPC IP on a transaction this SBC owns can only be a hand-off: the peer's stateless via2 forward goes to FreeSWITCH's Via, and group-10 probe replies are local transactions with no named onreply route.
- One INFO line per handed-off reply: `handed-off reply from peer <peer> for carrier <ip>: <code> <reason> for <method> (<callid>)`.
- The sending side is unchanged. Without `SBC_PEER_HANDOFF` the helper reduces exactly to `$si` / `IS_INTERNAL_SOURCE` and the three `$avp(carrier_ip)` stamps compile out. The helper itself renders in every mode.
- Verified on a docker harness (2026-10-30, 5.8.8 image, Verizon on, peer IP on `lo`; harness not in this repo):
  - a Verizon 200 OK (RFC1918 SDP, `Session-Expires: 30`) delivered from the peer IP reaches FreeSWITCH with SDP and Contact intact and SE 1800, the same as the direct case;
  - a handed-off Bandwidth 200 OK is byte-identical (ids canonicalised) to the direct relay;
  - a handed-off 200 to a FreeSWITCH-originated in-dialog re-INVITE resolves the carrier through the `$T_req($rd)` fallback (carrier SE 600 kept, Contact intact);
  - the pre-fix config fails the same checks.

**Dark when unset.** `SBC_PEER_INTERNAL_IP` unset, non-IPv4, or `== SBC_INTERNAL_IP` (WARNING) ⇒ every `#!ifdef SBC_PEER_HANDOFF` block compiles out, no `peerhealth` htable, the group-10 line renders as a comment — byte-identical config (render-diffed against pristine). Works in dedicated AND legacy signaling-VIP modes (the guard keys on the external VIP bind, present in both).

**Verify (passive).** Once live on both SBCs: the STANDBY's `kamcmd dispatcher.list` shows Sinch orig groups 6/7 `AP` (Active) instead of the documented Inactive-forever; group 10 is `AP` on both SBCs. The active logs `peer hand-off: … handed raw to peer` at INFO for INVITE/CANCEL (DBG for OPTIONS). Homer: a handed-off reply is traced twice by design — the stateless-residue `sip_trace()` on the receiver plus `TMCB_RESPONSE_IN` on the owner. Drill: with both SBCs up, a call whose B-leg INVITE was VIP-sourced on the standby (failback window) completes with ONE carrier INVITE — no `VIP_EGRESS tripwire`, no alternate-PoP re-INVITE.

### 8.13 STIR/SHAKEN Identity handling — Kamailio owns Identity at every egress (2026-09-10)

State: Identity ownership in code since 2026-09-10 and active with signing on or off. Signing (`STIR_SHAKEN_SIGN`) defaults to off in code; production sets it on (owner record). Own-crypto inbound verify (`STIR_SHAKEN_VERIFY`) is built and dark.

Rules that must not be broken:

- Every off-platform egress removes all FreeSWITCH `Identity` headers before composing its own set. Why: mod_sofia emits the A-leg Identity twice on a bridged B-leg.
- The inbound chain is re-emitted once, in order, byte for byte, from `X-In-Identity`. Never rewrite an upstream PASSporT.
- Every number in a PASSporT we sign goes through `route[STIR_TN_CANON]`. Never sign an empty or non-NANP claim.
- A `div` is signed only on a pass-through retarget. A masked forward re-originates at A (`STIR_MASKED_REORIG`, default on). Why: a `div` whose orig differs from the base orig can never verify.
- Signing fails open. Any failure relays the call unsigned; never claim "100% signed".
- In `route[TO_CARRIER]` the STIR strips and appends stay after `msg_apply_changes()` and `record_route_preset()`.

Full reference: `docker/kamailio/docs/STIR.md` §8.13 (call type → attestation → Identity set → `eff` table, the five invariants, RFC map).

### 8.14 STIR outcome hand-back — `X-Stir-Outcome` (Kamailio → FreeSWITCH, replies only)

State: in code since PR #122 (2026-09).

Rules that must not be broken:

- The header name and format are a contract with the CDR ingest (`cdrs.stir_outcome` / `stir_eff_actual`). Do not change them:
  `X-Stir-Outcome: eff=<div|A|B|C|base-only|unsigned>;mode=<…>;identities=<n>;base=<n>;div=<0|1>;stripped=<n>`
- It is appended only on non-100 replies from the carrier or PBX, from the transaction AVP `$avp(stir_outcome)`. The guard is `defined $avp(stir_outcome) && $rs != "100" && $var(reply_internal) == 0`; each part is load-bearing.
- It is stripped from **every** received reply in the core `reply_route`, and from requests at every ingress. Why: a forged copy would land in the CDR, and FreeSWITCH would re-emit the value toward the originating carrier.
- FreeSWITCH keeps the last non-empty outcome across failover attempts. Locally generated finals (tm 408, `failure_route` replies) carry no hand-back.
- Deploy order when a new FreeSWITCH → Kamailio header is added (the `X-From-Name` case): both SBCs of a zone first, media VMs second. Why: the Lua takes effect on `git pull`, and an older SBC would forward the header to the carrier.

Full reference: `docker/kamailio/docs/STIR.md` §8.14 (where it is composed, why an AVP, strip sites, blind spots, the `RCF_FROM_PASSTHROUGH` enable order).

### 8.15 Verizon mode — SIP Gateway (2-Way) + ATF-IP over self-built IPsec (`VERIZON_*`, default off)

State: **dark.** In code since 2026-10-30 (options 2026-11-02); compiled out unless the `VERIZON_*` variables are set. Gateways built, no tunnels, no traffic. Proved on a docker harness only.

Rules that must not be broken:

- Off must render byte-identical. Every Verizon line, comments included, lives inside `#!ifdef VERIZON_MODE`; a changed line keeps the old one in `#!else`. The entrypoint removes the blocks from the render (`vz_strip_blocks`).
- A Verizon-bound INVITE must arrive on the signaling VIP; otherwise `503 Verizon Trunk Requires Signaling VIP`. Why: Verizon's replies land on the active SBC only.
- The mode needs dedicated signaling-VIP mode and the peer reply hand-off; the entrypoint forces it off otherwise.
- `VERIZON_SIP_IP` is advertise-only and is the only address Verizon may see; `VERIZON_VIP` is the bound one.
- `VERIZON_SIP_NETS` must list every Verizon signaling source, OPTIONS monitors included.
- Set every `VERIZON_*` variable on both SBCs of a zone, standby first.

Full reference: `docker/kamailio/docs/VERIZON.md` §8.15 (addresses per zone, env, the 13 plan items and their code sites, transport, refresher and number-format options, lab proof, what is still unverified).

## 9. How to Modify

### Adding a New Carrier IP / Trunk Config

**Runtime path (no redeploy).** Managed in TED; the table is `carrier_trunks`.

| Need | Row | Effect |
|---|---|---|
| A new origination source | `direction` `inbound` or `both`, `source_ip`, `carrier`, `pop`, `cps_limit`, `enabled` | `route[CARRIER_TRUST]` admits it on the next INVITE (§4.6.1). |
| A new termination trunk | `direction` `outbound` or `both`, `traffic_class`, priorities | FreeSWITCH adds it to the attempt list within 60 s and Kamailio validates its `X-Carrier-IP` (§4.3 Step 1a). |

- Use the runtime path for trials and emergency adds.
- Promote an origination carrier to a static define once it is permanent or needs carrier-grade CPS: the DB path sits behind pike at 50 requests/s per IP.
- A runtime termination trunk has no dispatcher probe, so no pinhole keepalive and no probe-based health.

**Static path.** Every static carrier IP is env-driven with the production value as the default (§6).

1. Add a `#!define` with a `__PLACEHOLDER__` in the Global Parameters section of `kamailio.cfg`, and the default + `sed` line in `entrypoint.sh` (follow `BANDWIDTH_TC*` / `SINCH_*`). Add the variable to `docker-compose.sbc.yml`.
   ```
   #!define BANDWIDTH_TCx_NEW "__BANDWIDTH_TCx_NEW__"
   ```
2. Trust. Bandwidth IPs inside `67.231.0.0/16` / `216.82.224.0/19` are already covered. Any other IP needs:
   - a `$si ==` arm in the flag-5 block **and** in the carrier-ingress INVITE condition (they are parallel; keep them in sync);
   - an `X-Inbound-Carrier` / `X-Inbound-PoP` arm;
   - for a non-Bandwidth carrier, an `X-Inbound-TC` arm.
3. Add a dispatcher group in `dispatcher.list` for keepalive (next free group: 14):
   ```
   14 sip:1.2.3.4:5060 0 0 weight=100;duid=carrier-pop
   ```
   - If it should be reported: add the group to `CARRIER_SETIDS` and a `DUID_NAMES` entry in `docker/carrier-monitor/carrier_monitor.py`, and the group and duid to the `carrier_trunk_health` view (a postgres migration).
   - Add an alias in `docker/homer/scripts/ip-alias.lua`, mirrored byte for byte in `docker/api/src/routers/homer_pcap.py` `HEP_IP_ALIASES` (a test enforces it).
4. Termination through the legacy `X-Carrier` enum only: add the case in `route[TO_CARRIER]` Step 1 and the in-trunk pair in `failure_route[CARRIER_FAILURE]`. Table-driven termination needs neither.
5. Recreate the container (standby SBC first).

### Adding a New Route

1. Define `route[MY_ROUTE] { … }`.
2. Call it from the INVITE decision tree in `request_route` or from `route[WITHINDIALOG]`.
3. If it handles initial INVITEs, decide whether it needs `dlg_manage()`, `$dlg_var(fs_port)` and a Record-Route.
4. If it sends to FreeSWITCH, strip `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels`, `X-SBC-ID` first (§4.6).
5. If it sends off-platform, hide the topology (Contact, SDP, internal headers) and own the Identity header (§8.13).
6. Add it to the request-path and route tables at the top of this guide.

### Changing Rate Limits

| Limit | Where | Current value |
|---|---|---|
| Requests per second per untrusted IP | `#!define PIKE_THRESHOLD` | 50 |
| pike node lifetime (`remove_latency`) | `#!define PIKE_TIMEOUT` | 300 s |
| Blocklist entry lifetime | `blocked` htable `autoexpire` (a literal in the modparam) | 300 s |
| OPTIONS flood | `#!define OPTIONS_FLOOD_THRESHOLD`, counted in `ipcalls` (60 s) | 20 per 60 s |
| INVITE flood | literal in `route[SCANNER_DETECT]` | 30 per 60 s |
| Malformed SIP | literal in `request_route` | more than 10 per 24 h |
| Static-carrier CPS | env `BW_CPS_LIMIT` | 100 |
| DB-carrier CPS | `carrier_trunks.cps_limit` | per row |
| Customer trunk CPS | `sip_trunks.cps_limit` | per trunk |

`#!define HTABLE_AUTOEXPIRE` and `#!define SCANNER_THRESHOLD` exist in `kamailio.cfg` but nothing reads them. Changing them has no effect.

### Adding a FreeSWITCH Instance

**The zone's standby (FS-2).** Set `FREESWITCH_IP_2=<FS-2 VPC IP>` in both zone SBCs' `.env`, then recreate Kamailio (standby SBC first, with the container's own compose files). The entrypoint renders FS-1 priority 10 / FS-2 priority 5 and compiles in the `FS_HA_PAIR` blocks, including the `;fsn=` marker. Procedure: `docs/FS_MEDIA_HA_RUNBOOK.md`.

**A further instance.** Add a group-1 line with a lower priority than the existing ones:

```
1 sip:NEW_FS_IP:5080 0 <priority below 5> weight=100;maxload=2000;duid=fs-extra
```

- Alg 8 makes it a third-in-line standby, not a load-shared peer.
- Splitting load would need another algorithm (weight 9 or call-load 10) and a review of the `;fsn=` marker and the `fshealth` keys, which assume the FS-1/FS-2 pair.

### Docker Compose Configuration

File: `docker-compose.sbc.yml`, service `kamailio`.

- `network_mode: host`: Kamailio binds the VM's interfaces directly.
- `cap_add: NET_ADMIN`: needed for the loopback VIPs and the Verizon MTU routes.
- `kamailio.cfg` and `dispatcher.list` are mounted read-only as templates.
- The `kamailio_ctl` volume shares the control socket with the `carrier-monitor` sidecar.
- Limits: 4 CPU / 2 GB (reservation 2 CPU / 512 MB); file descriptors 65536; `restart: unless-stopped`.
- **Never use `--remove-orphans`** with an overlay set: name the `kamailio` service on `up -d`.

### Tuning for Scale

| Setting | Value |
|---|---|
| `children` | 16 UDP workers per UDP listen socket |
| `tcp_children` | 8 |
| `tcp_max_connections` | 4096 |
| `tcp_connection_lifetime` | 300 s |
| Shared / private memory | 512 MB (`-M 512`) / 16 MB per process (`-m 16`) |
| tm `fr_timer` / `fr_inv_timer` | 30 s / 120 s |
| dialog `default_timeout` | 7200 s. A bound for ghost entries, not a maximum call length: the timer re-arms on every in-dialog request (§8.11). |
| dialog `db_mode` | 0: no persistence, no replication between SBCs |

For more capacity raise `children`, shared memory and the file descriptor limit. Each extra UDP listen socket (the signaling VIP, the Verizon VIP) forks another `children` workers.

## Known issues

Found while checking this guide against the code (2026-12). None is fixed here.

| Where | What | Effect |
|---|---|---|
| `kamailio.cfg`, `X-PBX-Dest` branch of `request_route` | The From/PAI `subst()` and the SDP `subst_body()` match the literal `10\.142\.` (East VPC range), not `INTERNAL_SUBNET`. | In West and Central a `10.138.x` / `10.128.x` address in those fields would not be rewritten on the trunk-delivery leg. Whether FreeSWITCH ever puts one there is not verified. |
| `kamailio.cfg` | `#!define SCANNER_THRESHOLD`, `#!define HTABLE_AUTOEXPIRE` and the `failedauth` htable are never used. | None; misleading when tuning. |
| `.env.sbc.example` | The comment on `EXTERNAL_SIP_IP` says "This SBC's public IP". | In production it is the zone's NLB VIP. It also omits most optional variables (`SBC_SIGNALING_VIP`, `SBC_PEER_INTERNAL_IP`, `FREESWITCH_IP_2`, …). |
| `dispatcher.list` groups 2 and 3 | Fixed IPs and duids `bw-dallas-primary` / `bw-la-secondary`. | In West, where LA is the primary PoP, the duid names do not match the zone's order. Names only. |
| Harness suites `kamcheck/test_422.py`, `test_u1.py`, `test_vzopts.py` | Named as verification in §4.8 and `docker/kamailio/docs/VERIZON.md` but not in the repo. | Those results cannot be re-run from this repo. |

## History

Dated record of changes. The reference sections above describe the current state.

| Date | Change |
|---|---|
| 2026-04-29/30 | Multi-VM bring-up: manual topology hiding replaces topoh, Via left alone, Contact / `msg_apply_changes()` / Record-Route order fixed (§8.1 to §8.4, §8.8). |
| 2026-07-30 → 08-26 | NLB health checks never passed (no `:8080` bind on the VIP); zones rode NLB fail-open unnoticed. Fixed by binding `:8080` on the VIPs (§3.4). |
| 2026-08-03 → 08-21 | `r2` dropped from the Record-Route presets (commit 34a7f70): FreeSWITCH-side BYEs hairpinned over loopback with a duplicate Via (§8.7, §8.10 history). |
| 2026-08-24 | Stateless carrier-side in-dialog dispatch live in all zones (PR #65, §8.10). |
| 2026-08-26/27 | Active/standby SBC pair live in all zones; signaling VIP (`SBC_SIGNALING_VIP`). The NLB VIP is now added to loopback by the entrypoint; before, it was a manual step that did not survive a reboot or a clone. |
| 2026-08-31 | FreeSWITCH active/standby (`FREESWITCH_IP_2`, alg 8, `;fsn=`) live in all zones. |
| 2026-09-01/02 | Sinch origination trunk groups answer `500` + `Contact: <sip:ANONYMOUS@…>` to every OPTIONS, from the SBC public IPs and from the VIP alike (Granite's other telephony platform sees the same). `500` added to `ds_ping_reply_codes`; groups 6/7 probes VIP-sourced. The standby then read 6/7 Inactive permanently, with one `dispatcher:dst-down` per boot per duid, until the peer hand-off. Migration 45's passive health stays as a safety net behind the probe. |
| 2026-09-10 | Kamailio owns the Identity header at every egress (§8.13). The `drop` of 100 Trying in `reply_route` removed. `X-Stir-Outcome` hand-back (§8.14). |
| 2026-09-24 | Session-timer normalisation limited to carrier replies (§8.6). |
| 2026-10 | Sinch table-driven termination and 8YY fail-closed (§4.3); toll-free ingress enforcement and `TF_TEST_TNS` (§4.6.2); redundant Sinch termination groups 11/12; `VIP_EGRESS` limited to Bandwidth destinations (§5). |
| 2026-10-15 → 10-23 | SBCs recreated without `docker-compose.stir-key.yml`: signing failed open, calls left unsigned. Fixed by recreating with the overlay. |
| 2026-10-30 | `route[REPLY_SRC]` (§8.12). Verizon mode merged, dark (§8.15). |
| 2026-11 | 422 retry fixed (§4.8). Trunk identity headers stripped at every ingress (§4.6). `VERIZON_TRANSPORT`, `VERIZON_REFRESHER`, `VERIZON_NUMBER_FORMAT` (2026-11-02). |
