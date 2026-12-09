# Granite CRAG — `unified` branch (sandbox / staging)

## What This Is

The `unified` branch of the Granite CRAG voice platform: the call-forwarding / SIP-trunk /
programmable-voice base **plus** the UCaaS stack (browser softphone over mod_verto, meeting
rooms, voicemail, recordings, call queues, media streaming, chat), run **all-in-one on a
single sandbox VM** from `docker-compose.yml`.

- **Production does not run this branch.** Production runs `RCF-V1` (its own checkout and
  its own `CLAUDE.md`). Where a production fix is needed here it is PORTED from
  `git show origin/RCF-V1:<path>`, not re-invented.
- The sandbox can place and receive **real carrier calls**. Treat every config change as if
  it carried real traffic: fail closed on missing secrets, never default a secret, never
  leave an unauthenticated path to the carrier bridge.
- The repository is public and the cloud project is shared: no secrets, passwords or new
  internal host names in any file. Env examples carry placeholders only.
- Sandbox procedure: `docs/TEST_VM_DEPLOY.md`. Contracts between the API / telephony / UI
  layers: `docs/UNIFIED_REMEDIATION_CONTRACTS.md`.

## Unified sandbox — the rules that keep it safe

These were established by the 2026-12 remediation. Each one closes a path that existed.

**Secrets and boot**
- Every secret is REQUIRED and has NO default: compose stops on a missing one
  (`${VAR:?...}`), and the entrypoints refuse to start (FreeSWITCH: `ESL_PASSWORD`,
  `INGEST_SHARED_SECRET` of at least 32 characters, `DB_PASS`; Kamailio: `DB_PASS`;
  coturn: `TURN_SECRET`).
- Ports only this host needs (PostgreSQL, PgBouncer, Redis, MinIO, API, HEP, Grafana, qryn)
  are published on `127.0.0.1`.
- `INGEST_SHARED_SECRET` is the FreeSWITCH/API shared secret: HTTP Basic password (user
  `freeswitch`) of the directory fetch, and `X-Ingest-Secret` on ingest / hosted-flow calls.
  It is read from the environment at config-parse time (`freeswitch.xml` exec-set) and is
  never written to a file.

**Addressing (one host)**
- `SBC_INTERNAL_IP` = the VM's NIC (internal) address. FreeSWITCH binds SIP and Verto on it
  (never on loopback), so `FREESWITCH_IP`, `SBC_PROXY_IP`, `INTERNAL_SUBNET` and
  `VERTO_PROXY_TARGET` all derive from it. `127.0.0.1` cannot work for any of them.
- `API_PUBLISH_PORT` = host port the API is published on. FreeSWITCH's `API_HOST` /
  `API_PORT` = where FreeSWITCH reaches the API. `FS_API_BASE_URL` (API side) must equal
  `http://API_HOST:API_PORT`.

**Who may reach the carrier**
- FreeSWITCH accepts SIP from the SBC address(es) ONLY: the `trusted` ACL
  (`acl.conf.xml`, env-driven from `SBC_PROXY_IP` / `SBC_PROXY_IP_FAILOVER` /
  `SBC_ACL_EXTRA_IP`) is `apply-inbound-acl` on BOTH sofia profiles with `auth-calls=false`.
  `X-Trunk-ID` is honoured only from it (profile ACL + an `acl()` condition in the dialplan).
- Kamailio sends a request to `route[TO_CARRIER]` (or honours `X-PBX-Dest`) only when it
  comes from FreeSWITCH itself: `route[IS_FS_SOURCE]` = source address equals
  `FREESWITCH_IP` (or `FREESWITCH_IP_2`) AND, over UDP, source port 5090/5080. Never
  "internal subnet + User-Agent". `IS_INTERNAL_SOURCE` only decides direction.
- The Event Socket admits loopback and the API's address only (`ESL_API_IP`).

**Softphone identity (directory)**
- There are NO static users. Every login is `<ext>@customer_<id>.voiceplatform.local`,
  authenticated by mod_xml_curl against the API (`POST /freeswitch/directory`) with
  `extensions.sip_password` — never the voicemail PIN.
- The dialplan trusts only directory variables (`customer_id`, `customer_domain`,
  `effective_caller_id_number`, `outbound_caller_id_number`). The `caller_id_number` a
  client sends is never an identity. FreeSWITCH has no default operator for channel
  variables (the shell-style colon-dash form does nothing): a fallback is a dialplan
  condition.
- A channel in the `default` context without a numeric `customer_id` cannot dial an
  extension, join a room or reach the carrier (403).

