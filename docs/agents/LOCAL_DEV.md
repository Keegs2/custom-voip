# Local development

How to run the platform on one machine with `docker-compose.yml`, and how that stack differs from production.

Last checked: 2026-12-22. The API and portal path was run from a fresh clone on macOS with Docker Desktop: `cp .env.example .env`, `docker compose up -d --build postgres redis api ui`, all init scripts through 65 applied, `scripts/db/check_migrations.sql` all applied, `/health/detailed` healthy, login through the portal, and `npm run dev` against that API. The `tts` sidecar and the SIP services (FreeSWITCH, Kamailio, Homer) were not started in that run; what this guide says about them is read from the compose file, Dockerfiles and entrypoints.

## Start here

**What it does**

- `docker-compose.yml` runs every component on one machine: PostgreSQL, Redis, FreeSWITCH, Kamailio, the API, the TTS sidecar, the UI and a Homer 7 capture stack.
- It is for development only. Production uses one compose file per VM role (`docker-compose.sbc.yml`, `docker-compose.media.yml`, `docker-compose.services.yml`).
- Most API and UI work needs only five services: `postgres redis api tts ui`.
- The automated tests do not use this stack. They start their own throwaway PostgreSQL. See `docs/agents/TESTING.md`.

**Key files**

| Path | What it is for |
|---|---|
| `docker-compose.yml` | The local stack: services, ports, default env |
| `.env.example` | Copy it to `.env`. It works as is for the API and portal. |
| `docker/postgres/init/` | Schema and seed SQL, run once when the database volume is first created |
| `docker/postgres/Dockerfile` | TimescaleDB on PostgreSQL 16 image used locally |
| `docker/api/Dockerfile`, `docker/api/requirements.txt` | API image (Python 3.12, uvicorn, 4 workers) |
| `docker/ui/Dockerfile`, `docker/ui/nginx.conf` | UI image: builds the SPA, nginx serves it and proxies `/api/` to the API |
| `docker/ui/app/vite.config.ts` | UI dev server (port 5173) and its `/api/` proxy |
| `docs/LOCAL_RCF_TESTING.md` | Softphone call walkthrough on this stack |

**Commands**

```bash
# First run: create .env (see Environment for what to put in it)
cp .env.example .env

# API + UI work only (no SIP, no host networking)
docker compose up -d postgres redis api tts ui

# Everything, including FreeSWITCH (compiled from source, slow) and Kamailio
docker compose up -d

# Check
docker compose ps
curl http://localhost:8088/health

# UI dev server with hot reload, against the compose API
cd docker/ui/app && npm ci && npm run dev

# Stop (keeps data). Add -v to delete the local volumes and start from an empty database.
docker compose down
```

**Rules**

- **Never point a local `.env` at production hosts or carriers.** Local runs must not send SIP or write to the real database.
- **Never commit `.env`.** It is git-ignored and holds secrets.
- **A changed or new file in `docker/postgres/init/` does not apply to an existing volume.** Init scripts run on first initdb only. Apply the file by hand or recreate the volume.
- **`docker compose down -v` is for this local stack only.** It deletes the database volume.
- **Check the UI with `npm run build`, not `tsc --noEmit`.** See `docs/agents/TESTING.md`.

**Read next**

