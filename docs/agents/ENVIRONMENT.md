# Environment variables

Every environment variable the production stack reads, per VM role, with its default and what breaks when it is wrong.

## Start here

**What it does**

- Each VM has one file, `/opt/revup/.env`. Docker Compose reads it and substitutes `${VAR}` in that VM's compose file.
- A variable reaches a container **only if the compose file lists it** under `environment:`. No compose file uses `env_file`. A line in `.env` that the compose file does not name does nothing.
- `.env` is not in git. It holds secrets. The owner edits it on the VM.
- File-shaped secrets (keys, header files) live in `/opt/revup/secrets/` on the VM. That directory is git-ignored except its `README.md` and one placeholder.
- Most optional features ship off. Unset means off, and the rendered config is byte-identical to before the feature existed.

**Key files**

| Path | What it is |
|---|---|
| `docker-compose.sbc.yml` | SBC VMs: which variables Kamailio, `carrier-monitor` and `vmagent` receive. The comments are the best per-variable reference. |
| `docker-compose.media.yml` | Media VMs: FreeSWITCH, `ops-agent`, `vm-forwarder`, `vmagent`, Redis. |
| `docker-compose.services.yml` | Services VM (East): API, UI, `cdr-exporter`, Grafana, exporters, `vmagent`. |
| `docker-compose.db.yml` | Zone DB replica VMs (`west-db`, `central-db`): exporters and `vmagent` only. |
| `docker-compose.x5u.yml` | STIR certificate endpoint (Caddy) on the services VM. |
| `docker-compose.stir-cafile.yml` | Kamailio overlay: mounts the STIR verify CA directory. |
| `.env.sbc.example`, `.env.media.example`, `.env.services.example` | Templates. They are incomplete and partly stale (see [Template drift](#template-drift)). There is no `.env.db.example`. |
| `docker/kamailio/entrypoint.sh` | Validates SBC variables and renders `kamailio.cfg` and `dispatcher.list` from them. |
| `docker/freeswitch/conf/freeswitch.xml` | Turns environment variables into FreeSWITCH `$${...}` globals with `exec-set`. |
| `docker/api/src/config.py` | API feature flags. Other API variables are read where they are used. |
| `secrets/README.md` | What belongs in `/opt/revup/secrets/`. |

**Commands**

Agents do not run these. Give them to the owner as single lines (see `docs/agents/DEPLOY.md`).

```bash
# Which variables does a running container actually have? (names only, no values)
sudo docker exec voip-kamailio sh -c 'env | cut -d= -f1 | sort'
# A changed .env needs a container RECREATE, not a restart. Restart keeps the old environment.
sudo docker compose -f docker-compose.services.yml up -d api
# Enter a secret without it landing in shell history
read -rsp 'value: ' V && echo
```

Recreating Kamailio or FreeSWITCH interrupts calls. Use the exact commands and order in `docs/agents/DEPLOY.md`.

**Rules**

- Never write a secret value in git, a doc, a PR, a log line or OpenTofu. This repository is public.
- A new variable must be added to the compose file's `environment:` list, or the container never sees it. `E164_EGRESS` shipped broken this way.
- Give every new feature flag a default that means off, and parse it strictly. `API_CALLING_ENABLED`, `IVR_ENABLED` and `IVR_ASSIST_ENABLED` are on only when exactly `true`.
- Set paired variables on both nodes of a pair (both SBCs of a zone) before using the feature. A half-set pair splits behaviour by which SBC is active.
- Shared tokens must match on both ends. A mismatch fails closed (401 or 503), not open.
- Do not trust the `.env.*.example` comments over the compose files and code.

**Read next**

- Changing an SBC variable → [SBC VMs](#sbc-vms-kamailio), then `docker/kamailio/CLAUDE.md`.
- Changing a FreeSWITCH variable → [Media VMs](#media-vms-freeswitch--redis), then `docker/freeswitch/CLAUDE.md`.
- Changing an API variable → [Services VM](#services-vm-api--ui--homer--metrics), then `docker/api/CLAUDE.md`.
- Per-zone IP values → `docs/agents/GCP.md`.
- How to roll the change out → `docs/agents/DEPLOY.md`.
- Variables the code reads that production cannot set → [Read by code, not passed by compose](#read-by-code-not-passed-by-compose).

## How to read the tables

- **Default** is what the container gets when `.env` has no line. Where compose and code disagree, the compose default is shown, because compose always sets the variable.
- **Req.** `yes` = the service fails or the call path breaks without it. `pair` = optional, but must be set on both SBCs of the zone. `no` = optional.
- `(secret)` marks a value that must never be written down outside the VM.
- Example IPs are East. Other zones' values are in `docs/agents/GCP.md`.

## SBC VMs (Kamailio)

Compose file: `docker-compose.sbc.yml`. Rendered by `docker/kamailio/entrypoint.sh`.

### Core

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `EXTERNAL_SIP_IP` | none | yes | The zone's external NLB VIP (East `34.24.133.82`). Advertised to carriers; bound on loopback. | Unset: the entrypoint exits. Wrong: carriers see the wrong address and health probes to the VIP fail. |
| `FREESWITCH_IP` | none | yes | Zone FS-1 VPC IP. Dispatcher group 1, priority 10. | Unset: the entrypoint exits. Wrong: no calls reach FreeSWITCH. |
| `FREESWITCH_IP_2` | empty | pair | Zone FS-2 VPC IP. Hot standby, priority 5 (dispatcher alg 8). | Unset: single-FS render, no media failover. |
| `FS_PUBLIC_IP` | `EXTERNAL_SIP_IP` | yes in prod | The FreeSWITCH VM's own public IP, used in SDP rewrites. | Falls back to the NLB VIP: RTP is pointed at the VIP and there is no audio. |
| `SBC_INTERNAL_IP` | `127.0.0.1` | yes | This SBC's VPC IP. FS-facing listen socket, alias, legacy inner Record-Route. | In-dialog requests from FS do not route; BYE and ACK fail. |
| `SBC_SIGNALING_VIP` | empty | pair | Zone internal signaling ILB VIP (East `10.142.0.250`). Extra listen and the inner Record-Route. | Unset: legacy per-SBC behaviour. Set before the ILB exists, or on one SBC only: FS-side signalling breaks. |
| `SBC_PEER_INTERNAL_IP` | empty | pair | The other SBC's VPC IP. Peer reply hand-off and dispatcher group 10. | Unset, not IPv4, or equal to `SBC_INTERNAL_IP`: compiled out. Verizon mode then forces itself off. |
| `SBC_ID` | `east-sbc-1` | yes | Unique SBC name. `X-SBC-ID`, carrier-monitor `sbc_id`, metrics `reporting_instance`. | Two SBCs with one name overwrite each other's carrier status and metrics. |
| `DB_HOST` | none | yes | Zone-local PgBouncer. Trunk auth, `CARRIER_TRUST`, `X-Carrier-IP` validation. | DB-only carriers and customer trunks are rejected (fail-closed). Static carriers still work. |
| `DB_PORT` | `6432` | no | PgBouncer port. | Same as `DB_HOST`. |
| `DB_USER` | `freeswitch` | no | Database user. | Same as `DB_HOST`. |
| `DB_PASS` | none | yes | Database password. (secret) | Same as `DB_HOST`. |
| `HOMER_IP` | none | yes | Services VM IP for HEP capture (East `10.142.0.103`). | No SIP capture from this SBC. Calls are unaffected. |
| `HEP_CAPTURE_ID` | `100` | no | Homer capture id. East 100, West 110, Central 120. | Homer ladders show the wrong zone. |
| `INTERNAL_SUBNET` | `10.142.0.0/20` | yes outside East | This zone's VPC subnet, trusted as internal. | Zone-internal sources are treated as external. |
| `MEDIA_SUBNET` | `192.168.10.0/24` | yes outside East | This zone's FreeSWITCH subnet, trusted as FreeSWITCH. | FS traffic gets carrier handling (NAT fixes, reply rewrites). |
| `TESTING_IP` | empty | no | Trusted SIPp source. Empty renders `255.255.255.255` (disabled). | Set in production: an outside IP is trusted as a carrier. Keep unset. |

### Carriers and traffic gates

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `BANDWIDTH_PRIMARY_IP` | `67.231.2.12` | no | This zone's first Bandwidth TC4 PoP for the legacy `X-Carrier` enum. West sets LA. | Legacy-path calls go to the far PoP first. |
| `BANDWIDTH_SECONDARY_IP` | `216.82.238.134` | no | Second TC4 PoP. West sets Dallas. | Same. |
| `BANDWIDTH_TC1_NY`, `BANDWIDTH_TC1_ATL`, `BANDWIDTH_TC2_DAL`, `BANDWIDTH_TC2_LA` | `67.231.9.142`, `67.231.13.185`, `67.231.1.188`, `67.231.4.138` | no | TC1/TC2 PoP IPs: trust and dispatcher groups 4 and 5. | Inbound from that PoP is not trusted. |
| `SINCH_DENVER_IP`, `SINCH_CHICAGO_IP` | `206.146.100.24`, `206.146.101.39` | no | Sinch origination IPs: trust and dispatcher groups 6 and 7. | Sinch inbound calls are rejected. |
| `SINCH_LD_IP`, `SINCH_TF_IP` | `206.146.98.26`, `206.146.100.26` | no | Sinch termination IPs, keepalive groups 8 and 9 only. Egress is chosen from `carrier_trunks`. | Trunk health shows wrong. Routing is unaffected. |
| `SINCH_LD2_IP`, `SINCH_TF2_IP` | `206.146.100.25`, `206.146.98.25` | no | Sinch redundant termination IPs, keepalive groups 11 and 12 only. | Same. |
| `SINCH_TF_ATL_IP`, `SINCH_TF_DEN_IP` | `206.146.98.25`, `206.146.100.25` | no | Sinch 8XX-T toll-free origination IPs. Static trust, no probe. | Toll-free inbound is rejected. |
| `BW_CPS_LIMIT` | `100` | no | Inbound calls per second allowed per carrier source IP. | Too low: 503 with Retry-After under normal load. |
| `FS_AWARE_OPTIONS` | `1` | no | Answer external OPTIONS with 503 while no local FS is up. `0` = always 200. | `0`: carriers keep sending to a zone with no media. |
| `TF_INGRESS_ENFORCE` | `on` | no | Toll-free trunks accept only 8YY; other carriers accept no 8YY. `off` compiles it out. | `off`: 8YY is accepted from any carrier. Emergency rollback only. |
| `TF_TEST_TNS` | empty | no | Comma list of 10-digit test numbers admitted from the toll-free trunks. Malformed entries are dropped with a warning. | Missing: the Sinch toll-free test numbers get 404. |
| `E164_EGRESS` | `off` | no | `on`/`true`/`1` normalises From, Contact, PAI and Diversion to +E.164 toward carriers. Dark. | Enabled without a carrier canary: caller-ID format changes on every call. |
| `UDP_MTU` | `0` | no | Oversized-INVITE UDP-to-TCP fallback. `0` = off. Global, so it also affects sends to FS and PBXs. | Enabled before Bandwidth TCP is verified: large INVITEs fail. |
| `VIP_EGRESS` | `off` | pair | `on` sends carrier INVITEs that arrived on the signaling VIP from the external NLB VIP. Bandwidth only. Forced off without `SBC_SIGNALING_VIP`. | On one SBC only: source IP changes with failover. |

### STIR/SHAKEN

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `STIR_SHAKEN_SIGN` | `off` | no | Only exactly `on` enables signing in `route[TO_CARRIER]`. Production sets `on`. | Off or mistyped: every call leaves unsigned. Nothing errors. |
| `STIR_CERT_URL` | empty | with signing | Public x5u URL placed in each PASSporT. | Receivers cannot fetch the certificate; verification fails downstream. |
| `STIR_KEY_PATH` | empty | with signing | Container path of the signing key. The key file itself is a secret mounted by the untracked overlay `docker-compose.stir-key.yml`. | Path set but key not mounted: signing fails open (unsigned). This was the 2026-10-15 to 10-23 outage. |
| `STIR_MASKED_REORIG` | `on` | no | A masked forward of a signed call is re-signed as a new origination at attestation A. `off`/`false`/`0` disables. | Off: masked forwards carry a chain that cannot verify. |
| `STIR_SHAKEN_VERIFY` | `off` | no | Only `on` enables own-crypto inbound verification. Annotates only, never rejects. Dark. | None while off. |
| `STIR_VERIFY_CERT_MODE` | `0` | no | libsecsipid certificate-check bitmask. `0` = signature only. | Used only when verify is on. |
| `STIR_VERIFY_CA_FILE`, `STIR_VERIFY_CA_INTER`, `STIR_VERIFY_CRL_FILE` | empty | no | Container paths to the trust bundle, intermediates and CRL. | Used only when verify is on. |
| `CA_DIR` | `/opt/revup/secrets/stir-ca` | no | Host directory mounted by `docker-compose.stir-cafile.yml`. Read by Compose, not by the container. | The verify CA files are not found. |

### Verizon IPsec mode (dark)

All unset in production. The mode turns on only with `VERIZON_VIP`, `VERIZON_SIP_IP` and `VERIZON_SIP_NETS` all set, plus `SBC_SIGNALING_VIP` and `SBC_PEER_INTERNAL_IP`. Otherwise the entrypoint forces it off with a warning and removes every Verizon block from the render. Set on both SBCs. Detail: `docker/kamailio/CLAUDE.md` §8.15.

| Variable | Default | What it does |
|---|---|---|
| `VERIZON_VIP` | empty | Zone Verizon ILB address (`.251`). Bound, never advertised. |
| `VERIZON_SIP_IP` | empty | Zone inside-tunnel public SIP IP. Advertised only. |
| `VERIZON_SIP_NETS` | empty | Comma list of every Verizon signalling source. |
| `VERIZON_TF_IPS` | empty | Toll-free sources, if separate. Unset = no toll-free class check for Verizon. |
| `VERIZON_PROBE_IPS` | empty | Hosts to OPTIONS-probe (dispatcher group 13). |
| `VERIZON_ZONE` | derived | `east`, `west` or `central`. Derived from `VERIZON_VIP`, else from `SBC_ID`. |
| `VERIZON_TRANSPORT` | `udp` | `tcp` sends every Verizon-bound request over TCP. Other values warn and use `udp`. |
| `VERIZON_REFRESHER` | `uac` | `uas` offers `refresher=uas` to Verizon. Other values warn and use `uac`. |
| `VERIZON_NUMBER_FORMAT` | `asis` | `e164`, `11` or `10` rewrites NANP numbers toward Verizon. Other values warn and use `asis`. |

### Sidecars on the SBC (`carrier-monitor`, `vmagent`)

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `CARRIER_STATUS_URL` | none | yes | East API endpoint for carrier up/down reports. | The poller idles; NOC carrier markers go stale. |
| `CARRIER_STATUS_TOKEN` | none | yes | Bearer token for that endpoint. Must equal the services VM value. (secret) | The API rejects every report. |
| `POLL_INTERVAL` | `15` | no | Seconds between full dispatcher reports. | Slower or faster NOC updates. |
| `OPS_AGENT_TOKEN` | none | yes | Bearer token for the ops-agent command API. Must equal the console's value. (secret) | Every `/run` returns 401. |
| `OPS_AGENT_PORT` | `8710` | no | Command API port. VPC-internal only. | The console cannot reach the agent. |
| `OPS_AGENT_ROLE` | `sbc` | no | Which command set the agent exposes. | Wrong role: Kamailio commands are unavailable. |
| `LIVE_TRUNK_STATS_URL` | empty | no | East API endpoint for per-customer-trunk stats. | Unset: the feeder is off. |
| `LIVE_TRUNK_STATS_TOKEN` | empty | no | Bearer token for it. Must equal the services VM value. (secret) | The API rejects every report. |
| `LIVE_TRUNK_STATS_INTERVAL` | `15` | no | Seconds between feeder posts. | Cosmetic. |
| `METRICS_ZONE` | none | yes | `zone` label on every metric: `east`, `west` or `central`. | Metrics carry an empty or wrong zone; dashboards and alerts miss this VM. |
| `METRICS_REMOTE_WRITE_HOST` | `10.142.0.103` | no | East VictoriaMetrics host. | No metrics from this VM. |

`vmagent` also uses `SBC_ID` as `INSTANCE_ID`.

## Media VMs (FreeSWITCH + Redis)

Compose file: `docker-compose.media.yml`. FreeSWITCH reads variables two ways: `docker/freeswitch/conf/freeswitch.xml` (`exec-set`, at start) and Lua `os.getenv` (per call). Both need a container recreate to see a change.

### FreeSWITCH

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `EXTERNAL_SIP_IP` | none | yes | This VM's public IP, used in Via and Contact. `docker/freeswitch/entrypoint.sh` would also add it to loopback, but the image never runs that script (`docs/agents/TELEPHONY.md`, known gaps). | SIP headers carry a private IP; carriers cannot reply. |
| `EXTERNAL_RTP_IP` | none | yes | This VM's public IP for the SDP `c=` line. | No audio or one-way audio. |
| `SBC_PROXY_IP` | none | yes | Zone signaling ILB VIP (East `10.142.0.250`). Outbound bridge target. | Unset: bridges go to `127.0.0.1` and every forwarded call fails. Never use the external NLB VIP. |
| `SBC_PROXY_IP_FAILOVER` | `SBC_PROXY_IP` | yes in prod | SBC-1's direct VPC IP. Fallback when the ILB is dark. | Unset: both attempts hit the same target, no ILB bypass. |
| `DB_HOST` | none | yes | Zone-local PgBouncer. DID lookups and `carrier_trunks`. | Calls cannot be routed. |
| `DB_PORT` | `6432` | no | PgBouncer port. | Same. |
| `DB_NAME` | `voip` | no | Database name. | Same. |
| `DB_USER` | `freeswitch` | no | Database user. | Same. |
| `DB_PASS` | none | yes | Database password. (secret) | Same. |
| `API_HOST` | none | yes | East API host (East `10.142.0.103`). CDR posts, voicemail deposits, xml_curl. | CDRs are lost; voicemail falls back to the sealed spool. |
| `API_PORT` | `8000` | no | East API port. | Same. |
| `HOMER_IP` | none | yes | HEP capture target. | No SIP capture from this FS. Calls are unaffected. |
| `HEP_CAPTURE_ID` | `200` | no | Homer capture id. East 200, West 210, Central 220. | Ladders show the wrong zone. |
| `ESL_PASSWORD` | none | yes | Event Socket password. Must equal the services VM's `FREESWITCH_ESL_PASSWORD`. (secret) | Unset: FS uses the well-known default. Mismatch: health check fails and Docker restarts FS (Gotcha 1). |
| `FS_ZONE` | `east` | yes outside East | `east`, `west` or `central`. Picks the `priority_<zone>` column for termination order. | West or Central use East's carrier order. An invalid value falls back to `east` with a warning. |
| `FS_NODE_ID` | empty | yes | `<zone>-fs-1` or `<zone>-fs-2`. CDR `freeswitch_node` and metrics identity (Gotcha 17). | Unset: CDRs say `<zone>-fs`, the two nodes cannot be told apart, and `vmagent` has no instance label. |
| `BRIDGE_PROGRESS_TIMEOUT` | `10` | no | Seconds each carrier attempt may wait for 180/183. | Too low: slow carriers are skipped. Too high: long dead air across a failing sweep. |
| `RCF_FROM_PASSTHROUGH` | `off` | no | `on`/`true`/`1` puts the original caller in the carrier From. Off until the per-PoP canary. | Enabled before the zone's SBCs strip `X-From-Name`: the caller's name leaks to the carrier. |
| `API_CALLING_ENABLED` | `false` | no | Only exactly `true` re-enables API Calling. Must match the services VM and the UI constant. | Off: API DIDs are rejected 603. This is the intended state. |
| `IVR_ENABLED` | `false` | no | Only exactly `true` enables the Visual IVR call path. | Off: IVR DIDs are rejected 603. |
| `TEST_MODE` | `false` | no | `true` enables test routes and synthetic CDRs. | `true` in production: test behaviour on live calls. Keep `false`. |
| `REDIS_HOST` | `127.0.0.1` | no | Local Redis. Used only by `trunk_outbound`/`api_outbound`, fail-open. | Those paths skip Redis. RCF does not use it. |
| `REDIS_PORT` | `6379` | no | Local Redis port. | Same. |

Voicemail needs no variable on media VMs. It needs files: see [Secret files](#secret-files).

### Sidecars on the media VM (`ops-agent`, `vm-forwarder`, `vmagent`)

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `OPS_AGENT_TOKEN` | none | yes | Bearer token for the ops-agent command API. (secret) | Every `/run` returns 401. |
| `OPS_AGENT_PORT` | `8710` | no | Command API port. | The console cannot reach the agent. |
| `OPS_AGENT_ROLE` | `fs` | no | Command set. | Wrong role: FS commands are unavailable. |
| `OPS_AGENT_ESL_HOST` | `127.0.0.1` | no | ESL host the agent uses (passed as `ESL_HOST`). | The agent and its FS exporter report FS as down. |
| `OPS_AGENT_ESL_PORT` | `8021` | no | ESL port the agent uses (passed as `ESL_PORT`). | Same. |
| `CARRIER_STATUS_URL`, `CARRIER_STATUS_TOKEN` | empty | no | Leave unset on media VMs. The carrier poller idles. | None. |
| `VM_FORWARDER_METRICS_PORT` | `9105` | no | Loopback port for `vm-forwarder` metrics and its health check. | The container reports unhealthy. |
| `METRICS_ZONE` | none | yes | `zone` label on every metric. | Dashboards and alerts miss this VM. |
| `METRICS_REMOTE_WRITE_HOST` | `10.142.0.103` | no | East VictoriaMetrics host. | No metrics from this VM. |

`ops-agent` also receives `ESL_PASSWORD` and `FS_NODE_ID` (as `FREESWITCH_NODE`). `vm-forwarder` also receives `API_HOST` and `API_PORT`. `vmagent` uses `FS_NODE_ID` as `INSTANCE_ID`.

## Services VM (API + UI + Homer + metrics)

Compose file: `docker-compose.services.yml`. East only.

### API core

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `JWT_SECRET_KEY` | none | yes | Signs login tokens. (secret) | Unset: the API does not start. Changed: every session is logged out. |
| `DATABASE_URL` | dev placeholder | yes | PgBouncer on the host: `postgresql://<user>:<password>@host.docker.internal:6432/voip`. (secret) | Unset: the compose default has a placeholder password and login fails. `127.0.0.1` is the container itself, not the host. |
| `REDIS_URL` | none (code: `redis://redis:6379`) | yes | Redis for the API. | The API retries at start and Redis-backed features fail. |
| `FREESWITCH_ESL_HOST` | none | yes | East FS-1 VPC IP for ESL. Pins ESL tools to FS-1. | ESL commands fail. Inbound calls are unaffected. |
| `FREESWITCH_ESL_PORT` | `8021` | no | ESL port. | Same. |
| `FREESWITCH_ESL_PASSWORD` | none | yes | Must equal the media VM's `ESL_PASSWORD`. (secret) | ESL authentication fails. |
| `SBC_PROXY_IP` | none | yes | East signaling ILB VIP. Bridge target for `esl_client.originate_call`. | Originates fail. Reachable today only through the retired `/v1/calls`. |
| `CORS_ORIGINS` | none (code: `http://localhost:8080`) | yes | Comma list of allowed UI origins. | The browser blocks UI calls to the API. |
| `ENABLE_DOCS` | `true` | no | Serves Swagger and ReDoc. | Cosmetic. |
| `TEST_MODE` | `false` | no | `true` makes originates use loopback. | `true` in production: originated calls never leave the platform. |
| `API_CALLING_ENABLED` | `false` | no | Only exactly `true` mounts `/v1/calls` and the API tiers. | Must match the media VMs and the UI constant. |
| `BANDWIDTH_API_CLIENT_ID`, `BANDWIDTH_API_CLIENT_SECRET` | empty | no | Bandwidth number-management API credentials. (secret) | Bandwidth API features fail. Calls are unaffected. |
| `BANDWIDTH_ACCOUNT_ID`, `BANDWIDTH_SIP_PEER_ID` | `9900717`, `1162116` | no | Bandwidth account and SIP peer. | Same. |
| `CARRIER_STATUS_TOKEN` | empty | yes | Token the SBC pollers present. (secret) | Unset or mismatched: all carrier reports are rejected and NOC markers go stale. |
| `LIVE_TRUNK_STATS_TOKEN` | empty | no | Token the SBC live-trunk feeder presents. (secret) | All live-trunk reports are rejected. |
| `VICTORIAMETRICS_URL` | `http://victoriametrics:8428` | no | Metrics store for `GET /v1/metrics/calls-active`. | That endpoint fails. |

### Encrypted voicemail and transcription

Any missing or invalid setting fails closed with 503. Plaintext is never stored.

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `VOICEMAIL_KMS_PROVIDER` | `gcpkms` | no | Key provider. Only `gcpkms` is valid in production. | Voicemail endpoints 503. |
| `VOICEMAIL_KMS_PROJECT` | empty | yes for voicemail | GCP project holding the keyring. | Voicemail endpoints 503. |
| `VOICEMAIL_KMS_LOCATION` | `us-east1` | no | Keyring location. | Same. |
| `VOICEMAIL_KMS_KEYRING` | `voicemail-prod` | no | Keyring name. | Same. |
| `VOICEMAIL_BUCKET` | `voip-voicemail` | no | Ciphertext bucket. | Same. |
| `VOICEMAIL_IMPERSONATE_SA` | empty | no | Service account to impersonate. Empty = the VM's attached account. | KMS and bucket calls are denied. |
| `GOOGLE_APPLICATION_CREDENTIALS` | empty | no | Container path to a key file. Not used in production (keyless). | Needs a mount override to work at all. |
| `VOICEMAIL_PLAYBACK_SECRET` | empty | yes for voicemail | Key for the 120 s playback URLs. At least 32 characters, different from `JWT_SECRET_KEY`. (secret) | Playback returns 503. |
| `INGEST_SHARED_SECRET` | empty | yes for voicemail | `X-Ingest-Secret` FreeSWITCH sends. At least 32 characters. Same value as `vm_ingest.header` on every FS node. (secret) | Every FS voicemail request gets 503. |
| `VOICEMAIL_SPOOL_PRIVATE_KEY_B64` | empty | no | Opens voicemail sealed on a media VM during an East outage. (secret) | `/v1/voicemail/fs/deposit-sealed` returns 503; forwarders keep retrying. |
| `VOICEMAIL_TRANSCRIPTION_ENABLED` | empty (off) | no | Kill switch. On only when exactly `true`. | Off: no worker, nothing sent to the speech service. |
| `VOICEMAIL_STT_PROJECT` | `VOICEMAIL_KMS_PROJECT` | no | Speech-to-Text project. | Transcription jobs fail. |
| `VOICEMAIL_STT_LOCATION` | `us` | no | Must be `us`. No other value is accepted. | Transcription refuses to run. |
| `VOICEMAIL_STT_MODEL` | `telephony` | no | Recognition model. | Jobs fail. |
| `VOICEMAIL_STT_CONCURRENCY` | `1` | no | Jobs per worker process. | Throughput only. |
| `VOICEMAIL_STT_DAILY_MINUTES_CAP` | `1000` | no | Billed minutes allowed per day. | Too low: transcripts stop early in the day. |
| `VOICEMAIL_TRANSCRIPTION_POLL_S` | `10` | no | Worker poll interval in seconds. | Latency only. |

### Visual IVR and Flow assistant

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `IVR_TTS_URL` | `http://tts:5000` | no | Text-to-speech sidecar. Never on the call path. | Prompt rendering at publish fails. |
| `IVR_TTS_TIMEOUT_S` | `30` | no | Timeout for one render. | Long prompts time out. |
| `TTS_CONCURRENCY` | `2` | no | Parallel renders in the `tts` container. | Throughput only. |
| `IVR_ASSIST_ENABLED` | `false` | no | Only exactly `true` enables the Flow assistant. | Off: the assistant is unavailable. |
| `TED_BASE_URL` | empty | with assistant | The other service's public https URL. Never write it in this repository. | Unset: the assistant is unavailable and nothing is sent. |
| `TED_IVR_ASSIST_TOKEN` | empty | with assistant | Dedicated token. Enter it with `read -rsp`. (secret) | Unset or wrong: the assistant is unavailable. |
| `IVR_ASSIST_DAILY_PER_CUSTOMER` | `40` | no | Jobs per customer per UTC day. | Customers hit the cap early. |
| `IVR_ASSIST_TED_TIMEOUT_SECONDS` | `60` | no | Per-call timeout, clamped to 5–90. | Requests time out. |

### CDR export (`cdr-exporter`, compose profile `cdr-export`)

Off by default. The container starts only when the `cdr-export` profile is selected. Reference: `docker/api/src/services/cdr_export/README.md`.

| Variable | Default | What it does |
|---|---|---|
| `CDR_EXPORT_ENABLED` | `false` | Master switch. Off: `run-once` and `run-loop` do nothing. |
| `CDR_EXPORT_IVR_COLUMNS` | `false` | Adds six IVR columns. Off until the billing system confirms them. |
| `CDR_EXPORT_FTP_HOST`, `CDR_EXPORT_FTP_PORT` | `10.142.0.71`, `21` | FTP gateway. |
| `CDR_EXPORT_FTP_USER`, `CDR_EXPORT_FTP_PASSWORD` | empty | FTP login. Required to send. (secret) |
| `CDR_EXPORT_FTP_DIR`, `CDR_EXPORT_FTP_PASSIVE`, `CDR_EXPORT_FTP_TLS`, `CDR_EXPORT_FTP_TIMEOUT` | `/`, `true`, `false`, `30` | FTP options. |
| `CDR_EXPORT_BATCH_SIZE`, `CDR_EXPORT_LAG_SECONDS`, `CDR_EXPORT_SKIP_EMPTY` | `5000`, `120`, `true` | Batch and watermark behaviour. |
| `CDR_EXPORT_INTERVAL_SECONDS`, `CDR_EXPORT_LOCK_TTL_SECONDS` | `900`, `900` | Loop cadence and single-instance lease. |
| `CDR_EXPORT_FILENAME_PREFIX`, `CDR_EXPORT_FILENAME_EXT`, `CDR_EXPORT_FILENAME_TS_FORMAT` | `CDR_`, `.csv`, `%Y%m%d%H%M%S` | File naming. |

It also receives `DATABASE_URL`.

### Grafana, exporters, ops-agent, vmagent

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `GRAFANA_ADMIN_PASSWORD` | well-known default | yes | Grafana admin password. (secret) | Unset: Grafana runs with a publicly known admin password. |
| `GRAFANA_DB_PASSWORD` | empty | yes | Password of the read-only `grafana_ro` role (`docker/postgres/init/24_grafana_ro.sql`). (secret) | NOC CDR panels show no data. |
| `METRICS_DB_PASSWORD` | none | yes | Password of the `metrics_ro` role for `postgres-exporter`. (secret) | No PostgreSQL metrics. |
| `PGBOUNCER_STATS_PASSWORD` | none | yes | Password of the `pgb_stats` PgBouncer user. (secret) | No PgBouncer metrics. |
| `METRICS_ZONE` | none | yes | `zone` label. `east` here. | Dashboards and alerts miss this VM. |
| `SERVICES_NODE_ID` | `services` | no | `reporting_instance` label. | Cosmetic. |
| `OPS_AGENT_TOKEN` | none | yes | Bearer token for the ops-agent command API. (secret) | Every `/run` returns 401. |
| `OPS_AGENT_PORT` | `8710` | no | Command API port. | The console cannot reach the agent. |
| `OPS_AGENT_ROLE` | `services` | no | Command set (host commands only). | Wrong commands exposed. |
| `CARRIER_STATUS_URL` | empty | no | Leave unset for the ops-agent on this VM. | None. |

### x5u certificate endpoint (`docker-compose.x5u.yml`)

Same `.env`, separate compose file. Never run it with `--remove-orphans` (see `docs/agents/DEPLOY.md`).

| Variable | Default | What it does |
|---|---|---|
| `X5U_DOMAIN` | `fs-cert.granitevoip.com` | Hostname Caddy serves and gets a certificate for. |
| `X5U_ACME_EMAIL` | placeholder | ACME contact. Set a real mailbox. |
| `STIR_TRUST_DIR` | `/var/lib/stir` | Host directory holding the published STI-PA trust bundle. |

## DB replica VMs (`west-db`, `central-db`)

Compose file: `docker-compose.db.yml`. PostgreSQL and PgBouncer run under systemd, not Docker, and take no settings from `.env`. The compose file adds only the metrics containers.

| Variable | Default | Req. | What it does | If wrong |
|---|---|---|---|---|
| `METRICS_ZONE` | none | yes | `west` or `central`. | Dashboards and alerts miss this VM. |
| `METRICS_REMOTE_WRITE_HOST` | `10.142.0.103` | no | East VictoriaMetrics host. | No metrics from this VM. |
| `DB_NODE_ID` | none | yes | `west-db` or `central-db`. `reporting_instance` label. | Metrics have no instance label. |
| `METRICS_DB_PASSWORD` | none | yes | Password of the replicated `metrics_ro` role. (secret) | No PostgreSQL metrics. |
| `PGBOUNCER_STATS_PASSWORD` | none | yes | Password of this VM's `pgb_stats` user. (secret) | No PgBouncer metrics. |

`east-db-standby` is not covered by any compose file in the repo.

## Secret files

These are files on the VM, not `.env` lines. None is in git.

| Path on the VM | VM | What it is |
|---|---|---|
| `/opt/revup/.env` | every VM | All variables above. |
| `/opt/revup/secrets/stir-key.pem` | SBC | STIR signing key, mounted by the untracked `docker-compose.stir-key.yml` at `STIR_KEY_PATH`. Every Kamailio recreate must include that overlay (Gotcha 15). |
| `/opt/revup/secrets/stir-ca/` | SBC | STIR verify trust bundle directory (public CA material), mounted by `docker-compose.stir-cafile.yml`. |
| `/opt/revup/secrets/fs-voicemail/vm_ingest.header` | media | One line, `X-Ingest-Secret: <value>`, root 0600. Same value as `INGEST_SHARED_SECRET`. Missing: voicemail calls play "unavailable"; RCF and trunks are unaffected. |
| `/opt/revup/secrets/fs-voicemail/vm_spool_recipients.pem` | media | Public certificate(s) used to seal voicemail during an East outage. No private key belongs on a media VM. |
| `secrets/gcp-monitoring-sa.json` | none | Tracked, unused placeholder. Grafana reads GCP Monitoring with keyless VM metadata auth. |

## Read by code, not passed by compose

The code reads these, but no production compose file passes them. Setting them in `.env` does nothing; the code default applies. To use one, add it to the compose `environment:` list first.

| Variable | Read at | Code default | Note |
|---|---|---|---|
| `CDR_B_LEG_ROWS` | `docker/api/src/config.py:56` | on | B-leg CDR rows. Only exactly `false` turns it off. |
| `JWT_EXPIRE_MINUTES` | `docker/api/src/auth/security.py:14` | `480` | Login token lifetime. |
| `QRYN_URL`, `CLICKHOUSE_URL`, `CLICKHOUSE_DB` | `docker/api/src/routers/homer.py:82,90,91` | compose service names | SIP capture back ends. |
| `REPORT_STATEMENT_TIMEOUT_MS` | `docker/api/src/routers/reports.py:87` | `15000` | Reporting query timeout. |
| `CDR_ACTIVITY_STATEMENT_TIMEOUT_MS` | `docker/api/src/services/cdr_activity.py:95` | see code | Call-activity query timeout. |
| `VOICEMAIL_RETENTION_ENABLED` | `docker/api/src/services/voicemail/retention.py:129` | on | `false` stops the retention loop. |
| `SIPP_SERVICE_URL` | `docker/api/src/routers/sipp.py:21` | empty | SIPp runner. Not configured in production. |
| `CDR_EXPORT_DELIMITER`, `CDR_EXPORT_QUOTE_ALL` | `docker/api/src/services/cdr_export/config.py:109,110` | see code | Export file format. |
| `VOICEMAIL_ALLOW_LOCAL_KMS`, `VOICEMAIL_STORAGE`, `VOICEMAIL_LOCAL_MASTER_KEY`, `ENV`, `ENVIRONMENT` | `docker/api/src/services/voicemail/config.py:104-108` | off | Dev-only local KMS and in-memory store. Deliberately not passed, so production cannot select them. |
| `VOICEMAIL_STT_PROVIDER`, `VOICEMAIL_STT_FAKE_MODE`, `VOICEMAIL_STT_FAKE_TEXT` | `docker/api/src/services/voicemail/transcription/config.py:177,184,185` | real provider | Dev-only fake speech provider. Deliberately not passed. |
| `EVENT_CHECK_INTERVAL` | `docker/carrier-monitor/carrier_monitor.py:114` | `3` | Fast carrier-event check. Listed in `.env.sbc.example`, never reaches the container. |
| `LIVE_TRUNK_MAX_ROWS`, `BACKOFF_BASE`, `BACKOFF_MAX`, `HTTP_CONNECT_TIMEOUT`, `HTTP_READ_TIMEOUT` | `docker/carrier-monitor/live_trunk_feeder.py:138-151` | see code | Feeder tuning. |
| `OPS_AGENT_BIND`, `OPS_REPO_PATH`, `OPS_HEALTHZ_URL`, `OPS_AGENT_FS_MARKER`, `KAMCMD_BIN`, `CANARY_DEST`, `CANARY_POLL_SECONDS` | `docker/carrier-monitor/ops_api.py:58`, `docker/carrier-monitor/ops_commands.py` | see code | ops-agent tuning. |
| `OPS_METRICS_*`, `OPS_FSDISP_BIND`, `OPS_FSDISP_PORT` | `docker/carrier-monitor/ops_metrics.py:196-242`, `docker/carrier-monitor/fsdisp_metrics.py:87-88` | see code | Exporter ports and intervals (`:9103`, `:9104`). |
| `VM_SPOOL_DIR`, `VM_INGEST_HEADER_FILE`, `VM_SPOOL_MAX_AGE_DAYS`, `VM_SPOOL_MAX_BYTES`, `VM_FORWARDER_SCAN_S`, `VM_FORWARDER_BACKOFF_MIN_S`, `VM_FORWARDER_BACKOFF_MAX_S`, `VM_FORWARDER_HTTP_TIMEOUT_S`, `VM_FORWARDER_METRICS_HOST` | `docker/vm-forwarder/forwarder.py:100-111` | see code | Spool caps (7 days, 2 GiB) and retry timing. |
| `TTS_VOICE_DIR`, `TTS_MANIFEST`, `TTS_PORT`, `TTS_QUEUE_WAIT_S` | `docker/tts/server.py:37-53` | see code | `tts` sidecar internals. |
| `LOG_LEVEL` | `docker/freeswitch/scripts/startup.lua:41`, `docker/carrier-monitor/ops_agent.py:60` | `INFO` | Log level. |
| `DOMAIN` | `docker/freeswitch/scripts/inbound_router.lua:1011` | `voiceplatform.local` | Local-extension domain. |

## Template drift

The `.env.*.example` files lag the compose files. Trust the tables above.

| Template says | Correct | Evidence |
|---|---|---|
| `.env.sbc.example:10`: `EXTERNAL_SIP_IP` is "this SBC's public IP". | It is the zone NLB VIP. | `docker/kamailio/entrypoint.sh:775`, `docker-compose.sbc.yml:18` |
| `.env.sbc.example:193`: names `BANDWIDTH_IP_1` / `BANDWIDTH_IP_2`. | The variables are `BANDWIDTH_PRIMARY_IP` / `BANDWIDTH_SECONDARY_IP`. | `docker-compose.sbc.yml:63-64` |
| `.env.sbc.example:72`: `EVENT_CHECK_INTERVAL=3`. | Not passed to the container. | `docker-compose.sbc.yml` has no such line |
| `.env.sbc.example`: no `FREESWITCH_IP_2`, `SBC_SIGNALING_VIP`, `TF_*`, `E164_EGRESS`, `UDP_MTU`, `FS_AWARE_OPTIONS`, `BW_CPS_LIMIT`, Sinch, TC1/TC2 or Verizon variables. | All are passed by compose. | `docker-compose.sbc.yml:32-240` |
| `.env.media.example:81`: `FS_NODE_ID=fs-media-v2`. | `<zone>-fs-1` / `<zone>-fs-2` (`east-fs-1` on that VM). | root guide Gotcha 17 |
| `.env.media.example`: no `SBC_PROXY_IP_FAILOVER`, `FS_ZONE`, `HEP_CAPTURE_ID`, `BRIDGE_PROGRESS_TIMEOUT`, `API_CALLING_ENABLED`, `IVR_ENABLED`. | All are passed by compose. | `docker-compose.media.yml:33-79` |
| `.env.services.example:13`: `DATABASE_URL` host `127.0.0.1`. | `host.docker.internal`. The API runs on a bridge network. | `docker-compose.services.yml:27` |
| `.env.services.example:42`: `HOMER_DB_PASS`. | Nothing in production reads it. Only the local `docker-compose.yml` does. | grep |
| `.env.services.example:57`: `GCM_SA_EMAIL`. | Nothing reads it. Grafana auth is keyless. | `docker-compose.services.yml:428`, `secrets/README.md` |
| `.env.services.example`: no `GRAFANA_ADMIN_PASSWORD`, `API_CALLING_ENABLED`, `VOICEMAIL_SPOOL_PRIVATE_KEY_B64`, `VOICEMAIL_TRANSCRIPTION_ENABLED`, `VOICEMAIL_STT_*`, `IVR_TTS_*`. | All are passed by compose. | `docker-compose.services.yml:44-100,410` |

One default differs between compose and code and is harmless: `DB_PORT` is `6432` in `docker-compose.sbc.yml:35` and `5432` in `docker/kamailio/entrypoint.sh:19`. Compose always sets it, so `6432` applies.