**Softphone PSTN calls** (`default_outbound` -> `scripts/default_outbound.lua`, decision in
`lib/outbound_policy.lua`)
- NANP only; premium (NPA 900, NXX 976) always refused; NANP area codes outside the US and
  Canada need `customers.international_calling_enabled`; per-customer calls-per-minute cap
  (mod_hash `limit`, key `customer_<id>_out`) and the shared concurrent-call cap.
- Caller ID = the directory's `outbound_caller_id_number` (the API fills it only for an
  inventory number assigned to that customer). The database lookup keyed on
  `customer_id` + extension can only confirm or revoke it, never supply one. Empty,
  removed or changed since sign-in -> `CALL_REJECTED`. There is no default number.

**Customer text never reaches FreeSWITCH unescaped** (`lib/sanitize.lua`)
- Every TwiML text node / attribute and every ring-plan target that reaches
  `session:execute`, a dial string or a channel variable is checked first. A value
  containing a dollar sign, a brace, a backtick, a pipe, a square bracket, CR, LF or NUL
  (or a comma / whitespace in a dial position) is REJECTED, never repaired. `<Play>` =
  https or the API base; `<Sip>` = `sip:user@host[:port]` with a public host;
  `<Dial callerId>` = a number the customer owns, else the call's API number.
- A webhook URL is "internal" only when scheme + host + port equal
  `http://API_HOST:API_PORT` (`lib/internal_url.lua`): http is allowed for it, and it is
  the only URL that receives `X-Ingest-Secret`.

**Other**
- `SANDBOX_BLOCK_911=true` (all-in-one default): 911 is answered locally and never bridged;
  933 unchanged. Per-VM compose defaults to `false`.
- TURN: required secret, private peers denied, relay limited to FreeSWITCH's media address
  (`TURN_RESTRICT_PEERS` + `TURN_ALLOWED_PEER_IPS`), no TCP relay.
- No `proxy_media` on any softphone path: FreeSWITCH terminates SRTP and transcodes.
- Meeting rooms: `*88<room>[*<pin>]`; the PIN the API stored is checked in
  `scripts/conference_join.lua`, never passed to mod_conference as `+<pin>`.
- Softphone client path is `wss://<ui>/ws/verto/` (nginx -> plain ws on the NIC address,
  8082). No certificate ships for mod_verto's own WSS port (8083).

**Build-a-Bot** (live voice bots; `docs/BUILD_A_BOT_CONTRACT.md`, engine
`docs/BUILD_A_BOT_ENGINE.md`)
- Three gates, all default off: `BAB_ENABLED` (FreeSWITCH: the entrypoint loads
  `mod_bab_audio` only when the gate passes; the module sets the `bab_enabled` global),
  `BOTS_ENABLED` (API), `customers.bots_enabled`. With `BAB_ENABLED` unset the call paths
  are as before; a number bound to a bot (`bab_fs_number`, looked up FIRST in the DID
  cascade) is then rejected 603, never routed to another product or the carrier.
- The model reaches Gemini Live on Vertex AI through a per-call Python helper
  (`docker/freeswitch/scripts/bab/`, standard library only) with the VM's own service
  account token — one outbound connection per conversation, no key stored. The call
  script (`scripts/lib/bab_call.lua`) owns every deadline; the helper enforces the three
  actions (`route_call`, `save_details`, `end_conversation`); route TARGETS come only from
  the plan through `lib/sanitize` + `lib/outbound_policy`. Audio is never written to disk;
  `BAB_DIR` is a tmpfs. Nothing logs a token, a number, a collected detail or speech.
- Test code `*268<bot_id>` (softphone, `default` context). Outbound:
  `bgapi luarun bab_originate.lua <outbound_call_id>` (the API never builds a dial string).
- Owner step before enabling: `roles/aiplatform.user` for the VM's service account on
  `BAB_PROJECT` (`docs/TEST_VM_DEPLOY.md`, section 6).

## Architecture (multi-VM layout — production reference)

The sections from here down describe the multi-VM production layout this branch was built
on. They remain the reference for the per-VM compose files and for the SIP lessons, which
apply unchanged on the sandbox.

4-VM deployment in GCP us-east1-b, expanding to 3 GCP zones. Each zone is self-contained for SIP/RTP — calls never cross zones.

```
Bandwidth Carrier (67.231.2.12 / 216.82.238.134)
    |
GCP Network Load Balancer (VIP: 34.24.133.82)
    |
+---+---+
|       |
SBC-1   SBC-2       (Kamailio — SIP routing, topology hiding, rate limiting)
|       |
+---+---+
    |
FreeSWITCH + Redis   (B2BUA — RCF call routing via Lua, RTP media relay)
    |
Services VM          (PostgreSQL + PgBouncer, FastAPI, React UI, Homer)
```

