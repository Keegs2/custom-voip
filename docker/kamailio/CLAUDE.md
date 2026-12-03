# Kamailio SBC - Implementation Reference

## 1. Component Role

Kamailio acts as the Session Border Controller (SBC) for the RCF-V1 voice platform. It is the single entry/exit point for all SIP signaling between the public internet and FreeSWITCH. It performs:

- **Topology hiding**: Strips internal IPs (Docker, GCE VPC, loopback) from all outbound SIP headers and SDP bodies, presenting only the public IP to Bandwidth (the carrier).
- **Rate limiting and attack prevention**: Pike module + htable-based IP blocking, scanner detection, OPTIONS flood protection. Trusted sources (Bandwidth, FreeSWITCH) bypass all rate limiting.
- **Load balancing**: Dispatcher module distributes inbound calls across FreeSWITCH instances (currently one, horizontally scalable).
- **NAT keepalive**: Dispatcher sends OPTIONS probes every 5 seconds to Bandwidth IPs, keeping the GCE UDP NAT pinhole open (GCE has a 30-second UDP idle timeout).
- **SIP trunk IP authentication**: Queries PostgreSQL to authenticate customer PBX source IPs against the `trunk_auth_ips` table, with per-trunk CPS rate limiting.
- **Session timer management**: Adds RFC 4028 headers (Session-Expires, Min-SE) on outbound INVITEs and normalizes carrier replies so FreeSWITCH always sees a value it will honor.
- **HEP capture**: Sends all SIP messages to Homer via HEP3 for troubleshooting (capture ID from `HEP_CAPTURE_ID`, default 100). Exactly-once model: `sip_trace()` in request_route (received request) + `setflag(22)` transaction tracing (forwarded branches, received replies, relayed/local replies via tm callbacks; sl replies via SL callback). reply_route traces ONLY transaction-less (statelessly forwarded) replies — an unconditional `sip_trace()` there duplicates every received reply.
- **Carrier failover**: Multi-IP, multi-trunk failover (500/503/408/480/404). Each Bandwidth trunk config (TC1/TC2/TC4) has two IPs; on failure Kamailio fails over within the trunk (flag 8, one retry), then cross-trunk to TC4 Dallas as a last resort (flag 9 guards against loops). See route[CARRIER_FAILURE].

Kamailio does NOT handle media. RTP flows directly between Bandwidth and FreeSWITCH. There is no RTPEngine or RTPProxy.

## 2. Docker Image Build

**File**: `Dockerfile`

Base image: `debian:bookworm-slim`. Installs Kamailio 5.8.x from official repos with these module packages:

| Package | Purpose |
|---|---|
| kamailio | Core |
| kamailio-tls-modules | TLS support (optional, ifdef WITH_TLS) |
| kamailio-redis-modules | Distributed rate limiting (installed, not currently used) |
| kamailio-json-modules | JSON handling |
| kamailio-utils-modules | pike, htable |
| kamailio-extra-modules | uac, dialog |
| kamailio-presence-modules | SUBSCRIBE handling |
| kamailio-xml-modules | XML operations |
| kamailio-postgres-modules | PostgreSQL for trunk IP auth (sqlops) |
| kamailio-outbound-modules | NAT |
| kamailio-websocket-modules | Future WebRTC |

Key build steps:
1. Config files are copied as `.tmpl` templates: `kamailio.cfg` -> `kamailio.cfg.tmpl`, `dispatcher.list` -> `dispatcher.list.tmpl`
2. Self-signed TLS cert generated at build time (dev only)
3. Runs as `kamailio` user (non-root)
4. Healthcheck: `kamcmd core.uptime` every 30s
5. CMD args: `-DD` (no daemonize, dump core), `-E` (stderr logging), `-M 512` (512MB shared memory), `-m 16` (16MB pkg memory)

## 3. Entrypoint Templating System

**File**: `entrypoint.sh`

Kamailio's `#!substdef` and `modparam` do not support environment variables. The entrypoint solves this by performing sed-based placeholder replacement at container startup, before Kamailio starts.

**Required environment variables** (container fails to start without these):
| Placeholder | Env Var | Purpose |
|---|---|---|
| `__ADVERTISE_IP__` | `EXTERNAL_SIP_IP` | Public IP / NLB VIP advertised in SIP headers (listen advertise, Contact, From domain, outer Record-Route). NOT used for SDP — see FS_PUBLIC_IP. |
| `__FS_IP__` | `FREESWITCH_IP` | FreeSWITCH IP for dispatcher and direct routing |