- Which service is on which port → [Services and ports](#services-and-ports)
- What goes in `.env` → [Environment](#environment)
- Why something works locally but not in production (or the reverse) → [How local differs from production](#how-local-differs-from-production)
- Working on the UI → [UI dev server](#ui-dev-server)
- Running the API without Docker → [Running the API alone](#running-the-api-alone)
- Logging in and creating test data → [Seed data](#seed-data)
- A service will not start → [Common failures](#common-failures)
- Placing a test call with a softphone → `docs/LOCAL_RCF_TESTING.md`
- Running tests → `docs/agents/TESTING.md` and `tests/CLAUDE.md`
- Database rules and migrations → `docs/agents/DATABASE.md` and `docker/postgres/CLAUDE.md`

## Services and ports

All from `docker-compose.yml`. "Host port" is what you use from your machine.

| Service | Container | What it is | Host port | Network |
|---|---|---|---|---|
| `postgres` | `voip-postgres` | PostgreSQL 16 + TimescaleDB, loaded from `docker/postgres/init/` | 5432 (6432 is published but nothing listens, see below) | `voip-network` |
| `redis` | `voip-redis` | Redis 7 | 6380 → container 6379 | `voip-network` |
| `freeswitch` | `voip-freeswitch` | Media server and call routing (Lua) | host network: SIP 5080 (internal profile), 5090 (external profile), ESL 8021, RTP 16384-49151 | host |
| `kamailio` | `voip-kamailio` | SBC | host network: SIP 5060 | host |
| `api` | `voip-api` | FastAPI | `${API_PORT:-8088}` → container 8000 | `voip-network` |
| `tts` | `voip-tts` | Piper text-to-speech for Visual IVR prompts | none (internal, `http://tts:5000`) | `voip-network` |
| `ui` | `voip-ui` | nginx serving the React SPA, proxies `/api/` to `api:8000` | `${UI_HTTP_PORT:-8080}` (HTTP), `${UI_HTTPS_PORT:-8443}` (self-signed HTTPS) | `voip-network` |
| `homer-db` | `voip-homer-db` | PostgreSQL 14 for Homer 7 | none | `voip-network` |
| `heplify-server` | `voip-heplify-server` | HEP capture server | 9060 (UDP and TCP), 9061 (TCP) | `voip-network` |
| `homer-webapp` | `voip-homer-webapp` | Homer 7 web UI | 9080 | `voip-network` |

Notes:

- `freeswitch` and `kamailio` use `network_mode: host`. They reach the other services through the published host ports, which is why FreeSWITCH defaults to `DB_PORT=5432` and `REDIS_PORT=6380` on `127.0.0.1`.
- FreeSWITCH config and Lua scripts are bind-mounted from `docker/freeswitch/conf` and `docker/freeswitch/scripts`. A Lua edit takes effect on the next call.
- Kamailio's config is bind-mounted as a template (`kamailio.cfg.tmpl`) and rendered by `docker/kamailio/entrypoint.sh` at container start. A config edit needs `docker compose restart kamailio`.
- The API and UI images copy their source at build time. After a code change: `docker compose up -d --build api` (or `ui`).
- Host networking exposes ports directly only on Linux. On Docker Desktop (macOS, Windows) it depends on the Desktop version and its host-networking setting. This comes from Docker's documentation, not from this repo. For SIP work a Linux host is the safe choice.

## Environment

Compose reads `.env` from the repo root. `cp .env.example .env` gives a working file for the API and portal:

- It sets `POSTGRES_*`, `REDIS_URL`, `FREESWITCH_ESL_PASSWORD` and `TEST_MODE=true`.
- It sets a development `JWT_SECRET_KEY`, which the API requires, and the three published ports.
- The SIP-only variables (`EXTERNAL_SIP_IP`, `EXTERNAL_RTP_IP`, `FREESWITCH_ESL_HOST`) are commented out. Set them when you start FreeSWITCH and Kamailio.

Variables that matter locally:

| Variable | Needed by | Local value | Why |
|---|---|---|---|
| `JWT_SECRET_KEY` | `api` | any long random string | Required. The API refuses to start without it (`docker/api/src/auth/security.py:10`). |
| `EXTERNAL_SIP_IP` | `kamailio`, `freeswitch` | your machine's LAN IP (or `127.0.0.1` for same-host tests) | Required by Kamailio's entrypoint (`docker/kamailio/entrypoint.sh:14`). Only matters when you start the SIP services. |
| `EXTERNAL_RTP_IP` | `freeswitch` | same as `EXTERNAL_SIP_IP` | Address FreeSWITCH puts in SDP. Unset falls back to `auto-nat`. |
| `API_PORT` | `api`, `freeswitch` | `8088` (default) | The host port the API is published on, and the port FreeSWITCH posts call records to. Both defaults are 8088. |
| `TEST_MODE` | `freeswitch`, `api` | `true` | FreeSWITCH plays a tone instead of bridging an RCF forward to the PSTN (`docker/freeswitch/scripts/inbound_router.lua:1305`). Compose defaults it to `false`. |
| `FREESWITCH_ESL_HOST` | `api` | `host.docker.internal` if you need ESL | Defaults to `127.0.0.1`, which inside the `api` container is the container itself. |
| `FREESWITCH_ESL_PASSWORD` | `api` | `ClueCon` (default) | Must equal FreeSWITCH's `ESL_PASSWORD`, which also defaults to `ClueCon` locally. |
| `API_CALLING_ENABLED` | `api` | leave unset | API Calling is retired. Only exactly `true` turns it on. |
| `IVR_ASSIST_ENABLED`, `TED_BASE_URL`, `TED_IVR_ASSIST_TOKEN` | `api` | leave unset | Flow assistant is off unless configured. Tests use a fake (`tests/ivr_assist_fake_ted.py`). |
| `VICTORIAMETRICS_URL` | `api` | leave unset | No VictoriaMetrics locally, so `GET /v1/metrics/calls-active` answers 503. |

Database credentials are fixed for local use by `docker/postgres/init/01_extensions.sql` (roles `freeswitch` and `api`) and match the compose defaults. They are development values. Production uses different ones, kept in each VM's `.env`.

The full list of API variables is in `docker/api/CLAUDE.md`. Production per-VM templates are `.env.sbc.example`, `.env.media.example` and `.env.services.example`.

## How local differs from production

| Topic | Local (`docker-compose.yml`) | Production |
|---|---|---|
| Layout | One machine, one compose file | 16 VMs in 3 zones, one compose file per VM role |
| PostgreSQL | Container `timescale/timescaledb:latest-pg16`, single instance | PostgreSQL on the VM host (not Docker), East primary plus replicas |
| Schema | Every file in `docker/postgres/init/` runs in name order on first initdb | Migrations are applied by hand by the owner. See `docs/agents/DATABASE.md` |
| PgBouncer | Not running. The API connects straight to `postgres:5432` | Every client goes through PgBouncer on `:6432` in transaction mode |
| Redis | One container on host port 6380 | One Redis per media VM on `127.0.0.1:6379` |
| SIP capture | Homer 7: `heplify-server` + `homer-db` + `homer-webapp` | Homer 10 tier: `heplify-server` → `qryn` → ClickHouse, viewed through Grafana |
| Troubleshooting API (`/v1/homer/*`) | No qryn or ClickHouse, so searches and ladders fail | Works against `QRYN_URL` and `CLICKHOUSE_URL` |
| Metrics | None (no VictoriaMetrics, vmagent, exporters, Grafana) | Full monitoring stack in `docker-compose.services.yml` |
| Carriers | None reachable. Use `TEST_MODE=true` or local extensions | Bandwidth and Sinch trunks |
| Sidecars | No `ops-agent`, `vm-forwarder` or `cdr-exporter` | Defined in the production compose files |
| STIR/SHAKEN | Signing off (no key mounted) | Signing on at the SBCs |
| Voicemail | KMS and bucket variables unset, so voicemail endpoints answer 503 (fail closed) | Cloud KMS + ciphertext bucket |

PgBouncer detail, because it changes what bugs you can see:

- `docker/postgres/entrypoint.sh` would start PgBouncer, but `docker/postgres/Dockerfile` copies it without setting `ENTRYPOINT`, and `docker-compose.yml` does not set one either. The container runs plain PostgreSQL.
- So code that breaks under transaction pooling (prepared statements, session state, missing `::type` casts) can pass locally and fail in production. Follow the PgBouncer rules in `docs/agents/DATABASE.md` regardless.
- The same applies to Redis: `docker/redis/docker-entrypoint.sh` (pre-loads the Lua scripts) is copied into the image but is not the entrypoint.

## UI dev server

Source: `docker/ui/app/`. Config: `docker/ui/app/vite.config.ts`.

- `npm run dev` serves the SPA on `http://localhost:5173` with hot reload.
- The browser calls `/api/...` (`docker/ui/app/src/api/client.ts:2`). The API itself has no `/api` prefix (`docker/api/src/main.py` mounts routers at `/v1/...` and `/...`).
- The dev proxy forwards `/api/` to the API and strips the `/api` prefix, as production nginx does (`docker/ui/nginx.conf`).
- The target defaults to `http://localhost:8088`, the API from `docker compose up`. Set `VITE_API_PROXY_TARGET` to use another API.

```bash
cd docker/ui/app
npm ci
# against the compose API (default host port 8088)
npm run dev
# against an API you started yourself on port 8000
VITE_API_PROXY_TARGET=http://localhost:8000 npm run dev
```

Before pushing UI changes run `npm run build` in `docker/ui/app`. It is the same command the Docker image and CI run. Rules for the UI code are in `docker/ui/CLAUDE.md`.

The built UI in the `ui` container (`http://localhost:8080`) needs no proxy setup: nginx proxies `/api/` to `api:8000` on the compose network.

## Running the API alone

Use this when you want auto-reload or a debugger. It needs PostgreSQL and Redis from the compose stack.

```bash
docker compose up -d postgres redis

cd docker/api
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

cd src
JWT_SECRET_KEY=local-dev-only-change-me \
DATABASE_URL=postgresql://api:api_secret@localhost:5432/voip \
REDIS_URL=redis://localhost:6380 \
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

- Run uvicorn from `docker/api/src`. The code imports its packages as top-level modules (`from db import ...`), the same as the image, where `/app` is `src/`.
- `DATABASE_URL` must have the form `postgresql://user:pass@host:port/db`. Anything else silently falls back to `api@postgres:6432` (`docker/api/src/db/database.py:28`).
- Redis being down does not stop the API. `/health` reports `degraded`.
- Swagger UI is at `/docs` and ReDoc at `/redoc` unless `ENABLE_DOCS=false`.
- What the API exposes and every variable it reads: `docker/api/CLAUDE.md`. How the code is organised: `docker/api/src/CLAUDE.md`.

## Seed data

A fresh local database gets this from `docker/postgres/init/`:

| What | Where it comes from |
|---|---|
| Rate table `Standard` and sample rates | `06_seed_data.sql` |
| Customer `Granite Telephony` (hybrid) | `14_granite_accounts.sql` |
| An admin user and a `user`-role user | `09_schema_users.sql:18`, `14_granite_accounts.sql`. The dev login is written in the comment at `09_schema_users.sql:18`. |
| Carrier trunk rows | The `carrier_trunks` migrations (40 and later) seed real carrier IPs. They are unreachable from a laptop, and you must not try to reach them. |

There are no RCF numbers, trunks or CDRs. Create what you need through the API as the admin:

```bash
# 1. Log in (email and password: see docker/postgres/init/09_schema_users.sql:18)
TOKEN=$(curl -s -X POST http://localhost:8088/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"<admin email>","password":"<admin password>"}' | jq -r .access_token)

# 2. Create a customer (admin only)
curl -s -X POST http://localhost:8088/v1/customers \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Local Test","account_type":"rcf"}'

# 3. Create an RCF number for it (admin only). DIDs must be full E.164.
curl -s -X POST http://localhost:8088/v1/rcf \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"customer_id":<id from step 2>,"did":"+15555550001","forward_to":"+15555550002"}'
```

- Every endpoint except `/health`, login and a few ingest paths needs the bearer token (`docker/api/src/middleware/auth.py`).
- `account_type: "api"` is rejected while API Calling is retired (`docker/api/src/routers/customers.py:243`).
- To inspect the database: `docker exec -it voip-postgres psql -U voip -d voip`.
- To apply one new migration file to an existing local volume: `docker exec -i voip-postgres psql -U voip -d voip < docker/postgres/init/NN_name.sql`.
- `scripts/test_rcf.sh` and `scripts/run_all_tests.sh` predate API authentication (no token, port 8000). They fail against the current API. Use the commands above.

## Common failures

| Symptom | Cause | Fix |
|---|---|---|
| `voip-api` restarts in a loop, log says `JWT_SECRET_KEY environment variable is required` | `.env` has no `JWT_SECRET_KEY` | Add it to `.env`, `docker compose up -d api` |
| `voip-kamailio` restarts, log says `EXTERNAL_SIP_IP must be set` | Compose passes it through with no default | Set `EXTERNAL_SIP_IP` in `.env`, or do not start Kamailio |
| A new column or table is missing | Init scripts ran only when the volume was created | Apply the file by hand (above), or `docker compose down -v` and start again |
| Connection refused on `localhost:6432` | PgBouncer is not running in the local image | Use port 5432 |
| FreeSWITCH logs CDR POST or xml_curl failures | `API_PORT` in `.env` differs from the port the API is published on | Use one value (default 8088) and recreate `api` and `freeswitch` |
| API calls that use ESL fail with connection refused | `FREESWITCH_ESL_HOST` defaults to `127.0.0.1` inside the `api` container | Set `FREESWITCH_ESL_HOST=host.docker.internal`. On Linux this name also needs an `extra_hosts` entry, which `docker-compose.yml` does not have. |
| UI dev server: every API call fails | No API is listening on the proxy target (default `http://localhost:8088`) | Start the API (`docker compose up -d postgres redis api`), or set `VITE_API_PROXY_TARGET` |
| Browser shows a CORS error from the dev server | Default `CORS_ORIGINS` is `http://localhost:8080,http://localhost:8443` | Use the Vite proxy (same origin), or add `http://localhost:5173` to `CORS_ORIGINS` |
| Troubleshooting pages show errors | No qryn or ClickHouse locally | Expected. Test that code with `tests/homer_ch_fake.py` |
| `GET /v1/metrics/calls-active` returns 503 `metrics_unavailable` | No VictoriaMetrics locally | Expected |
| Voicemail endpoints return 503 | KMS and bucket variables are unset, voicemail fails closed | Expected. The voicemail tests (`tests/test_voicemail_*.py`) run without KMS |
| `/grafana/` in the UI fails | No Grafana in the local stack | Expected |
| First `docker compose up -d` takes many minutes | FreeSWITCH is compiled from pinned source in `docker/freeswitch/Dockerfile` | Start only the services you need |
| FreeSWITCH restarts and ports stay busy | An old process still holds the host-network ports | `docker compose stop freeswitch`, kill the leftover `freeswitch` process, start again |
| Softphone cannot register or reach port 5080 on macOS | Host networking under Docker Desktop | Use a Linux host |