**Carrier:** Bandwidth — account 9900717, SIP peer 1162116, client CLI-8cab93d7-e797-4d7d-8717-45aa430c7185

## Key Files

| File | Purpose |
|------|---------|
| `docker-compose.yml` | **Unified sandbox** — every service on one VM (`.env.test.example`) |
| `docker-compose.sbc.yml` | Multi-VM layout: SBC VM — Kamailio only |
| `docker-compose.media.yml` | Multi-VM layout: media VM — FreeSWITCH + Redis + coturn |
| `docker-compose.services.yml` | Multi-VM layout: services VM — API + UI + SIP capture |
| `docs/TEST_VM_DEPLOY.md` | Sandbox deployment procedure and VM-side checks |
| `docs/UNIFIED_REMEDIATION_CONTRACTS.md` | Contracts between API / telephony / UI |
| `GCP_DEPLOYMENT_PLAN.md` | Multi-zone GCP architecture, IPs, NLB config, env vars |
| `PRODUCTION_ARCHITECTURE.md` | Full system design doc (capacity planning, scaling) |

## Component Map

| Directory | What | Expert Agent | CLAUDE.md |
|-----------|------|-------------|-----------|
| `docker/kamailio/` | SBC — SIP signaling, carrier routing | telephony-systems-expert | Yes |
| `docker/freeswitch/` | Media server — RCF call routing, RTP | telephony-systems-expert | Yes |
| `docker/freeswitch/conf/` | FS XML configuration — sofia profiles, modules | telephony-systems-expert | Yes |
| `docker/freeswitch/scripts/` | Lua call routing — DID lookup, bridge logic | telephony-systems-expert | Yes |
| `docker/api/` | FastAPI — REST API for provisioning, CDRs, ESL | python-backend-architect | Yes |
| `docker/api/src/` | API source — routers, db, auth, services | python-backend-architect | Yes |
| `docker/ui/` | React SPA — customer management, DID tools | frontend-fullstack-expert | Yes |
| `docker/postgres/` | PostgreSQL schema, PgBouncer, init scripts | Any | Yes |
| `docker/redis/` | Redis config, Lua scripts for caching/velocity | Any | Yes |
| `docker/homer/` | Homer SIP capture — HEP protocol debugging | telephony-systems-expert | Yes |

## Deployment Model

- **Repo path on VMs:** `/opt/revup`
- **Deploy workflow:** Push to GitHub → SSH to VM → `sudo git pull` → rebuild/restart
- **Never use:** `gcloud scp` or direct file transfer
- **All commands need:** `sudo` (Docker runs as root on VMs)
- **Single-line commands only** — backslash continuations break on paste

## Docker Compose Usage

```bash
# Unified sandbox (all services on one VM)
sudo docker compose up -d --build

# Production per-VM
sudo docker compose -f docker-compose.sbc.yml up -d      # SBC VMs
sudo docker compose -f docker-compose.media.yml up -d     # Media VM
sudo docker compose -f docker-compose.services.yml up -d  # Services VM
```

## Environment Variables

Each VM has its own `.env` file at `/opt/revup/.env`. The `.env` is NOT in git — it contains secrets. See `GCP_DEPLOYMENT_PLAN.md` for the full variable list per VM role.

**Critical variables:**
- `EXTERNAL_SIP_IP` — SBC: NLB VIP (34.24.133.82). FS: VM's own public IP.
- `ESL_PASSWORD` — FreeSWITCH Event Socket password. Must match between FS container and API.
- `JWT_SECRET_KEY` — Required, API fails to start without it.
- `DATABASE_URL` — API uses `host.docker.internal:6432` (PgBouncer on host, API in bridge network).

## Networking

- **Kamailio & FreeSWITCH:** `network_mode: host` (direct host network stack)
- **API, UI, Homer:** Bridge network (`services-network`)
- **API → PgBouncer:** Uses `extra_hosts: host.docker.internal:host-gateway` because PgBouncer runs on the host (systemd), not in Docker
- **FS → Redis:** Local 127.0.0.1:6379 (both on host network)

## Call Flow (RCF)

1. Bandwidth sends INVITE to VIP (34.24.133.82:5060 UDP)
2. NLB routes to healthy SBC (Kamailio)
3. Kamailio: topology hiding, rate limiting, dispatch to FreeSWITCH :5080
4. FreeSWITCH: Lua `inbound_router.lua` runs
5. Lua: PostgreSQL DID lookup → get forward_to number
6. FreeSWITCH: bridge via `sofia/external/$forward_to@$SBC_PROXY_IP:5060`
7. Kamailio: reads X-Carrier header → routes to Bandwidth Dallas or LA
8. Bandwidth: delivers call to destination PSTN number

## Account Types