**Optional environment variables** (have defaults):
| Placeholder | Env Var | Default | Purpose |
|---|---|---|---|
| `__SBC_INTERNAL_IP__` | `SBC_INTERNAL_IP` | 127.0.0.1 | This SBC's own VPC IP. Used for: (a) the FS-facing `listen` socket, (b) `alias=` so loose_route() recognizes the inner RR as local, (c) the **inner Record-Route** (bypasses the NLB so in-dialog ACK/BYE reach THIS specific SBC). |
| `__FS_PUBLIC_IP__` | `FS_PUBLIC_IP` | `$EXTERNAL_SIP_IP` | FreeSWITCH VM's OWN public IP, used in SDP body rewrites. Different from ADVERTISE_IP because RTP goes directly to/from FS, NOT through the NLB (which only forwards SIP on 5060). Falls back to EXTERNAL_SIP_IP when no NLB is used. |
| `__HEP_CAPTURE_ID__` | `HEP_CAPTURE_ID` | 100 | HEP capture ID for siptrace (Homer ladder identification). |
| `__SBC_ID__` | `SBC_ID` | east-sbc-1 | Per-SBC identifier, appended as the `X-SBC-ID` header so Homer/logs show which SBC handled the leg. |
| `__DB_HOST__` | `DB_HOST` | 127.0.0.1 | PostgreSQL host for trunk auth |
| `__DB_PORT__` | `DB_PORT` | 5432 (compose override: 6432 via PgBouncer) | PostgreSQL port |
| `__DB_USER__` | `DB_USER` | freeswitch | Database user |
| `__DB_PASS__` | `DB_PASS` | (required, no default) | Database password. The entrypoint refuses to start without it. |
| `__FS_IP_2__` | `FREESWITCH_IP_2` | `$FREESWITCH_IP` | Optional second media server recognised as FreeSWITCH by `route[IS_FS_SOURCE]` (trust only; dispatcher unchanged). |
| `__HOMER_IP__` | `HOMER_IP` | 127.0.0.1 | Homer SIP capture server |
| `__BANDWIDTH_PRIMARY_IP__` | `BANDWIDTH_PRIMARY_IP` | 67.231.2.12 | This zone's NEAREST Bandwidth PoP (BANDWIDTH_IP_1, `X-Carrier=primary`). East=Dallas, West=LA. |
| `__BANDWIDTH_SECONDARY_IP__` | `BANDWIDTH_SECONDARY_IP` | 216.82.238.134 | This zone's SECONDARY Bandwidth PoP (BANDWIDTH_IP_2, `X-Carrier=secondary`). East=LA, West=Dallas. |
| `__INTERNAL_SUBNET__` | `INTERNAL_SUBNET` | 10.142.0.0/20 | This zone's trusted VPC subnet (GCE_INTERNAL_NETWORK). East=10.142.0.0/20, West=10.138.0.0/20. |
| `__MEDIA_SUBNET__` | `MEDIA_SUBNET` | 192.168.10.0/24 | This zone's trusted FreeSWITCH media subnet (VOIP_SUBNET). East=192.168.10.0/24, West=192.168.20.0/24. |
| `__TESTING_IP__` | `TESTING_IP` | 255.255.255.255 (= disabled) | Trusted SIPp test source. Default can never match a real unicast source — leave unset in production. |
| `__BW_CPS_LIMIT__` | `BW_CPS_LIMIT` | 100 | Per-Bandwidth-IP inbound CPS flood backstop (`bw_cps` htable). |
| `__BANDWIDTH_TC1_NY__` | `BANDWIDTH_TC1_NY` | 67.231.9.142 | TC1 New York PoP. Templated into kamailio.cfg AND dispatcher.list (group 4). |
| `__BANDWIDTH_TC1_ATL__` | `BANDWIDTH_TC1_ATL` | 67.231.13.185 | TC1 Atlanta PoP. Templated into kamailio.cfg AND dispatcher.list (group 4). |
| `__BANDWIDTH_TC2_DAL__` | `BANDWIDTH_TC2_DAL` | 67.231.1.188 | TC2 Dallas PoP. Templated into kamailio.cfg AND dispatcher.list (group 5). |
| `__BANDWIDTH_TC2_LA__` | `BANDWIDTH_TC2_LA` | 67.231.4.138 | TC2 Los Angeles PoP. Templated into kamailio.cfg AND dispatcher.list (group 5). |

