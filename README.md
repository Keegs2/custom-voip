# Granite CRAG — voice platform (`unified` branch)

> **This is the `unified` branch: the complete platform, as run on the sandbox.**
> It is the call-forwarding / SIP-trunk / programmable-voice base plus the UCaaS
> stack, all on **one VM** from `docker-compose.yml`.
>
> **Production does not run this branch.** Production runs `RCF-V1`.

## Branch map

| Branch | What it is | Where it runs |
|---|---|---|
| `RCF-V1` | The production platform | Production |
| **`unified`** (here) | The `RCF-V1` base **plus** UCaaS: browser softphone, voicemail, meeting rooms, chat and presence, call-flow builder, recordings, call queues, media streaming, and the shared number-inventory replica | The sandbox (one all-in-one VM) |
| `Full-System` | Earlier full-stack branch, superseded by `unified` | Nowhere |

## What `unified` adds over `RCF-V1`

- **Softphone and meeting rooms** — FreeSWITCH `mod_verto` (WebRTC) and `mod_conference`,
  with **coturn** (`docker/coturn`) as the TURN/STUN relay. The browser connects to the
  UI's own `/ws/verto/` path; nginx terminates TLS and proxies to mod_verto.
- **Programmable voice** — a TwiML-compatible engine (`handlers/api_voice.lua`): Say, Play,
  Gather, Dial (Number / Sip / Client / Conference / Queue), Record, Stream, Enqueue.
  Text-to-speech is Piper, built into the image; call queues use `mod_fifo`; media
  streaming uses `mod_audio_stream`.
- **Voicemail and recordings** written to object storage (MinIO on the sandbox).
- **UCaaS API and UI** — extensions, WebRTC credentials, voicemail, conferences, chat,
  presence, documents, calendar, recordings, queues, call-flow builder.
- **Shared number inventory** — an optional read-only PostgreSQL replica
  (`docker/postgres-replica`) so the sandbox sees which numbers are allocated elsewhere
  without ever writing to the source. See
  [`docs/SHARED_DID_INVENTORY_PLAN.md`](docs/SHARED_DID_INVENTORY_PLAN.md).
- **SIP capture** — heplify + qryn + ClickHouse + Grafana, searched from the portal.

## Running the sandbox

The full procedure, the firewall table and the checks to run afterwards are in
[`docs/TEST_VM_DEPLOY.md`](docs/TEST_VM_DEPLOY.md). In short:

```bash
sudo cp /opt/revup/.env.test.example /opt/revup/.env   # then fill every REPLACE_... value
sudo docker compose -f /opt/revup/docker-compose.yml up -d --build
```

Things that are true of this stack and easy to trip over:

- **No secret has a default.** `docker compose` stops and names the variable when a
  required one is missing. No database script seeds a login: the first administrator
  comes from `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD`, and the sandbox test
  users from `scripts/sandbox/create_test_users.py`.
- **`SBC_INTERNAL_IP` is the VM's NIC (internal) address**, not `127.0.0.1`. FreeSWITCH
  listens on that address; the rest of the SIP addressing derives from it.
- **Only the UI is public** (8443, and 8080 for plain http) besides SIP, RTP and TURN.
  The API, PostgreSQL, Redis, MinIO, Grafana and the SIP-capture ports are published on
  loopback; the portal reaches the API through `/api/`.
- **911 is not routed from the sandbox** (`SANDBOX_BLOCK_911=true`): the caller hears an
  announcement. 933 reads back the configured callback number and location.
- **Updating recreates the containers and drops calls in progress.**

### Multi-VM layout

The same images also run split by role, with one compose file and one `.env` per VM:

```bash
sudo docker compose -f docker-compose.sbc.yml up -d        # SBC VM: Kamailio
sudo docker compose -f docker-compose.media.yml up -d      # Media VM: FreeSWITCH + Redis + coturn
sudo docker compose -f docker-compose.services.yml up -d   # Services VM: API + UI + SIP capture
```

Start from `.env.sbc.example`, `.env.media.example` and `.env.services.example`.

## Services (all-in-one)

| Service | Listens on | Role |
|---|---|---|
| kamailio | host network: 5060 | SBC — carrier and customer-trunk admission, rate limiting, topology hiding, carrier routing |
| freeswitch | host network: 5080 / 5090 (SIP, from/to the SBC only), 8082 (softphone WebSocket, for nginx), 8021 (Event Socket, API only), RTP 16384–49151 | Media server — forwarding, trunks, programmable voice, softphone, meeting rooms, voicemail |
| coturn | host network: 3478, 5349, relay 49160–49200 | TURN/STUN for softphone media |
| ui | **8080 / 8443** (public) | Portal (nginx + SPA); proxies `/api/`, `/ws/verto/`, `/grafana/` |
| api | 127.0.0.1:8088 | REST API, call control, softphone directory |
| postgres (+ PgBouncer) | 127.0.0.1:5432 / 6432 | Database; applications connect through PgBouncer |
| redis | 127.0.0.1:6380 | Rate counters, caches |
| minio | 127.0.0.1:9000 / 9001 | Object storage (recordings, voicemail, uploads) |
| heplify-server, qryn, clickhouse-server, grafana | 127.0.0.1:9060–9061 / 3100 / — / 3000 | SIP capture and search |
| postgres-replica (profile `replica`) | 127.0.0.1:6433 | Read-only number-inventory replica |
| sipp (profile `sipp`) | compose network only | SIP load-test runner, driven by the API |

## Tests

```bash
make test        # everything that runs without the stack
make test-lua    # FreeSWITCH Lua specs (tests/lua)
```

The Lua specs load the real routing scripts in a mocked sandbox. Kamailio and FreeSWITCH
configuration syntax can only be checked inside the containers; the commands are in
[`docs/TEST_VM_DEPLOY.md`](docs/TEST_VM_DEPLOY.md) §4. For the portal:
`cd docker/ui/app && npm run build`.

## Documentation

| Doc | Covers |
|---|---|
| [`CLAUDE.md`](CLAUDE.md) | Architecture, the sandbox safety rules, hard-won SIP lessons, gotchas |
| [`docs/TEST_VM_DEPLOY.md`](docs/TEST_VM_DEPLOY.md) | Sandbox deployment, firewall, checks |
| [`docs/UNIFIED_REMEDIATION_CONTRACTS.md`](docs/UNIFIED_REMEDIATION_CONTRACTS.md) | Contracts between the API, telephony and UI layers |
| [`docs/SHARED_DID_INVENTORY_PLAN.md`](docs/SHARED_DID_INVENTORY_PLAN.md) | Shared number inventory and the read replica |
| [`infra/replica/README.md`](infra/replica/README.md) | Standing up the read replica |
| [`docker/sipp/scenarios/README.md`](docker/sipp/scenarios/README.md) | SIP test scenarios and the runner |
| component `CLAUDE.md` files | `docker/{api,ui,freeswitch,kamailio,postgres,homer}/` |

## Working rules

- **Deploy:** push → on the VM `sudo git pull` → rebuild / restart. The repository lives
  at `/opt/revup`; every command needs `sudo`; single-line commands only.
- **`.env` is never committed.** The `.env*.example` files hold placeholders only.
- **Nothing in this repository may contain a secret, a password or an internal host name.**