| Type | Description | Features |
|------|------------|----------|
| `rcf` | Remote Call Forwarding | DID → forward_to mapping |
| `api` | Programmable voice | Webhook-driven call control, hosted call flows |
| `trunk` | SIP Trunking | IP-authenticated SIP trunks |
| `hybrid` | Several products | RCF + trunk + programmable voice |
| `ucaas` | UCaaS | Browser softphone, voicemail, meeting rooms, chat |

**RCF customers NEVER see UCaaS features.** Product gates are enforced by the API (403 `product_not_enabled`) and mirrored by the UI route guards.

## Programmable Voice (foundation build, 2026-12-09)

Contract: `docs/PV_FOUNDATION_CONTRACT.md`. Engine: `docs/PV_ENGINE.md`. Live
checks for the owner: `docs/runbooks/PV_LIVE_TEST_MATRIX.md`. Sandbox only.

- **Emergency calls are not offered.** 911, 933, 988 and every N11 number are
  refused by the API before anything is placed and again by the engine
  (`lib/outbound_policy.lua` `is_emergency`). Never add a path that dials them
  for this product, and never dial them in a test.
- **Public API** is the separate `/v2` application (API keys, calls, numbers,
  signing secrets, webhook deliveries, recordings, usage). `/v1` stays the
  portal's API.
- **Call path:** inbound numbers resolve through the view `pv_fs_number`; a call
  the API places is `bgapi originate {origination_uuid=…,pv_origin=rest,…}sofia/external/<to>@<sbc> &lua(outbound_api.lua)`
  and is read from `pv_fs_call` by its channel UUID. Live commands go through
  `pv_call_commands` + `uuid_transfer <uuid> pv_reenter XML pv_control`.
- **Limits fail closed:** concurrent calls per customer (mod_hash
  `limit hash pv pv_<customer_id>`), maximum duration (`sched_hangup`, from
  `pv_max_inbound_seconds` / `max_duration_seconds` / `pv_max_call_seconds`),
  one destination policy for every leg.
- **Events:** the engine fires `CUSTOM pv::event`; the API stores them and is the
  only sender of status and recording callbacks (outbox, signed with
  `X-Crag-Signature` and `X-Revup-Signature`). The CDR remains the authority
  for completion and billing.
- **Secrets** (signing secrets, the ingest secret) are never in a channel
  variable, an event, a log line, a CDR or a command line.
- **Recordings** live in the FreeSWITCH tmpfs `PV_DIR` until the API confirms
  it stored them.
- **Deploy of this build:** database scripts 49 and 50, then recreate the API
  and the FreeSWITCH container (new tmpfs and variables; no image change for
  FreeSWITCH). Steps: the runbook's section A.

## Testing

- **Offline suites:** `make test` (Lua specs + SIP lessons guard + Homer pipeline). Lua
  only: `make test-lua` (`lua tests/lua/run.lua`). Production mod_lua is Lua 5.3: write
  Lua that is valid in 5.3 and in the local interpreter (no integer division or bitwise
  operators, no `goto`, no variable named `global`).
- **Build-a-Bot helper (Python, stdlib):**
  `python3 -B -m unittest discover -s docker/freeswitch/scripts/bab/tests -t docker/freeswitch/scripts`.
  It runs on the image's Python 3.11: no syntax newer than 3.11.
- **UI build check:** `cd docker/ui/app && npm run build` (`tsc -b && vite build`). Do NOT
  use `tsc --noEmit`: `tsconfig.json` is a solution file and type-checks nothing.
- **Config syntax cannot be checked without the containers.** On the VM:
  `sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg` and
  `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "reloadxml"'`
  (more in `docs/TEST_VM_DEPLOY.md` section 4).
- **Do not push until tested** — user confirms locally first
- **The production test DID (+16174544217) routes to production.** Use a dedicated
  sandbox number for sandbox call tests.

## Multi-VM SIP Architecture — Hard-Won Lessons

These lessons were learned through production debugging (2026-04-29/30). They are **critical** for any agent modifying SIP routing, Kamailio config, FreeSWITCH config, or GCP infrastructure.

### GCP Cloud NAT Breaks VoIP

GCP Cloud NAT on the `default` subnet overrides VM 1:1 external IPs with a NAT pool IP. Bandwidth drops all RTP/SIP because the source IP doesn't match what was negotiated in SDP.

- **Root cause:** Cloud NAT router `ted-auto-dialer-nat` on `default` subnet was replacing media VM's external IP (34.139.119.135) with NAT pool IP (172.85.228.254).
- **Fix:** Media VM runs on dedicated `voip-media` subnet (192.168.10.0/24) that is NOT in the Cloud NAT router's subnet list. SBC VMs use `bypass-vpn` network tag to route directly to internet instead of through VPN tunnel.
- **Rule for new regions:** Every VM that sends/receives SIP or RTP MUST either be on a subnet excluded from Cloud NAT, or have the `bypass-vpn` network tag. No exceptions.