**Dual listen sockets:** the entrypoint templates a carrier-facing listen on
`ADVERTISE_IP:5060` (NLB VIP, advertised as itself) AND an FS-facing listen on
`SBC_INTERNAL_IP:5060` (this SBC's VPC IP, advertised as ADVERTISE_IP). Both UDP
and TCP. A loopback listen on 127.0.0.1:5060 is added for `kamcmd`/health checks.

**Flow**: `cp .tmpl -> .cfg` then `sed -i` replaces all `__PLACEHOLDER__` strings,
then the NLB VIP is added to loopback (see below), then `exec /usr/sbin/kamailio "$@"`
starts Kamailio with the CMD args.

**NLB VIP on loopback (self-healing, GCP passthrough-NLB requirement):** After
templating, the entrypoint adds `EXTERNAL_SIP_IP` (the NLB VIP / `ADVERTISE_IP`) to
the host loopback via `ip addr add EXTERNAL_SIP_IP/32 dev lo`. This is required
because GCP external passthrough Network Load Balancers deliver packets with the
destination still set to the VIP — the VM kernel only accepts them (and Kamailio
can only bind `listen=udp:ADVERTISE_IP:5060`) if the VIP is a local address.

- **Replaces the old manual step.** This used to be done by hand on each SBC VM and
  was NOT persisted (not in git, not in any systemd unit, not in instance metadata),
  so East SBCs lost the VIP on reboot and freshly-cloned West SBCs never had it.
  Doing it in the entrypoint makes the VIP **survive reboot and re-clone** with no
  manual step.
- **Idempotent.** The block skips the add if the VIP is already on an interface
  (`ip addr show | grep -q`). With host networking the loopback state persists
  across container restarts, so a restart logs `NLB VIP <ip> already on interface`.
- **Requires `NET_ADMIN`** (added to the `kamailio` service in
  `docker-compose.sbc.yml`) **and a root entrypoint.** The Dockerfile now sets
  `USER root` so the entrypoint can run `ip addr`; Kamailio then drops privileges
  to the kamailio user/group via the `-u kamailio -g kamailio` CMD flags, so the
  SIP worker processes remain unprivileged (same runtime user as before). This
  mirrors how `docker/freeswitch/entrypoint.sh` handles its hairpin-NAT loopback add.
- **Verify after pull+restart:** `docker logs voip-kamailio` shows
  `Adding <VIP>/32 to loopback` (first run / fresh clone) or
  `NLB VIP <VIP> already on interface` (restart), and `ip -br addr show lo` lists
  the VIP. See also Gotcha 8.7 (GCE hairpin NAT uses the same loopback VIP).

## 4. Routing Logic Walkthrough

### 4.1 request_route (Main Entry Point)

Every SIP request enters here. Processing order:

1. **Logging + HEP trace**: Log method/from/to, set flag 22, call `sip_trace()`.
2. **Max-Forwards check**: Reject with 483 if exceeded.
3. **Trust classification (flag 5)**:
   - Bandwidth IPs (67.231.0.0/16, 216.82.224.0/19) -> trusted
   - Internal networks: Docker `172.28.0.0/16`, loopback `127.0.0.0/8`,
     `GCE_INTERNAL_NETWORK` `10.142.0.0/20`, and `VOIP_SUBNET` `192.168.10.0/24`
     (the FS media subnet) -> trusted
   - Everything else -> untrusted
   - **Per-zone (env-driven):** `GCE_INTERNAL_NETWORK` and `VOIP_SUBNET` are now
     templated from `INTERNAL_SUBNET` (default 10.142.0.0/20) and `MEDIA_SUBNET`
     (default 192.168.10.0/24). A new zone sets these in its `.env`
     (West: `INTERNAL_SUBNET=10.138.0.0/20`, `MEDIA_SUBNET=192.168.20.0/24`).
     They flow into every `is_in_subnet` internal-source check throughout the
     routing script. Per-zone self-containment: each SBC trusts ONLY its OWN
     VPC + media subnet — no SBC needs to trust another zone's internal sources
     (the services VM is within the zone's own INTERNAL_SUBNET).
4. **IP blocklist check**: Untrusted sources checked against `blocked` htable. Blocked IPs are silently dropped (no response).
5. **Sanity check**: Malformed SIP from untrusted sources increments `ipreputation`; >10 violations = blocked.
6. **Rate limiting (untrusted only)**: Pike module, 50 req/sec/IP. Exceeded = blocked + 503.
7. **Scanner detection (untrusted only)**: route[SCANNER_DETECT] tracks INVITE floods (>30/min = block).
8. **CANCEL**: Forwarded via `t_check_trans()` + RELAY.
9. **Retransmission**: `t_precheck_trans()` + `t_check_trans()` absorb retransmits.
10. **In-dialog (has to-tag)**: Routed via route[WITHINDIALOG].
11. **Record-Route (DOUBLE)**: `enable_double_rr=1` is set, and both legs use
    `record_route_preset()` with TWO URIs (outer = NLB VIP / ADVERTISE_IP, inner =
    SBC_INTERNAL_IP). For the A-leg (Bandwidth->FS) this is added in request_route
    with REVERSED argument order so the outer/inner roles end up correct for the
    direction. Skipped for plain FS->carrier traffic here because TO_CARRIER adds
    its own `record_route_preset()` AFTER `msg_apply_changes()`. See section 8.7.
12. **REGISTER**: Rejected with 403 (Bandwidth uses IP auth, no registration).
13. **OPTIONS**: Responds 200 OK. Tracks floods from untrusted sources.
14. **INVITE routing** (source-based decision tree):
    - **From Bandwidth** -> Dedup check (htable `bw_dedup`, 3s TTL) -> NAT detect -> Dispatch to FreeSWITCH port 5080
    - **From FreeSWITCH itself** (`route[IS_FS_SOURCE]`: source address == `FREESWITCH_IP` / `FREESWITCH_IP_2` AND, over UDP, source port 5090 or 5080 — NOT "internal subnet + User-Agent"; decided once as `$var(from_fs)` and reused for the Record-Route skip):
      - If `X-PBX-Dest` header present -> **Trunk inbound delivery**: Route to customer PBX IP, fix headers/SDP, record_route, relay
      - Otherwise -> **Outbound call**: route[TO_CARRIER]
    - **From the media host's address but not a FreeSWITCH SIP port** (e.g. a datagram emitted by a co-located TURN relay) -> 403
    - **From another internal source** (e.g., SIPp on the compose network) -> Treat as test inbound, dispatch to FS
    - **Unknown source** -> route[TRUNK_AUTH] for IP-based trunk authentication. If auth fails, 403.

### 4.2 route[WITHINDIALOG]

Handles BYE, re-INVITE, ACK, UPDATE, etc. for established calls.

**When `loose_route()` fails** (no Route headers):

- **ACK for 2xx** (normal case per RFC 3261 Section 17.1.1.3 - ACK for 2xx is a separate transaction):
  - From FS -> Topology-hide Contact, forward to carrier. R-URI already points to Bandwidth's Contact address.
  - From Bandwidth -> Forward to FS using `$dlg_var(fs_port)` to select correct FS profile (5080 for inbound calls, 5090 for outbound calls). Rewrites R-URI to strip Record-Route params.
- **BYE/CANCEL/UPDATE/etc without Route**:
  - Same source-based logic as ACK. From FS -> carrier, from Bandwidth -> FS.
  - Uses `$dlg_var(fs_port)` for correct FS profile targeting.

**When `loose_route()` succeeds** (Route headers present):

1. Re-INVITEs from external sources get NAT detection. Re-INVITEs from FS do NOT (would corrupt Contact).
2. All in-dialog requests from FS get topology hiding: Contact replaced with Kamailio's address, SDP scrubbed.
3. **Self-loop detection**: If R-URI points to Kamailio after loose_route(), redirect to the correct destination (FS or Bandwidth) based on source.
4. Forward via route[RELAY].

**Critical design: `$dlg_var(fs_port)`**

Dialog variable set during initial INVITE routing:
- `5080` = FS internal profile (inbound calls from Bandwidth, trunk auth calls)
- `5090` = FS external profile (outbound calls from FS to Bandwidth)

This is read by WITHINDIALOG to route in-dialog requests to the correct FS SIP profile.

### 4.3 route[TO_CARRIER] (Outbound: FS -> Bandwidth)

9-step process for outbound call setup:

1. **Carrier selection**: Read `X-Carrier` header from FreeSWITCH and map it to one
   of the Bandwidth trunk-config IPs. There are **eight** hardcoded carrier IPs
   across three live trunk configs (TC3/E911 IPs are trust-only, not routed):
   - `primary` / `tc4` -> this zone's PRIMARY PoP (`BANDWIDTH_IP_1` = `BANDWIDTH_PRIMARY_IP`). East=Dallas `67.231.2.12`, West=LA `216.82.238.134`.
   - `secondary` -> this zone's SECONDARY PoP (`BANDWIDTH_IP_2` = `BANDWIDTH_SECONDARY_IP`). East=LA `216.82.238.134`, West=Dallas `67.231.2.12`.
   - `tc1` -> TC1 New York `67.231.9.142` (`BANDWIDTH_TC1_NY`)
   - `tc2` -> TC2 Dallas `67.231.1.188` (`BANDWIDTH_TC2_DAL`)
   - Default / unknown header -> this zone's primary PoP.
   - Remove `X-Carrier` before sending to carrier.
   - **Per-zone (env-driven):** `BANDWIDTH_IP_1`/`BANDWIDTH_IP_2` are now templated
     from `BANDWIDTH_PRIMARY_IP`/`BANDWIDTH_SECONDARY_IP` (default = East Dallas/LA).
     West swaps them so each zone egresses to its nearest PoP first. The fixed-PoP
     carrier IPs (TC1 NY/ATL, TC2 DAL/LA) are ALSO env-driven now —
     `BANDWIDTH_TC1_NY`/`BANDWIDTH_TC1_ATL`/`BANDWIDTH_TC2_DAL`/`BANDWIDTH_TC2_LA`,
     templated into both kamailio.cfg and dispatcher.list with the current
     production IPs as defaults. The full TC1/TC2 second IPs (ATL, LA) are
     used only in failover, below.

2. **From/To domain rewrite**: `$fd` = public IP, `$td` = carrier IP.

3. **Header cleanup**: Remove ALL FS-specific headers:
   - P-Asserted-Identity, User-Agent, X-FS-Support, Content-Disposition, Privacy, Supported, Allow-Events, Allow, Contact, Remote-Party-ID, Session-Expires, Min-SE
   - Add clean Contact with Kamailio's address BEFORE `msg_apply_changes()`.

4. **`msg_apply_changes()` + DOUBLE `record_route_preset()`**: Rebuild message
   buffer, then add the two Record-Route headers via
   `record_route_preset("ADVERTISE_IP:5060;lr", "SBC_INTERNAL_IP:5060;lr")` (outer
   = NLB VIP, inner = this SBC's VPC IP). Order is critical -- record_route before
   msg_apply_changes breaks header cleanup. The inner RR ensures Bandwidth's
   in-dialog ACK/BYE comes back to THIS specific SBC (bypassing NLB load-balancing
   to a stateless SBC). See section 8.7.

5. **Via handling**: Intentionally NO Via manipulation. FS's Via is preserved. Removing it causes SIP corruption (orphaned `;received=`/`;rport=` params merge with next header). Two Vias is valid per RFC 3261.

6. **P-Asserted-Identity**: Built from `X-Original-CID` header (RCF caller ID passthrough) or falls back to From user.

7. **Clean outbound headers added**:
   - P-Asserted-Identity, User-Agent: VoicePlatform-SBC/1.0, Allow, Supported: timer,replaces
   - Session-Expires: 1800;refresher=uac, Min-SE: 90 (RFC 4028)

8. **SDP scrubbing**: Replace 172.28.x.x, 10.x.x.x, 127.x.x.x in the SDP body with
   **FS_PUBLIC_IP** (the FS VM's own public IP, where RTP actually flows), NOT
   ADVERTISE_IP. The Contact/headers use ADVERTISE_IP (NLB VIP for SIP); only the
   SDP `c=`/media addressing uses FS_PUBLIC_IP because RTP bypasses the NLB.

9. **Relay with callbacks**: `t_on_branch(TO_CARRIER_BRANCH)`, `t_on_failure(CARRIER_FAILURE)`, `t_on_reply(REPLY_HANDLER)`.

### 4.4 route[RELAY]

Generic relay for non-carrier traffic (inbound Bandwidth->FS path, in-dialog requests). Sets `t_on_branch(BRANCH_FAILURE)` and `t_on_reply(REPLY_HANDLER)` for INVITEs.

### 4.5 route[DISPATCH]

Selects a FreeSWITCH instance from dispatcher group 1 using round-robin (algorithm 4). Sets `t_on_failure(DISPATCH_FAILURE)` for failover to next FS instance.

### 4.6 route[TRUNK_AUTH]

IP-based SIP trunk authentication for customer PBXs:

1. SQL query joins `trunk_auth_ips` -> `sip_trunks` -> `customers` to find trunk by source IP.
2. Verifies trunk is enabled.
3. Enforces per-trunk CPS rate limiting via `trunk_cps` htable.
4. Appends `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels` headers for FreeSWITCH.
5. Dispatches to FreeSWITCH on port 5080 (same path as carrier inbound).
6. If no trunk matches, returns (does not exit), and caller sends 403.

### 4.7 route[NAT_DETECT]

Called ONLY for inbound traffic from Bandwidth and re-INVITEs from external sources. NEVER called for FS-originated traffic (would corrupt Contact).

- `force_rport()`: Use actual source port instead of Via sent-by.
- `nat_uac_test("19")`: Check for private IPs in Contact/Via.
- `fix_nated_contact()`: Rewrite Contact to use source IP.

### 4.8 Failure Routes

**CARRIER_FAILURE**: Handles outbound carrier failures. Two-tier failover:
- 422 (Session Interval Too Small): Retry with Session-Expires: 3600, Min-SE: 900.
- 500/503/408/480/404, **flag 8 not yet set** -> in-trunk failover to the OTHER IP
  of the same Bandwidth trunk config, then set flag 8 (one in-trunk retry):
  - TC4: Dallas (`BANDWIDTH_IP_1`) <-> LA (`BANDWIDTH_IP_2`)
  - TC1: NY <-> Atlanta
  - TC2: Dallas <-> LA
  - Unknown `$rd` -> fall back to TC4 Dallas.
- 500/503/408/480/404, **flag 8 set, flag 9 not set, not already on TC4** ->
  cross-trunk failover to TC4 Dallas as the final fallback, then set flag 9
  (prevents infinite cross-trunk loops).

**DISPATCH_FAILURE**: Handles FS failures.
- 500/503/408: Try next FS via `ds_next_dst()`, mark failed destination as probing.

**TRUNK_DELIVERY_FAILURE**: Handles customer PBX delivery failures. Returns 503.

### 4.9 reply_route and onreply_route[REPLY_HANDLER]

**reply_route** (global): Traces ONLY stateless (transaction-less) replies to Homer via `if (!t_check_trans()) sip_trace();` — transaction-matched replies are already traced once by the siptrace tm callbacks armed in request_route (an unconditional `sip_trace()` here produced the historical node-100 duplicate rows). Side effect: 200s to dispatcher's own OPTIONS keepalives are no longer traced (noise reduction). Does NOT call `fix_nated_contact()` (FS already uses correct public IPs). Drops late 100 Trying.

**REPLY_HANDLER** (per-transaction): Fires for 1xx and 2xx replies.
- **183 SDP is PASSED THROUGH** (not stripped). Carrier 183 Session Progress with
  SDP flows to FS intact for PSTN early media / network ringback. (An earlier
  approach stripped the 183 body; that comment block in the config is obsolete —
  default media mode handles the cosmetic 183+200 double-SDP without stripping.)
- SDP scrubbing on all replies: private IPs replaced with **FS_PUBLIC_IP** (RTP
  target), not ADVERTISE_IP. Only the SDP body uses FS_PUBLIC_IP; headers keep VIP.
- Contact rewriting on FS-originated replies: Replace FS Contact with Kamailio's address.
- **Session timer normalization — CARRIER REPLIES ONLY** (ported from production's
  2026-09-24 fix): a reply that did not come from FreeSWITCH (`route[IS_FS_SOURCE]` /
  VOIP_SUBNET / docker / loopback) gets Session-Expires below 90 (or unparseable) or
  above 1800 rewritten to `1800;refresher=uac`; 90..1800 keeps the carrier's interval
  (never raised) with `refresher=uac`; `Min-SE: 90` appended if absent.
  **FreeSWITCH's own replies are never rewritten** — rewriting FS's A-leg
  `Session-Expires: 120` to 1800 made the carrier refresh at ~900 s while FS's real
  120 s timer fired (BYE 408 at ~108 s). The A-leg interval is set per call by
  `sofia_session_timeout=1800` in the Lua routers.

### 4.10 route[SCANNER_DETECT]

Tracks INVITE floods per source IP. >30 INVITEs/minute from untrusted source = blocked. Only applies to untrusted sources.

## 5. Dispatcher Configuration

**File**: `dispatcher.list`

Five dispatcher groups:

| Group | Destination(s) | Purpose |
|---|---|---|
| 1 | sip:__FS_IP__:5080 | FreeSWITCH load balancing (used by `ds_select_dst`) |
| 2 | sip:67.231.2.12:5060 | Bandwidth TC4 Dallas keepalive/health monitoring ONLY |
| 3 | sip:216.82.238.134:5060 | Bandwidth TC4 LA keepalive/health monitoring ONLY |
| 4 | sip:67.231.9.142 + sip:67.231.13.185 | Bandwidth TC1 New York + Atlanta keepalive/health ONLY |
| 5 | sip:67.231.1.188 + sip:67.231.4.138 | Bandwidth TC2 Dallas + LA keepalive/health ONLY |

Groups 2-5 are NOT used for call routing (that's route[TO_CARRIER] via $rd/$du).
They exist solely for:
- **NAT keepalive**: OPTIONS every 5s keeps GCE's UDP NAT pinhole open.
- **Health monitoring**: Detects carrier unreachability.

Dispatcher parameters:
- `ds_ping_interval=5`: Probe every 5 seconds (all groups).
- `ds_probing_mode=1`: Probe all destinations continuously, not just inactive.
- `ds_probing_threshold=3`: 3 failures = mark inactive.
- `ds_inactive_threshold=3`: 3 successes = mark active.
- `ds_ping_reply_codes`: Accepts 2xx, 404, 405, 480 as alive.
- Algorithm: Round-robin (4) for FS group. Weight (100) and maxload (2000) attrs configured but not currently used (would need algorithm 9 or 10).

To add a FreeSWITCH instance for horizontal scaling:
```
1 sip:freeswitch-2:5080 0 0 weight=100;maxload=2000;duid=fs-secondary
```

Runtime commands:
- `kamcmd dispatcher.reload` - Reload dispatcher list without restart
- `kamcmd dispatcher.list` - View current dispatcher status

## 6. Key Environment Variables

Set in `.env` file on each SBC VM. Passed via `docker-compose.sbc.yml`.

| Variable | Required | Example | Purpose |
|---|---|---|---|
| `EXTERNAL_SIP_IP` | Yes | 34.24.133.82 | ADVERTISE_IP — the NLB VIP. Used in listen advertise, Contact, From domain, and the OUTER Record-Route. NOT used for SDP. |
| `FREESWITCH_IP` | Yes | 192.168.10.2 | FreeSWITCH's IP (GCE internal VPC/media-subnet IP, not 127.0.0.1, because FS binds to `local_ip_v4`). Dispatcher group 1 target. |
| `SBC_INTERNAL_IP` | No (default 127.0.0.1) | 10.142.0.100 | This SBC's VPC IP. FS-facing listen socket, `alias=`, and the INNER Record-Route (bypasses NLB so in-dialog ACK/BYE reach THIS SBC). |
| `FS_PUBLIC_IP` | No (default `$EXTERNAL_SIP_IP`) | 34.139.119.135 | FS VM's OWN public IP, used in SDP body rewrites (RTP target). Distinct from the NLB VIP. |
| `HEP_CAPTURE_ID` | No (default 100) | 110 | siptrace HEP capture ID (East=100, West=110, Central=120). |
| `SBC_ID` | No (default east-sbc-1) | east-sbc-2 | Per-SBC identifier appended as `X-SBC-ID` header for Homer/log correlation. |
| `DB_HOST` | No | 127.0.0.1 | PostgreSQL host for trunk auth. Default: 127.0.0.1. |
| `DB_PORT` | No | 6432 | PostgreSQL port (compose default 6432 = PgBouncer). Entrypoint default is 5432. |
| `DB_USER` | No | freeswitch | Database user. |
| `DB_PASS` | Yes | (secret) | Database password. No default. |
| `FREESWITCH_IP_2` | No (default `$FREESWITCH_IP`) | 192.168.10.3 | Optional second media server recognised as FreeSWITCH (`route[IS_FS_SOURCE]`). |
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

## 7. SIP Call Flows

### 7.1 Inbound: Bandwidth -> Kamailio -> FreeSWITCH

```
Bandwidth (67.231.2.12)
  |
  | INVITE sip:+18005551234@34.74.71.32:5060
  v
Kamailio (34.74.71.32:5060)
  - Flag 5 set (trusted: Bandwidth IP)
  - Skip rate limiting
  - Bandwidth dedup check (bw_dedup htable, 3s TTL)
  - Per-carrier-IP CPS backstop (bw_cps htable, BW_CPS_LIMIT/s, 503 if exceeded)
  - NAT detect (force_rport, fix_nated_contact)
  - dlg_manage(), $dlg_var(fs_port) = "5080"
  - record_route() (Kamailio stays in signaling path)
  - ds_select_dst("1", "4") -> picks FreeSWITCH from group 1
  |
  | INVITE sip:+18005551234@10.142.0.100:5080
  v
FreeSWITCH (10.142.0.100:5080) - internal profile
  - Processes call (RCF, IVR, etc.)
  - 200 OK flows back through Kamailio
  - REPLY_HANDLER scrubs SDP, rewrites FS Contact to Kamailio address
  - In-dialog BYE/re-INVITE routed via WITHINDIALOG to FS port 5080
```

### 7.2 Outbound: FreeSWITCH -> Kamailio -> Bandwidth

```
FreeSWITCH (10.142.0.100:5090) - external profile
  |
  | INVITE sip:+15551234567@34.74.71.32:5060
  | Headers: X-Carrier: primary, X-Original-CID: +18005559999
  | UA: VoicePlatform/1.0
  v
Kamailio (34.74.71.32:5060)
  - Flag 5 set (trusted: GCE internal network)
  - UA matches "VoicePlatform" -> outbound path
  - NO record_route() yet (deferred for msg_apply_changes)
  - route[TO_CARRIER]:
    1. X-Carrier=primary -> carrier_ip=67.231.2.12 (TC4 Dallas)
    2. $fd=ADVERTISE_IP (NLB VIP), $td=67.231.2.12
    3. Strip all FS headers, add clean Contact (ADVERTISE_IP)
    4. msg_apply_changes(), then DOUBLE record_route_preset(VIP, SBC_INTERNAL_IP)
    5. (Via untouched - two Vias is valid)
    6. PAI from X-Original-CID
    7. Add Supported: timer, Session-Expires: 1800
    8. SDP scrub -> FS_PUBLIC_IP (not VIP; RTP bypasses NLB)
    9. t_relay() with CARRIER_FAILURE failover
  |
  | INVITE sip:+15551234567@67.231.2.12:5060
  | Clean headers, Kamailio identity
  v
Bandwidth (67.231.2.12:5060)
  - 200 OK flows back through Kamailio
  - REPLY_HANDLER normalizes Session-Expires to 1800
  - REPLY_HANDLER rewrites FS Contact to Kamailio address
  - In-dialog BYE/re-INVITE routed via WITHINDIALOG to FS port 5090
```

### 7.3 SIP Trunk: Customer PBX -> Kamailio -> FreeSWITCH

```
Customer PBX (203.0.113.50)
  |
  | INVITE sip:+15551234567@34.74.71.32:5060
  v
Kamailio (34.74.71.32:5060)
  - Source not Bandwidth, not internal -> untrusted
  - Rate limiting + sanity checks
  - route[TRUNK_AUTH]:
    1. SQL: SELECT from trunk_auth_ips WHERE ip_address='203.0.113.50'
    2. Verify trunk enabled
    3. CPS rate limit check
    4. Append: X-Trunk-ID, X-Customer-ID, X-Max-Channels
    5. $dlg_var(fs_port) = "5080"
    6. route[DISPATCH] -> FreeSWITCH
  |
  | INVITE sip:+15551234567@10.142.0.100:5080
  | X-Trunk-ID: uuid, X-Customer-ID: uuid
  v
FreeSWITCH (10.142.0.100:5080) - internal profile
  - Detects X-Trunk-ID, runs trunk_outbound.lua
```

### 7.4 Trunk Inbound Delivery: FreeSWITCH -> Kamailio -> Customer PBX

```
FreeSWITCH (10.142.0.100:5090)
  |
  | INVITE with X-PBX-Dest: 203.0.113.50
  v
Kamailio (34.74.71.32:5060)
  - From FS, has X-PBX-Dest header
  - Set $du/$rd to PBX IP:5060
  - Fix To/From/PAI: replace 127.0.0.1/10.142.x.x with public IP
  - Fix SDP: replace internal IPs
  - Remove X-PBX-Dest, X-FS-Support
  - record_route() for PBX leg
  - t_relay() with TRUNK_DELIVERY_FAILURE
  |
  | INVITE sip:+15551234567@203.0.113.50:5060
  v
Customer PBX (203.0.113.50)
```

## 8. Critical Gotchas

### 8.1 subst() Cannot Fix Via Corruption

`subst()` cannot remove `;received=` and `;rport=` params from Via headers. These are added by the tm module's transaction state and re-applied AFTER the routing script runs. Attempting to strip FS's Via with `remove_hf("Via")` + `msg_apply_changes()` leaves orphaned annotation text that merges with the next header, producing corrupted SIP like:
```
;received=10.142.0.100;rport=5090Max-Forwards: 69
```
**Solution**: Leave FS's Via in place. Two Vias is valid per RFC 3261.

### 8.2 record_route() vs msg_apply_changes() Order

`record_route()` must be called AFTER `msg_apply_changes()` in TO_CARRIER. The reverse order causes `msg_apply_changes()` to fail silently with "cannot apply msg changes after adding record-route header", which means ALL header cleanup (`remove_hf()`, `append_hf()`) is silently ignored.

For FS-originated traffic, the initial `record_route()` in request_route is intentionally skipped (the `if (!(isflagset(5) && UA matches FS))` guard). TO_CARRIER adds its own `record_route()` at the correct point.

### 8.3 NAT Detection Must NOT Apply to FreeSWITCH Traffic

`route(NAT_DETECT)` calls `force_rport()` and `fix_nated_contact()`, which:
1. `force_rport()` adds `;received=172.28.0.10;rport=5090` to FS's Via, leaking Docker IPs.
2. `fix_nated_contact()` overwrites FS's clean Contact (which already has the public IP via ext-sip-ip) with the Docker source IP.

NAT_DETECT is ONLY called for inbound from Bandwidth and re-INVITEs from external sources.

### 8.4 Contact Header in TO_CARRIER Must Be Added Before msg_apply_changes()

The dialog module reads the Contact header during `record_route()` to create leg info. If Contact is absent (because `remove_hf("Contact")` removed the old one and the new one hasn't been added yet), you get "bad sip message or missing Contact hdr" -> no dialog created -> ACK routing breaks -> BYE returns 404.

The fix: `remove_hf("Contact")` then immediately `append_hf(new Contact)`, then `msg_apply_changes()`, then `record_route()`.

### 8.5 Bandwidth Sends Duplicate INVITEs

Bandwidth sends the same inbound call from multiple edge proxies simultaneously (different source IPs, different Call-IDs, same From/To). Without dedup, the platform creates duplicate call legs. The `bw_dedup` htable (key=FromUser::ToUser, TTL=3s) suppresses duplicates with 482 Merged.

### 8.6 Session Timer Normalization is Required

Bandwidth sometimes sends `Session-Expires: 30` in 200 OK (below RFC minimum of 90). FreeSWITCH has `minimum-session-expires=90` and silently ignores any value below that, never setting up the refresh timer. The carrier then kills the call when its 30-second timer expires. REPLY_HANDLER rewrites an out-of-range CARRIER value (below 90, above 1800 or unparseable) to 1800 and keeps an in-range one; it never touches FreeSWITCH's own replies (see 4.9).

### 8.7 Double Record-Route for Multi-SBC NLB

`enable_double_rr=1` is set and BOTH legs use `record_route_preset()` with two URIs:
```
Record-Route: <sip:ADVERTISE_IP:5060;lr>          (outer = NLB VIP, what Bandwidth sees)
Record-Route: <sip:SBC_INTERNAL_IP:5060;r2=on;lr> (inner = this SBC's VPC IP)
```
- **TO_CARRIER (B-leg, FS->carrier):** `record_route_preset("ADVERTISE_IP:5060;lr", "SBC_INTERNAL_IP:5060;r2=on;lr")` — outer first.
- **A-leg (Bandwidth->FS, in request_route):** `record_route_preset("SBC_INTERNAL_IP:5060;r2=on;lr", "ADVERTISE_IP:5060;lr")` — REVERSED order, because Kamailio's RR insertion direction means the reversal yields the correct outer(VIP)/inner(SBC) roles for the inbound direction.

**The `;r2=on` marker (hairpin fix):** `r2=on` is the rr module's native double-RR pair marker (record.c `RR_R2`). With `enable_double_rr=1`, when `loose_route()` pops an own Route carrying `r2`, it ALSO consumes the next Route and forces the send socket to that URI's listen socket (loose.c `after_loose`/`is_2rr`). It goes on the **FS-facing (SBC_INTERNAL) entry ONLY**:
- FS-side in-dialog ACK/BYE (Route: SBC_INTERNAL;r2, VIP) → both Routes consumed in ONE traversal, request relayed straight to the carrier from the VIP socket with ONE SBC Via. Without it, the leftover VIP Route made the SBC send the request TO ITSELF over loopback (the VIP is a local address), reprocess it, and stack a second own Via on the carrier-bound BYE.
- The VIP (outer) entry must NOT carry `r2`: carrier-side in-dialog requests pop the VIP Route first, and the intact SBC_INTERNAL Route is what forwards an NLB-misdelivered request to the dialog-owning SBC.

**Why the inner RR:** GCE's NLB is pass-through and stateless. Without the inner
SBC_INTERNAL_IP record-route, Bandwidth's in-dialog ACK/BYE would hit the NLB VIP,
get load-balanced to a RANDOM SBC with no dialog state -> dropped ACK / 404 on BYE.
The inner RR routes in-dialog requests directly to the specific SBC that handled
the INVITE. This requires `alias=SBC_INTERNAL_IP:5060` (so `loose_route()`
recognizes the inner RR as local and strips it; without the alias, loose_route
doesn't match it and an infinite ACK loop results).

**Contact vs SDP IP split:** Contact and From use ADVERTISE_IP (the VIP, for SIP
routing); SDP `c=`/media uses FS_PUBLIC_IP (where RTP actually flows, bypassing
the NLB). Mixing these up breaks either signaling routing or audio.

**GCE hairpin NAT** is solved separately at the OS level — the SBC adds its
ADVERTISE_IP (VIP) to loopback (`ip addr add VIP/32 dev lo`) so traffic to its own
advertised address is delivered locally instead of dropped by GCE's fabric.

### 8.8 Topology Hiding is Manual, Not via topoh Module

The `topoh.so` module is explicitly disabled. It conflicts with the manual header cleanup in TO_CARRIER by adding TH= markers that must then be removed. All topology hiding is done via explicit `remove_hf()` + `append_hf()` + SDP `subst_body()`.

### 8.9 Dialog Variable for FS Port Selection

`$dlg_var(fs_port)` is set during initial INVITE routing and read during in-dialog routing. If this variable is missing (e.g., dialog not created), WITHINDIALOG defaults to port 5090 (external profile). Getting this wrong routes BYE to the wrong FS profile, causing the call to not hang up properly.

## 9. How to Modify

### Adding a New Carrier IP / Trunk Config

ALL Bandwidth carrier IPs are now env-driven: the TC4 primary/secondary PoPs via
`BANDWIDTH_PRIMARY_IP`/`BANDWIDTH_SECONDARY_IP`, and the fixed-PoP TC1/TC2 IPs via
`BANDWIDTH_TC1_NY`/`BANDWIDTH_TC1_ATL`/`BANDWIDTH_TC2_DAL`/`BANDWIDTH_TC2_LA`
(entrypoint templates them into both kamailio.cfg AND dispatcher.list, defaults =
current production IPs). To add a NEW carrier IP that is not one of these:

1. Add a `#!define` with a `__PLACEHOLDER__` in the Global Parameters section and
   the matching default + sed line in entrypoint.sh (follow the `BANDWIDTH_TC*`
   precedent):
   ```
   #!define BANDWIDTH_TCx_NEW "__BANDWIDTH_TCx_NEW__"
   ```
2. Trust is already covered by the Bandwidth `#!define` nets (67.231.0.0/16,
   216.82.224.0/19) in the flag-5 block; add a new net only if the IP is outside those.
3. Add a dispatcher group in `dispatcher.list` for keepalive (next free group is 6):
   ```
   6 sip:1.2.3.4:5060 0 0 weight=100;duid=bw-tcx-new
   ```
4. Add an `X-Carrier` routing case in TO_CARRIER's switch (e.g. `tcx`).
5. Add the in-trunk failover case (and its return IP) in CARRIER_FAILURE.
6. Run `kamcmd dispatcher.reload` after deploy.

### Adding a New Route

1. Define the route block:
   ```
   route[MY_ROUTE] {
       # routing logic
   }
   ```
2. Call it from the appropriate place in request_route's INVITE decision tree or from WITHINDIALOG.
3. If it handles initial INVITEs, decide whether it needs `dlg_manage()` + `$dlg_var(fs_port)` and `record_route()`.
4. If it sends to an external destination, ensure topology hiding (Contact, SDP, internal headers).

### Changing Rate Limits

Modify the `#!define` values at the top of the config:
- `PIKE_THRESHOLD` (default 50): Max requests/second/IP before blocking.
- `PIKE_TIMEOUT` (default 300): Block duration in seconds.
- `HTABLE_AUTOEXPIRE` (default 300): Blocklist entry lifetime.
- `SCANNER_THRESHOLD` (default 5): Max failed auth attempts.
- `OPTIONS_FLOOD_THRESHOLD` (default 20): Max OPTIONS/second before blocking.
- INVITE flood threshold is hardcoded at 30/minute in route[SCANNER_DETECT].
- `BW_CPS_LIMIT` is env-driven (NOT a `#!define` edit) — set it in the SBC's `.env`.

### Adding a FreeSWITCH Instance

Add to `dispatcher.list`:
```
1 sip:NEW_FS_IP:5080 0 0 weight=100;maxload=2000;duid=fs-secondary
```
Reload: `kamcmd dispatcher.reload`. Dispatcher will automatically load-balance and health-check. Consider switching from round-robin (algorithm 4) to weight-based (9) or call-load (10) for uneven capacity.

### Docker Compose Configuration

**File**: `docker-compose.sbc.yml`

- `network_mode: host` - Kamailio binds directly to VM interfaces (no Docker bridge NAT).
- Config files mounted as read-only volumes (entrypoint copies them before templating).
- Resource limits: 4 CPU / 2GB memory (reservation: 2 CPU / 512MB).
- File descriptor limit: 65536 (required for high connection counts).
- Restart policy: `unless-stopped`.

### Tuning for Scale

Current config targets 500+ CPS:
- `children=16` (SIP worker processes)
- `tcp_children=8` (TCP worker processes)
- `tcp_max_connections=4096`
- Shared memory: 512MB (-M 512)
- Package memory: 16MB per process (-m 16)
- Timer tuning: `fr_timer=30000` (30s non-INVITE), `fr_inv_timer=120000` (120s INVITE)
- Dialog: 12-hour max call, no DB persistence (stateless SBC)

For higher scale, increase `children`, shared memory, and file descriptor limits.