### NLB Pass-Through Has Asymmetric Routing

GCE Network Load Balancer is pass-through (not proxy). For intra-VPC traffic, the NLB VIP cannot be used for outbound B-leg SIP from FreeSWITCH to Kamailio.

- **Problem:** FS sends outbound INVITE to NLB VIP → NLB routes to a random SBC → SBC processes call → B-leg reply comes back → but the reply's source IP is the SBC's own IP, not the VIP → FS rejects it.
- **Fix:** FS uses direct SBC IPs for outbound bridging, not the NLB VIP. Env vars `SBC_PROXY_IP` (primary SBC) and `SBC_PROXY_IP_FAILOVER` (secondary SBC) point to the SBCs' VPC IPs.
- **NLB is for inbound only:** Bandwidth → NLB VIP → SBC. All FS → SBC traffic uses direct IPs.

### Double Record-Route Required for Multi-VM

When Kamailio sends an outbound INVITE to Bandwidth (TO_CARRIER route), it must insert two Record-Route headers:

```
Record-Route: <sip:NLB_VIP:5060;lr>           ← outer: what Bandwidth sees, routes inbound
Record-Route: <sip:SBC_INTERNAL_IP:5060;lr>    ← inner: what FS sees, routes to this specific SBC
```

- **Why:** Without the inner RR, the B-leg ACK from Bandwidth arrives at the NLB VIP, gets load-balanced to a random SBC, and that SBC has no dialog state for this call → ACK dropped → call fails.
- **Implementation:** `record_route_preset("ADVERTISE_IP:5060;lr", "SBC_INTERNAL_IP:5060;r2=on;lr")` in TO_CARRIER route (A-leg uses reversed argument order with the same `;r2=on` on the SBC_INTERNAL entry).
- **`;r2=on` is REQUIRED on the SBC_INTERNAL entry (and ONLY there).** Kamailio's rr module consumes the second own-Route in one `loose_route()` pass only when the first consumed Route carries the `r2` param. Without it, FS-originated in-dialog requests (ACK/BYE) pop only the inner Route, then physically send to the VIP — the SBC's own loopback — causing a real wire hairpin, a second Kamailio traversal, and a duplicate Via. Never put `r2=on` on the VIP entry: Bandwidth's in-dialog requests must pop ONLY the VIP at whichever SBC the NLB picks, leaving the inner Route intact to reach the dialog-owning SBC.
- **Requires:** `SBC_INTERNAL_IP` env var set per-SBC in `.env` + passed through `docker-compose.sbc.yml`.
- **Requires:** `alias=SBC_INTERNAL_IP:5060` in Kamailio config so `loose_route()` recognizes the inner RR address as local. Without this, Kamailio doesn't match the inner RR and creates an infinite routing loop for ACKs.

### SBC Failover — TCP Pre-Check + 4-Attempt Loop

FreeSWITCH implements SBC health detection and multi-carrier failover in `inbound_router.lua`:

1. **TCP pre-check (cached):** Before bridging, FS opens a TCP socket to the SBC on port 5060. If the connection fails, the SBC is marked dead in < 1 second. This avoids the 30-second SIP timeout waiting for a dead SBC. Probe results are cached process-wide via FreeSWITCH global variables: reachable cached 30s, unreachable cached 10s (so a recovered SBC returns within 10s). Steady state is ~2 probes per SBC per minute instead of up to 4 socket opens per call.
2. **4-attempt failover loop:** 2 SBCs × 2 carriers = 4 bridge attempts. Order: SBC1+primary carrier (Dallas) → SBC2+primary carrier (Dallas) → SBC1+secondary carrier (LA) → SBC2+secondary carrier (LA).
3. **progress_timeout=10s:** This timeout bounds carrier PDD (Post-Dial Delay) — the total time allowed for the carrier to send back a provisional response (180/183). Once ringing starts, the call may ring up to call_timeout. Env-tunable via `BRIDGE_PROGRESS_TIMEOUT` (default 10). Do NOT use `originate_timeout` here — it caps total time-to-ANSWER including ring time, which cancels still-ringing forwarded calls.

### SIP Header Handling — What Works and What Doesn't

These are specific Kamailio behaviors that caused production bugs:

- **subst() cannot fix Via corruption.** Kamailio's tm module re-applies `;received=` and `;rport=` AFTER the routing script runs. Attempting to strip FS's Via with `remove_hf("Via")` + `msg_apply_changes()` leaves orphaned annotation text that merges with the next header. **Solution:** Leave FS's Via in place. Two Vias is valid per RFC 3261.
- **record_route() must come AFTER msg_apply_changes() in TO_CARRIER.** The reverse order causes `msg_apply_changes()` to silently fail with "cannot apply msg changes after adding record-route header", which means ALL header cleanup is silently ignored.
- **Contact must be added BEFORE msg_apply_changes().** The dialog module reads Contact during `record_route()` to create leg info. If Contact is absent, you get "bad sip message or missing Contact hdr" → no dialog → ACK routing breaks → BYE returns 404.
- **NAT detection must NOT apply to FreeSWITCH traffic.** `force_rport()` adds `;received=172.28.0.10` to FS's Via, leaking Docker IPs. `fix_nated_contact()` overwrites FS's clean Contact with Docker source IP. NAT_DETECT is ONLY for inbound from Bandwidth.
- **topoh module is disabled.** It conflicts with manual header cleanup by adding TH= markers. All topology hiding is done via explicit `remove_hf()` + `append_hf()` + SDP `subst_body()`.

### Session Timer Normalization

Bandwidth sometimes sends `Session-Expires: 30` in 200 OK (below RFC 4028 minimum of 90). FreeSWITCH has `minimum-session-expires=90` and silently ignores any value below that, never setting up the refresh timer. Bandwidth then kills the call when its 30-second timer expires.

- **B-leg (FS → carrier):** Kamailio `route[TO_CARRIER]` adds `Session-Expires: 1800;refresher=uac` + `Min-SE: 90` to the outbound INVITE. (The `sip_session_timeout` / `sip_minimum_session_expires` / `enable_timer` dial-string and export variables are not read by mod_sofia; they are inert and kept only so dial strings stay unchanged.)
- **Carrier replies only (REPLY_HANDLER):** Session-Expires below 90 (or unparseable) or above 1800 → `1800;refresher=uac`; 90..1800 → the carrier's interval is KEPT (never raised), always `refresher=uac` (= FS). `Min-SE: 90` appended if absent. "Carrier" = a source that is not FreeSWITCH (`route[IS_FS_SOURCE]` / VOIP_SUBNET / docker / loopback).
- **FreeSWITCH's own replies are NEVER rewritten** (ported from production's 2026-09-24 fix). Rewriting FS's A-leg `200 OK Session-Expires: 120;refresher=uac` to 1800 made the carrier plan its refresh at ~900 s while FS's real 120 s timer fired → BYE 408 "Session timeout" at ~108 s.
- **A-leg (carrier/PBX → FS internal profile):** `inbound_router.lua` and `trunk_outbound.lua` `set` (not export) `sofia_session_timeout=1800` at top level before any answer/bridge. It is the ONLY per-call knob, read in `sofia_answer_channel` AFTER the `aggressive-nat-detection` override (90, raised to sofia-sip's 120). Do NOT "fix" the profile param name to `session-timeout` — the NAT override would still give 90.

### Bandwidth Carrier Behaviors

- **Duplicate INVITEs:** Bandwidth sends the same inbound call from multiple edge proxies simultaneously (different source IPs, different Call-IDs, same From/To). Kamailio deduplicates via `bw_dedup` htable (key=FromUser::ToUser, TTL=3s), responding 482 Merged to duplicates.
- **Carrier IPs:** Dallas 67.231.2.12 (primary), Los Angeles 216.82.238.134 (secondary). X-Carrier header from FS tells Kamailio which to use.
- **422 handling:** If Bandwidth rejects with 422 (Session Interval Too Small), Kamailio retries with Session-Expires: 3600, Min-SE: 900.
- **5xx failover:** On 500/503/408/480/404 from primary carrier IP, Kamailio fails over to alternate Bandwidth IP (flag 8 prevents infinite loop).

### FreeSWITCH Media Handling

- **No proxy_media in RCF path — and none on any softphone (WebRTC) path.** Default media mode works correctly. proxy_media was removed after the Cloud NAT fix resolved the actual audio issue; on a PSTN ↔ WebRTC call FreeSWITCH must terminate SRTP and transcode, which proxy_media cannot do. (Only the SIP-trunk PBX paths still set it.)
- **No sip_enable_soa=false.** SOA stays enabled for proper B-leg media setup. The "duplicate SDP answer" in 200 OK is cosmetic in default media mode.
- **183 SDP passthrough works.** PSTN ringback flows through naturally in default media mode. No special handling needed.
- **Gateway syntax deprecated.** All outbound bridges use `sofia/external/dest@proxy:5060` with X-Carrier header. The old `sofia/gateway/carrier/dest` syntax produced corrupted Contact headers (`sip:gw+carrier_primary@...`).
- **Redis code removed from inbound_router.lua (RCF-V1).** The redis-lua library has connection pooling issues inside mod_lua's threading model. The Redis route cache, fraud prefix check, and velocity limiting were deleted (not just disabled) — calls route via PostgreSQL lookup only. Re-adding requires a synchronous Redis client; the old code is in git history. trunk_outbound/api_outbound still load redis_client fail-open.
- **mod_local_stream disabled.** Requires `local_stream.conf.xml` which doesn't exist. When xml_curl can't reach the API during startup, the missing config causes CRIT abort. RCF uses `silence_stream://-1` instead.

### GCE Hairpin NAT

FreeSWITCH on the media VM cannot send to its own public IP via GCE's network fabric (hairpin NAT). The entrypoint.sh adds the public IP to the loopback interface:

```bash
ip addr add "${PUBLIC_IP}/32" dev lo
```

This allows FS to reach Kamailio's Record-Route address when Kamailio is on the same VM (dev) or when FS needs to send to its own advertised address. Requires `NET_ADMIN` Docker capability.

### Per-Zone Self-Containment

Each GCP zone is a complete, independent VoIP stack. Calls NEVER cross zones for SIP/RTP.

- Each zone has: 2 SBCs + 1 FreeSWITCH + 1 Redis + regional NLB
- Services VM (API, DB, Homer) is only in East. Other zones use PG replicas.
- Cross-zone: only PG replication traffic and HEP capture (UDP, fire-and-forget).
- DNS geo-routing (Cloud DNS routing policies) directs Bandwidth to the nearest zone's NLB VIP. NOT global NLB — GCP global passthrough NLB doesn't exist for UDP.

### GCE UDP Idle Timeout

GCE has a 30-second UDP idle timeout on NAT pinholes. Without keepalive:
- Kamailio: Dispatcher sends OPTIONS probes every 5s to Bandwidth IPs (groups 2+3 in dispatcher.list).
- FreeSWITCH: `rtp-keepalive-sec=15` sends comfort packets to keep RTP pinholes open.

## Critical Gotchas

1. **ESL password in health checks:** `fs_cli` needs `-p $ESL_PASSWORD`. Without it, health check fails, Docker restarts FS, orphaned processes hold ports.
2. **Host networking orphans:** When FS container restarts with host networking, previous process may still hold ports. Run `sudo killall -9 freeswitch` before restart.
3. **PgBouncer + asyncpg:** Must use `statement_cache_size=0` — PgBouncer transaction mode doesn't support prepared statements.
4. **SoftphoneWidget hooks:** ALL React hooks must be above early return nulls. Has caused React #310 three times.
5. **Kamailio subst():** Cannot fix SIP header corruption in TO_CARRIER route context. Use remove_hf/append_hf instead.
6. **xml_curl:** bound to the `directory` section only (the `bindings` ATTRIBUTE of the `gateway-url` param — a separate param named `bindings` is ignored and makes every section wait on the API). The static directory has no users, so an unreachable API means softphone sign-in is refused. mod_local_stream stays unloaded (no local config).
7. **FS `-nonat` flag:** Do NOT use it. Disables ext-rtp-ip/ext-sip-ip processing, causing SDP to contain Docker internal IPs instead of public IP.
8. **Two sofia profiles required:** Internal (5080) receives inbound. External (5090) sends outbound. The internal profile does NOT apply ext-sip-ip to outbound Via/Contact — that's why external exists.
9. **local-network-acl=loopback.auto:** Required on both FS sofia profiles. Without it, Kamailio's 172.28.0.1 is treated as "local" and SDP gets the private IP instead of ext-rtp-ip.
10. **Lua package path in mod_lua:** mod_lua adds the script directory as a package searcher, which breaks `require("redis")`. All scripts must prepend explicit luarocks paths and use `loadfile()` for local modules.
11. **CDR ingest always returns 200:** The `/v1/cdrs/ingest` endpoint must ALWAYS return 200 to prevent FreeSWITCH mod_json_cdr retry storms. Handle errors internally.
12. **asyncpg explicit type casts:** All CDR INSERT parameters need explicit `::type` casts for asyncpg/PgBouncer compatibility.

## Environment Variable Reference (Multi-VM)

These env vars are set per-VM in `/opt/revup/.env`. Getting any of them wrong breaks call flow.

### SBC VMs (Kamailio)
| Variable | Example | Purpose |
|----------|---------|---------|
| `EXTERNAL_SIP_IP` | `34.24.133.82` | NLB VIP — what Bandwidth sees in SIP headers |
| `SBC_INTERNAL_IP` | `10.142.0.100` | This SBC's VPC IP — used in inner Record-Route |
| `FREESWITCH_IP` | `192.168.10.2` | FS media VM VPC IP — dispatcher target |
| `HOMER_IP` | `10.142.0.103` | Services VM IP — HEP capture destination |
| `DB_HOST` | `10.142.0.103` | Services VM IP — trunk auth SQL |
| `DB_PORT` | `6432` | PgBouncer port |
| `BW_CPS_LIMIT` | `100` (default) | Optional — per-carrier-IP inbound CPS backstop (`bw_cps` htable, 503 + Retry-After when exceeded) |
| `TESTING_IP` | (unset) | Optional — trusted SIPp test source IP. UNSET in production (defaults to 255.255.255.255 = disabled) |
| `BANDWIDTH_TC1_NY` etc. | (defaults) | Optional — TC1/TC2 PoP IPs (`BANDWIDTH_TC1_NY/TC1_ATL/TC2_DAL/TC2_LA`), env-templated with East defaults |

### Media VM (FreeSWITCH + Redis)
| Variable | Example | Purpose |
|----------|---------|---------|
| `EXTERNAL_SIP_IP` | `34.139.119.135` | This VM's public IP — SDP c= line, Via, Contact |
| `EXTERNAL_RTP_IP` | `34.139.119.135` | Same as above — RTP source IP |
| `SBC_PROXY_IP` | `10.142.0.100` | Primary SBC VPC IP — outbound bridge target |
| `SBC_PROXY_IP_FAILOVER` | `10.142.0.101` | Secondary SBC VPC IP — failover bridge target |
| `DB_HOST` | `10.142.0.103` | Services VM IP — DID lookups |
| `DB_PORT` | `6432` | PgBouncer port |
| `ESL_PASSWORD` | (secret) | Event Socket password — must match API config |
| `BRIDGE_PROGRESS_TIMEOUT` | `10` (default) | Optional — per-attempt carrier PDD bound (progress_timeout) in the failover loop |

### Services VM (API + UI + Homer)
| Variable | Example | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | `postgresql://api:...@host.docker.internal:6432/voip` | PgBouncer via host network |
| `FREESWITCH_ESL_HOST` | `192.168.10.2` | FS media VM VPC IP — ESL commands |
| `FREESWITCH_ESL_PASSWORD` | (secret) | Must match FS ESL_PASSWORD |
| `JWT_SECRET_KEY` | (secret) | Required — API crashes without it |
| `SBC_PROXY_IP` | `10.142.0.100` | Primary SBC — for ESL originate routing |

## GCP Production Topology (East — us-east1-b)

Current production VMs (ground truth as of 2026-04-30):

| VM Name | Role | Machine Type | Internal IP | External IP | Subnet | Tags |
|---------|------|-------------|-------------|-------------|--------|------|
| `poc-custom-voip` | SBC-1 | n2-standard-4 | 10.142.0.100 | 34.74.71.32 | default | bypass-vpn, custom-voip, lb-health-check, voip-sbc |
| `kam-g2` | SBC-2 | e2-standard-4 | 10.142.0.101 | 35.243.136.35 | default | bypass-vpn, lb-health-check, voip-sbc |
| `fs-media-v2` | FreeSWITCH | e2-standard-8 | 192.168.10.2 | 34.139.119.135 | voip-media (192.168.10.0/24) | bypass-vpn, voip-media |
| `services` | Services | e2-standard-4 | 10.142.0.103 | 34.26.57.37 | default | lb-health-check, voip-services |

Static IPs: `poc-custom-voip` (SBC-1), `kam-g2-ip` (SBC-2), `fs-media-server` (media), `custom-voip-services-ip` (services), `sbc-vip` (34.24.133.82, NLB VIP).

NLB: `sbc-vip-udp` (UDP 5060) + `sbc-vip-tcp` (TCP 5060) → 34.24.133.82. Instance groups: `sbc-group` (2 SBCs).

GCP Project: `rugged-night-193017`. Note: VM names are legacy — new regions will use `{region}-sbc-1`, `{region}-fs`, etc.

## Infrastructure as Code

OpenTofu manages GCP infrastructure. Plans and module blueprints are in `infra/`. See `infra/OPENTOFU_PLAN.md` for the complete HCL reference and import strategy.

- **State bucket:** `gs://revup-tofu-state` (GCS with versioning)
- **Module structure:** `voip-region` (per-region VMs + NLB), `firewall` (VPC-wide), `global-lb` (Phase 2)
- **Import strategy:** East resources imported into state (not recreated). West/Central created fresh.
- **Safety:** `prevent_destroy = true` on all VMs and static IPs. Never run `tofu destroy`.
- **Secrets are NOT in OpenTofu.** They live in `.env` files on VMs, managed by Ansible.
