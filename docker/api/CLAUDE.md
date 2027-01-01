# Platform API (`docker/api/`)

The FastAPI backend of the platform: provisioning, CDR ingest, reporting, voicemail, Visual IVR and the admin tools that the portal and TED call.

This guide is the reference for **what the API exposes and how it is configured and deployed**. How the code is organised, and the rules for changing it, are in `docker/api/src/CLAUDE.md`. Each fact lives in one of the two; the other links to it.

## Start here

**What it does**

- Serves the customer portal (`docker/ui/`) and TED (the admin tool) over REST, JSON, JWT bearer auth.
- Is the only writer to PostgreSQL. FreeSWITCH in every zone POSTs CDRs and voicemail deposits here.
- Runs in one place: the East `services` VM, container `voip-api`, host port 8088.
- Hosts three background workers inside the API process: voicemail retention, voicemail transcription (flag), Flow assistant jobs.
- A second container built from the same image, `cdr-exporter`, ships CDRs to the billing system.

**Key files**

| Path | What it is |
|---|---|
| `docker/api/Dockerfile` | Two-stage image build, runs uvicorn with 4 workers |
| `docker/api/requirements.txt` | Python dependencies |
| `docker/api/src/main.py` | App, lifespan, middleware, every router mount |
| `docker/api/src/config.py` | The two global feature flags (`API_CALLING_ENABLED`, `CDR_B_LEG_ROWS`) |
| `docker/api/src/routers/` | One file per resource; the endpoint tables below map to these |
| `docker/api/src/middleware/auth.py` | JWT middleware and the list of JWT-exempt paths |
| `docker-compose.services.yml` | Production `api`, `tts`, `cdr-exporter` services and the env they receive |
| `docker-compose.yml` | Local `api` service |
| `.env.services.example` | Template for the services VM `.env` |
| `tests/` | The API test suite (see `tests/CLAUDE.md`) |

**Commands**

```bash
# Test, from the repo root (tools, skips, CI: docs/agents/TESTING.md)
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx
# Run locally with the whole stack (docs/agents/LOCAL_DEV.md)
docker compose up -d --build api
# Deploy: the owner runs this on the services VM after `sudo git pull` in /opt/revup
sudo docker compose -f docker-compose.services.yml up -d --build api
# Check
curl -s http://127.0.0.1:8088/health/detailed
```

**Rules**

- Tenants never receive rates, costs, routing internals or exact durations. Every tenant-reachable call-data response goes through `docker/api/src/services/tenant_redaction.py`.
- Any change to CDR export content ships behind an opt-in flag, default off, with the off state byte-identical. The owner tells the billing consumer first.
- `POST /v1/cdrs/ingest` always answers 200. Anything else makes FreeSWITCH retry and storm.
- Migrations are applied by hand by the owner, before the API build that needs them. Agents never touch production.
- Every SQL parameter is explicitly cast and the pool keeps `statement_cache_size=0`. PgBouncer runs in transaction mode (`docs/agents/DATABASE.md`).
- Never log a secret, a playback token, a transcript, or TED's URL or token. This repository is public.
- A test that skipped did not run. CI fails on skips.

**Read next**

| Task | Go to |
|---|---|
| Add or change an endpoint | `docker/api/src/CLAUDE.md` → "Adding an endpoint", then add the row in [Endpoint reference](#endpoint-reference) |
| Add an environment variable | [Environment variables](#environment-variables), and pass it in both compose files |
| Add a `cdrs` column | `docker/api/src/CLAUDE.md` → "Adding a cdrs column" |
| Add a product | `docker/api/src/CLAUDE.md` → "Customer numbers" → the enrollment checklist |
| Change what a customer can see | `docker/api/src/CLAUDE.md` → "Tenant redaction" |
| Touch the CDR export | `docker/api/src/services/cdr_export/README.md` |
| Change CDR ingest | `docker/api/src/CLAUDE.md` → "cdrs.py" |
| Database rules and migrations | `docs/agents/DATABASE.md`, `docker/postgres/CLAUDE.md` |
| Run or add tests | `docs/agents/TESTING.md`, `tests/CLAUDE.md` |

---

## Runtime and deployment

| Item | Value | Source |
|---|---|---|
| Language, framework | Python 3.12, FastAPI, `ORJSONResponse` as the default response class | `docker/api/Dockerfile`, `docker/api/src/main.py` |
| Server | `uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4 --loop uvloop --http httptools` | `docker/api/Dockerfile` |
| Image | Builder stage installs into `/opt/venv`; runtime stage copies `/opt/venv` and `src/` to `/app/`; runs as user `api` (UID 1000) | `docker/api/Dockerfile` |
| Container | `voip-api`, host port 8088 → container 8000 | both compose files |
| Production host | East `services` VM only. It also holds the PG primary, PgBouncer, the UI, Homer and VictoriaMetrics | `docker-compose.services.yml` |
| Limits | 2 CPU / 2 GB (reservation 0.5 CPU / 256 MB). Local: 2 CPU / 1 GB | compose files |
| Hardening (production) | `/tmp` is a 256 MB `noexec` tmpfs; core dumps off (`ulimits.core: 0`) so voicemail plaintext never reaches disk | `docker-compose.services.yml` |
| Docker healthcheck (production) | a Python `urllib` GET of `http://127.0.0.1:8000/health` every 15 s. The local compose defines none | `docker-compose.services.yml` |
| Database | asyncpg pool → PgBouncer on the host, `host.docker.internal:6432` (`extra_hosts: host.docker.internal:host-gateway`). Local: straight to `postgres:5432` | compose files |
| Redis | Not on the services VM. `REDIS_URL` points at a media VM's Redis (`.env.services.example`). The API keeps working without it | `docker/api/src/db/redis_client.py` |

Why the API is the single write path: every zone's FreeSWITCH reads its local PG replica, so CDRs, provisioning and voicemail deposits from West and Central all POST to this one API in East.

### Dependencies (`docker/api/requirements.txt`)

| Package | Used for |
|---|---|
| `fastapi`, `uvicorn[standard]`, `uvloop`, `httptools` | Web framework and server |
| `asyncpg` | PostgreSQL driver |
| `redis` | Async Redis client |
| `pydantic` (V2), `orjson` | Validation, JSON |
| `httpx` | Outbound HTTP: Bandwidth, qryn, ClickHouse, VictoriaMetrics, the TTS sidecar, TED |
| `python-jose[cryptography]`, `passlib[bcrypt]`, `bcrypt` | JWT and password hashing |
| `python-multipart` | Form bodies (CDR ingest, IVR prompt upload) |
| `tzdata` | IANA zones for `zoneinfo` (timezone validation in `services/cdr_activity.py`) |
| `google-cloud-kms`, `google-cloud-storage`, `google-crc32c`, `cryptography` | Encrypted voicemail |
| `google-cloud-speech` (`<3`) | Voicemail transcription, imported only when a job runs |
| `numpy` (`<3`) | IVR prompt audio resampling (`services/ivr/audio.py`) |

---

## Environment variables

"Compose" says whether `docker-compose.services.yml` passes the variable to the `api` container. A variable the code reads but compose does not pass can only be set by editing the compose file.

### Core

| Variable | Default in code | Compose | Purpose |
|---|---|---|---|
| `DATABASE_URL` | `postgresql://api:api_secret@postgres:6432/voip` | yes | PgBouncer connection string. Parsed by a regex in `db/database.py`; a URL that does not match falls back to the default silently |
| `REDIS_URL` | `redis://redis:6379` | yes | Redis. Unreachable → cache calls become no-ops |
| `JWT_SECRET_KEY` | none, required | yes | HS256 signing key. The API fails at import without it (`auth/security.py`) |
| `JWT_EXPIRE_MINUTES` | `480` | no | Session token lifetime |
| `CORS_ORIGINS` | `http://localhost:8080` | yes | Comma-separated allowed origins |
| `ENABLE_DOCS` | `true` | yes | `false` removes `/docs` and `/redoc` |
| `FREESWITCH_ESL_HOST` | empty | yes | East FS-1's VPC IP. ESL is pinned to that node: ESL-backed reads fail while it is down (`PRODUCTION_ARCHITECTURE.md` §12 #3) |
| `FREESWITCH_ESL_PORT` / `FREESWITCH_ESL_PASSWORD` | `8021` / `ClueCon` | yes | Event Socket. The password must match the FreeSWITCH container's `ESL_PASSWORD` |
| `SBC_PROXY_IP` | `127.0.0.1` | yes | Bridge target `services/esl_client.py::originate_call` builds. Only reachable through the retired `/v1/calls`; keep it set for a re-enable |
| `TEST_MODE` | unset | yes (`false`) | `true` makes ESL originate use `loopback/` instead of `sofia/external/` |
| `BANDWIDTH_API_CLIENT_ID` / `_CLIENT_SECRET` | empty | yes | Bandwidth Numbers API OAuth2 credentials. Unset → `POST /v1/numbers/sync` answers 503 |
| `BANDWIDTH_ACCOUNT_ID` / `BANDWIDTH_SIP_PEER_ID` | `9900717` / `1162116` | yes | Bandwidth account and SIP peer |

### Feature flags

| Variable | Default | Compose | Meaning |
|---|---|---|---|
| `API_CALLING_ENABLED` | off | yes | On only when exactly `true` (trimmed, any case; `1`/`yes`/`on` are off). See [API Calling](#api-calling-retired) |
| `CDR_B_LEG_ROWS` | on | no | Off only when exactly `false`. On: a carrier B-leg CDR inserts its own `leg='B'` row. The per-zone switch is FreeSWITCH `log-b-leg`, not this |
| `VOICEMAIL_RETENTION_ENABLED` | on | no | `false` stops the retention worker |
| `VOICEMAIL_TRANSCRIPTION_ENABLED` | off | yes | On only when exactly `true`. Starts the transcription worker in every uvicorn worker |
| `IVR_ASSIST_ENABLED` | off | yes | On only when exactly `true`. See [Flow assistant](#visual-ivr-flow-assistant) |

### Shared-secret ingest tokens

| Variable | Compose | Who sends it | Unset means |
|---|---|---|---|
| `INGEST_SHARED_SECRET` | yes | FreeSWITCH, header `X-Ingest-Secret`, on `/v1/voicemail/fs/*`. At least 32 characters | every call 503 (fail closed) |
| `CARRIER_STATUS_TOKEN` | yes | The ops-agent carrier monitor on each SBC, as a bearer token on `POST /v1/carrier-status/report` | every report 401 (fail closed) |
| `LIVE_TRUNK_STATS_TOKEN` | yes | The ops-agent trunk feeder on each SBC, bearer on `POST /v1/live-trunk-stats/report`. A different value from the one above | every report 401 (fail closed) |

### Encrypted voicemail

| Variable | Default | Purpose |
|---|---|---|
| `VOICEMAIL_KMS_PROVIDER` | `gcpkms` | Key provider. `local` is for dev and CI and needs `VOICEMAIL_ALLOW_LOCAL_KMS=true` plus `VOICEMAIL_LOCAL_MASTER_KEY`; production compose passes neither |
| `VOICEMAIL_KMS_PROJECT` / `_LOCATION` / `_KEYRING` | required / `us-east1` / `voicemail-prod` | Keyring with one key `vm-cust-<id>` per customer. Missing or invalid → voicemail endpoints 503 |
| `VOICEMAIL_BUCKET` | `voip-voicemail` | GCS bucket. Ciphertext only |
| `VOICEMAIL_STORAGE` | `gcs` | Storage backend; not passed by compose, so production always uses `gcs` |
| `VOICEMAIL_IMPERSONATE_SA` | unset | Optional service account to impersonate |
| `GOOGLE_APPLICATION_CREDENTIALS` | unset | Optional credentials file; otherwise the VM's attached service account |
| `VOICEMAIL_PLAYBACK_SECRET` | required for playback | HS256 key for 120 s playback URLs. At least 32 characters and different from `JWT_SECRET_KEY`, else 503. Also signs IVR prompt playback tokens |
| `VOICEMAIL_SPOOL_PRIVATE_KEY_B64` | unset | Base64 of 1 to 4 PEM RSA private keys (3072-bit or larger) that open voicemail sealed on a media VM during an East outage. Unset → `POST /v1/voicemail/fs/deposit-sealed` 503 and the forwarders keep retrying. Lives only on the services VM (`docs/VOICEMAIL_OUTAGE_RESILIENCE.md`, `docker/vm-forwarder/CLAUDE.md`) |

All of these except `VOICEMAIL_STORAGE`, `VOICEMAIL_ALLOW_LOCAL_KMS` and `VOICEMAIL_LOCAL_MASTER_KEY` are passed by production compose.

### Voicemail transcription (`docs/VOICEMAIL_TRANSCRIPTION_PLAN.md`)

| Variable | Default | Purpose |
|---|---|---|
| `VOICEMAIL_STT_PROJECT` | = `VOICEMAIL_KMS_PROJECT` | Project billed for recognition |
| `VOICEMAIL_STT_LOCATION` | `us` | Only `us` is accepted. Anything else → transcription unavailable and an ERROR |
| `VOICEMAIL_STT_MODEL` | `telephony` | `telephony` or `chirp_3` (`chirp_3` stores a NULL confidence) |
| `VOICEMAIL_STT_CONCURRENCY` | `1` | Jobs per worker process, 1 to 4 |
| `VOICEMAIL_STT_DAILY_MINUTES_CAP` | `1000` | Rolling 24 h cap on billed minutes. At the cap no job is claimed; they stay `pending` |
| `VOICEMAIL_TRANSCRIPTION_POLL_S` | `10` | Worker tick, 2 to 60 s |
| `VOICEMAIL_STT_PROVIDER`, `VOICEMAIL_STT_FAKE_MODE`, `VOICEMAIL_STT_FAKE_TEXT` | dev and CI only, not in compose | `VOICEMAIL_STT_PROVIDER=fake` selects the in-process fake. Refused unless `VOICEMAIL_ALLOW_LOCAL_KMS=true` and `ENV`/`ENVIRONMENT` is not `production` |
| `GOOGLE_SDK_PYTHON_LOGGING_SCOPE`, `GRPC_TRACE` | must stay unset | Client debug logging could dump audio or transcripts. If either is set, transcription is unavailable |

### Visual IVR and Flow assistant

| Variable | Default | Purpose |
|---|---|---|
| `IVR_TTS_URL` | `http://tts:5000` | The text-to-speech sidecar (`docker/tts/CLAUDE.md`). Used to render prompts and previews, never on the call path. Unreachable → TTS create, preview and voices 503; uploads keep working |
| `IVR_TTS_TIMEOUT_S` | `30` | Per render, clamped 2 to 120 s |
| `TED_BASE_URL` | unset | TED's public base URL. `https://` only; plain `http://` only for a loopback or single-label host. Never logged |
| `TED_IVR_ASSIST_TOKEN` | unset | Secret sent as `X-TED-Trigger-Token`. `.env` only, never logged or returned |
| `IVR_ASSIST_DAILY_PER_CUSTOMER` | `40` | Jobs per customer per UTC day (clamped 1 to 100000) |
| `IVR_ASSIST_TED_TIMEOUT_SECONDS` | `60` | Per TED call, clamped 5 to 90 s |

### Metrics, traces, tuning

| Variable | Default | Compose | Purpose |
|---|---|---|---|
| `VICTORIAMETRICS_URL` | `http://victoriametrics:8428` | yes | Read by `GET /v1/metrics/calls-active`. Down or slower than 5 s → that endpoint 503 |
| `QRYN_URL` | `http://qryn:3100` | no | Homer trace search (LogQL) |
| `CLICKHOUSE_URL` / `CLICKHOUSE_DB` | `http://clickhouse-server:8123` / `qryn` | no | Homer leg fetch and the number index. Read at import in `routers/homer.py` |
| `REPORT_STATEMENT_TIMEOUT_MS` | `15000` | no | Reports statement timeout, clamped 1000 to 60000 |
| `CDR_ACTIVITY_STATEMENT_TIMEOUT_MS` | `8000` | no | `/v1/cdrs/activity` statement timeout, clamped 1000 to 30000 |
| `SIPP_SERVICE_URL` | empty | no | SIPp runner URL. Empty → `POST /v1/sipp/run` 503 |

The `cdr-exporter` container has its own `CDR_EXPORT_*` variables: `docker/api/src/services/cdr_export/README.md`.

Removed: the payments-demo variables (`PAYMENTS_DEMO_*`, `PAYMENT_PROVIDER`, `AUTO_RECHARGE_MAX_FAILURES`). Nothing reads them; delete them from any `.env`.

---

## Feature states

Flag state on the live VMs cannot be read from this repository. "Gate" names where to look.

| Feature | State in the code | Gate |
|---|---|---|
| RCF | LIVE (GA) | none |
| SIP Trunking | LIVE call path; the customer `/trunks` portal page is a placeholder | none in the API |
| Encrypted voicemail | LIVE since 2026-10-23 | `customers.voicemail_enabled`; KMS variables set |
| Voicemail transcription | Built, flag-gated | `VOICEMAIL_TRANSCRIPTION_ENABLED` and a per-mailbox admin opt-in |
| Voicemail East-outage path | Built 2026-10-25 | `VOICEMAIL_SPOOL_PRIVATE_KEY_B64` set |
| Visual IVR | API routes always mounted; built 2026-10-25 | `customers.ivr_enabled`; the call path is gated by `IVR_ENABLED` on the media VMs |
| Flow assistant | Built 2026-10-25, off by default | `IVR_ASSIST_ENABLED`, TED variables, `customers.ivr_assist_enabled` |
| Fleet active-calls series | Built 2026-11-25 (`GET /v1/metrics/calls-active`) | VictoriaMetrics reachable |
| Homer number index | LIVE 2026-11-03 | `GET /v1/homer/search/capabilities` reports coverage |
| API Calling | Retired 2026-09-23, code kept | `API_CALLING_ENABLED` |
| Payments demo | Removed 2026-09 | none |
| SIPp runner | Not deployed | `SIPP_SERVICE_URL` |
| xml_curl dynamic config | Not used; `/freeswitch/*` always answers "not found" | none |

---

## Authentication and roles

Every request needs `Authorization: Bearer <session JWT>` unless its path is exempt. The JWT comes from `POST /v1/auth/login` and lasts 8 hours.

**JWT claims:** `sub` (user id), `email`, `role`, `customer_id`, `typ` (`session`). A token whose `typ` is not `session` is rejected everywhere.

**Disabled users:** after the token checks, the middleware re-reads `users.status`. A disabled or deleted user gets 401 within 30 s. If the database cannot answer, this one check fails open. Detail: `docker/api/src/CLAUDE.md` → "user_status.py".

**Roles**

| Role | Who | Can do |
|---|---|---|
| `admin` | Platform staff | Everything, across customers |
| `support` | Platform staff, read-only | A whitelist of reads across customers; 403 on every write |
| `user` | Tenant | Read and write its own customer |
| `readonly` | Tenant | Read its own customer; 403 on every mutation |

**Auth labels used in the endpoint tables**

| Label | Dependency | Meaning |
|---|---|---|
| Admin | `require_admin` | `admin` only |
| Staff | `require_support_or_admin` | `admin` or `support` |
| User | `get_current_user` | Any signed-in user |
| Tenant | `get_customer_filter` | Admin sees all; everyone else is forced to their own customer. Another customer's object → 404, never 403 |
| Tenant+support | `get_support_read_filter` | As Tenant, but `support` also sees all |
| Writer | `require_writer` (+ Tenant) | `admin` and `user`. `readonly` and `support` → 403 |
| Token | none | A short-lived `?t=` playback token checked in the router |
| Ingest secret | `require_ingest_secret` | `X-Ingest-Secret` header |
| Bearer token | none | A shared bearer token checked in the router (not a JWT) |
| None | none | No authentication |

**JWT-exempt paths** (`docker/api/src/middleware/auth.py`)

| Path | Method | What authenticates it instead |
|---|---|---|
| `/`, `/health`, `/health/detailed`, `/docs`, `/redoc`, `/openapi.json` | any | nothing |
| `/auth/login`, `/v1/auth/login` | any | the credentials in the body |
| any | `OPTIONS` | nothing (CORS preflight) |
| `/freeswitch/*` | any | nothing; reached over the internal network only |
| `…/cdrs/ingest`, `…/cdrs/ingest/bulk` | any | nothing; reached over the internal network only |
| `/v1/onboarding`, `/onboarding` | `POST` only | nothing (public intake form) |
| `…/carrier-status/report`, `…/live-trunk-stats/report` | `POST` only | shared bearer token |
| `/v1/voicemail/fs/*`, `/voicemail/fs/*` | any | `X-Ingest-Secret` |
| `/(v1/)voicemail/(messages\|greetings)/<id>/audio` | `GET`, `HEAD` | playback token |
| `/(v1/)ivr/prompts/<id>/audio` | `GET`, `HEAD` | playback token |
| `/ws/*` | any | exempted in the middleware, but no WebSocket route exists on this branch |

---

## Endpoint reference

Every router is mounted twice: at `/v1/<prefix>` (canonical) and `/<prefix>` (legacy). The tables show the `/v1` form. Exceptions: `/`, `/health*` and `/freeswitch/*` exist only without `/v1`.

Every response carries `X-Response-Time-Ms`.

### Health and docs

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/` | None | API name and version |
| `GET` | `/health` | None | Always 200. `{"status": "healthy"\|"degraded", "checks": {api, database, redis}}` |
| `GET` | `/health/detailed` | None | Per-component status with error text, plus `schema` |
| `GET` | `/docs`, `/redoc` | None | Dark-themed Swagger UI and ReDoc, only when `ENABLE_DOCS=true` |

- `schema` reports whether `cdrs` has every column the ingest INSERT needs (`db/schema_check.py`). When a migration is missing it names the exact `psql` command to run.
- `/health` deliberately leaves `schema` out, so a missing migration never makes Docker restart the API.

### Auth (`routers/auth.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/auth/login` | None | Returns a JWT |
| `GET` | `/v1/auth/me` | User | Current user |
| `PUT` | `/v1/auth/me` | User | Update own name or password |
| `GET` | `/v1/auth/team` | User | Users of the caller's own customer (scope from the JWT only; no customer → `[]`) |
| `POST` | `/v1/auth/register` | Admin | Create a user |
| `GET` | `/v1/auth/users` | Admin | List all users |
| `PUT` | `/v1/auth/users/{user_id}` | Admin | Update a user |
| `DELETE` | `/v1/auth/users/{user_id}` | Admin | Delete a user |

Login does not reveal which accounts exist:

- Unknown email and wrong password both return the same 401 `Invalid email or password`.
- Only the correct password on a disabled account returns 403 `Account is disabled`.

### Customers (`routers/customers.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/customers` | Tenant+support | List (filters: `status`, `account_type`). A tenant gets only its own row |
| `POST` | `/v1/customers` | Admin | Create |
| `GET` | `/v1/customers/me` | User | Own record plus `counts` |
| `GET` | `/v1/customers/me/billing` | User | Own plan line items |
| `GET` | `/v1/customers/{id}` | Admin | One customer |
| `GET` | `/v1/customers/{id}/billing` | Admin | That customer's plan line items |
| `PUT` | `/v1/customers/{id}` | Admin | Update |
| `DELETE` | `/v1/customers/{id}` | Admin | Delete, cascading, one transaction |
| `GET` | `/v1/customers/{id}/balance` | Admin | Balance and credit |
| `POST` | `/v1/customers/{id}/credit` | Admin | Add credit |

- `account_type`: `rcf`, `trunk`, `hybrid` (RCF + SIP Trunking), `ucaas`. `api` → 422 while API Calling is retired.
- `traffic_grade`: `enterprise` (all carriers by zone priority) or `premium` (Tier 1 carriers first). Staff only; never returned to tenants.
- **Account numbers** (migration 66): `macnum`, `parent_macnum`, `salesforce_account_id`, `connectwise_account_number`, `connectwise_company_id`. Each is a string or null. Staff only; never returned to tenants.
  - The staff list, `GET /{id}`, `POST` and `PUT` always return all five keys, null when empty. TED reads a missing key as "not supported".
  - MACNUMs: 1 to 8 digits, stored padded to 8, not all zeros. Salesforce ID: exactly 18 letters or digits, case kept. ConnectWise fields: at most 64 characters. Outer spaces are trimmed. Anything else, a JSON number included, is a 422.
  - `PUT`: not sent = unchanged; `null` or `""` = cleared. Every other field still ignores `null`.
- A tenant's customer record is the allowlist `{id, name, account_type, status, ucaas_enabled, created_at}`.
- `/me` `counts` = `{rcf, api_dids, trunks, numbers: {total, by_product}}`.
  - `numbers` covers every product the account owns, read from `number_routing`. Zero-count products are omitted.
  - `api_dids` is `0` while API Calling is retired, and always `0` for a tenant.
- `DELETE` answers 409 for a customer that still has voicemail ("Erase their voicemail first").

### RCF (`routers/rcf.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/rcf` | Tenant | List. Non-admins: the `customer_id` param is ignored |
| `POST` | `/v1/rcf` | Admin | Create (provisioning) |
| `GET` | `/v1/rcf/{did}` | Tenant | One number |
| `PUT`, `PATCH` | `/v1/rcf/{identifier}` | Writer | Update by id or DID. `PATCH` is an alias of `PUT` |
| `DELETE` | `/v1/rcf/{identifier}` | Admin | Delete by id or DID |

- `max_channels` is admin-only on update.
- A tenant `forward_to` that is a 3 to 6 digit extension → 422 `Use a 10-digit US number or E.164.` Admins may still set one, but FreeSWITCH treats only `10xx` as a local extension.
- Customers release a number through `POST /v1/numbers/{did}/request-release`, not by deleting it.

### SIP trunks (`routers/trunks.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/trunks` | Tenant+support | List (filters: `customer_id`, `enabled`) |
| `POST` | `/v1/trunks` | Admin | Create |
| `GET` | `/v1/trunks/call-paths` | User | Call path packages (list prices) |
| `GET` | `/v1/trunks/{id}` | Tenant | Detail |
| `PUT` | `/v1/trunks/{id}` | Admin | Update |
| `DELETE` | `/v1/trunks/{id}` | Admin | Delete a disabled trunk |
| `PUT` | `/v1/trunks/{id}/call-paths` | Admin | Assign a call path package |
| `GET` | `/v1/trunks/{id}/ips` | Tenant | List auth IPs |
| `POST` | `/v1/trunks/{id}/ips` | Writer | Add an auth IP |
| `DELETE` | `/v1/trunks/{id}/ips/{ip_id}` | Writer | Remove an auth IP |
| `GET` | `/v1/trunks/{id}/dids` | Tenant | List trunk DIDs |
| `POST` | `/v1/trunks/{id}/dids` | Admin | Assign a DID |
| `DELETE` | `/v1/trunks/{id}/dids/{trunk_did_id}` | Admin | Remove one trunk DID |
| `GET` | `/v1/trunks/{id}/stats` | Tenant | Live channels (ESL) plus last-hour CDR totals |

- **Auth IP body:** one IPv4 or IPv6 host address, stored canonical. A CIDR, a zone suffix or junk → 422. `description` at most 100 characters. Duplicate → 409.
  - Why no ranges: Kamailio matches `ip_address = '$si'` and FreeSWITCH routes to `host(ip_address)`, so a range would never authenticate.
- **`DELETE /v1/trunks/{id}`** (TED contract C1):
  - 409 `Disable the trunk before deleting it` while enabled; 404 unknown.
  - One transaction removes `trunk_dids`, `trunk_auth_ips`, `live_trunk_stats` and the trunk. The `live_trunk_stats` delete needs migration 63's grant and is skipped without it.
  - Each former DID's pool row becomes `reserved` for the trunk's customer. A row that names another product, or is porting, suspended or release-requested, is left alone.
  - Returns `{status, trunk_id, customer_id, reserved_dids, removed_ips}`.
- **`DELETE …/dids/{trunk_did_id}`** (C2): 404 `Trunk not found` or `Trunk DID not found`, never a bare `Not Found` (TED reads that as "route not deployed"). Returns `{status, trunk_id, did}`.
- **Stats for a tenant:** `avg_duration_minutes`, no cost.

### CDRs (`routers/cdrs.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/cdrs/ingest` | None | FreeSWITCH `mod_json_cdr` webhook. Always 200 |
| `POST` | `/v1/cdrs/ingest/bulk` | None | JSON array, at most 1000 CDRs. Tallies `ok`, `duplicate`, `error`, `b_leg` |
| `GET` | `/v1/cdrs` | Tenant+support | Query with filters. Default window: last 24 h |
| `GET` | `/v1/cdrs/summary` | Tenant+support | Totals by day, hour or destination. Same filters |
| `GET` | `/v1/cdrs/activity` | Tenant+support | Zero-filled KPIs and series for 24h, 7d, 30d, 90d, bucketed in `tz` |
| `GET` | `/v1/cdrs/{uuid}` | Tenant+support | One CDR with RTP quality |
| `GET` | `/v1/cdrs/{call_id}/attestation` | Tenant+support | STIR attestation of one call |
| `POST` | `/v1/cdrs/{uuid}/rate` | Admin | Run `rate_cdr()` on one CDR |

- **Ingest body:** `application/json`, `x-www-form-urlencoded` (mod_json_cdr encode-values mode) or a raw body. Duplicates are dropped by `uuid`.
- **One row per call.** Lists, totals and summaries count `leg IS DISTINCT FROM 'B'`.
- **Filters on `/v1/cdrs` and `/summary`:**
  - `product_type=all` or empty means every product.
  - `number=` is the customer's number on the call (inbound destination or outbound caller id), any phone format. Junk → 422 `number must be a phone number`.
  - Staff only: `leg=calls|all|b` (default `calls`) and `call_id=<A uuid>`, which returns every leg of that call, ignores the date window and caps the page at 50. Tenants: both are ignored.
  - Ignored for tenants: `rated_only`, `sbc_id`, `zone`.
- **`/activity`:** `product_type` omitted means `rcf` (the RCF console); `all` or empty means every product. Tenants see whole minutes only.
- **Tenant rows** are rebuilt from an allowlist. Staff rows add `leg`, `call_id`, `leg_attempt` and the full quality set.
- **`GET /v1/cdrs/{uuid}`** adds `quality_by_direction: {caller_audio, callee_audio}`. A B-leg uuid is a 404 for a tenant.
- **STIR fields on every CDR-shaped response:** `stir_attestation` (intent), `stir_eff_actual` and `stir_outcome` (what went on the wire), `stir_badge` (actual when present, else intent) and `stir_badge_source` (`actual`, `intent` or null).
- **Deploy order:** apply migrations 47, 48 and 50 before the API build that binds them. Without 48 the list, summary and report endpoints error, because they filter on `leg`.

Ingest internals (leg detection, tiers, `sip_code`, node attribution): `docker/api/src/CLAUDE.md` → "cdrs.py".

### Reports (`routers/reports.py`)

Customer reporting over `cdrs`. Whole minutes only; no costs, seconds or internals. Contract: `docs/CUSTOMER_REPORTING_DESIGN.md`.

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/reports/overview` | Totals, previous period, quality grade, busiest day and hour, missed reasons |
| `GET` | `/v1/reports/trend` | Zero-filled day, week or month buckets |
| `GET` | `/v1/reports/numbers` | Per-number totals for the customer's numbers, every product (max 500) |
| `GET` | `/v1/reports/calls` | Paginated call list |
| `GET` | `/v1/reports/calls.csv` | Streaming CSV, capped at 100,000 rows; `X-Report-Truncated` says whether it was cut |
| `GET` | `/v1/reports/my-numbers` | The customer's numbers: `{numbers: [{number, name, product, enabled, forwards_to}]}`. Also the dashboard's numbers card |

- **Auth:** Tenant+support on all six. Tenants are forced to their own customer.
- **Staff** must pass `customer_id` or `all_customers=true`.
  - Both → 422 "Pick one customer or all customers, not both."
  - `all_customers=true` with `numbers` → 422 "Number filters need one customer."
- **All customers:** `/overview` and `/trend` keep their shape. `/numbers`, `/calls` and `/my-numbers` rows add `customer_id` and `customer_name`. The CSV gains a leading `Customer` column. Unattributed CDRs (`customer_id = 0`) are excluded.
- **One customer:** staff and tenants get the same redacted shape. The SQL and responses are pinned by sha256 in `tests/test_reports.py`.
- A call a mailbox answered is `answered`, labelled "Answered by voicemail".
- A query that runs past the statement timeout → 503 "try a shorter date range".

"The customer's numbers" on every surface is one definition: `docker/api/src/services/customer_numbers.py` over the `number_routing` view (`docker/api/src/CLAUDE.md` → "Customer numbers").

### Search (`routers/search.py`, Admin)

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/search/did` | DIDs across every product, from `number_routing` |
| `GET` | `/v1/search/did/{did}/calls` | Call history of one DID |
| `GET` | `/v1/search/user` | Users by name or email |
| `GET` | `/v1/search/user/by-customer/{id}` | Users of one customer |

`details` per product: rcf, api and trunk keep their historical keys; voicemail is `{label, mailbox_id, enabled}`; any other product is `{name, enabled}`.

### Number inventory (`routers/number_inventory.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/numbers/inventory` | Admin | The DID pool, filtered and paginated |
| `GET` | `/v1/numbers/stats` | Admin | Pool counts by status, product, state, carrier |
| `GET` | `/v1/numbers/owned` | Admin | Owned-number counts from `number_routing` |
| `GET` | `/v1/numbers/subscribers` | Admin | Every routed number with its pool row and drift kind (TED contract C3) |
| `GET` | `/v1/numbers/drift` | Admin | Routed numbers versus the pool (C4) |
| `POST` | `/v1/numbers/sync` | Admin | Pull Bandwidth's TN list into the pool |
| `POST` | `/v1/numbers/reconcile` | Admin | Reconcile the pool against product tables, without calling Bandwidth |
| `POST` | `/v1/numbers/add` | Admin | Manual intake of 1 to 500 DIDs |
| `PUT` | `/v1/numbers/{did}/carrier-trunk` | Admin | Attach or clear a DID's carrier trunk |
| `POST` | `/v1/numbers/{did}/assign` | Admin | Assign to a customer; creates the product record |
| `POST` | `/v1/numbers/{did}/unassign` | Admin | Unassign; removes the product record |
| `GET` | `/v1/numbers/available` | User | Browse available DIDs |
| `GET` | `/v1/numbers/my` | Tenant | The customer's numbers, with `status` |
| `POST` | `/v1/numbers/{did}/request` | `user` role only | Reserve a number for admin review |
| `POST` | `/v1/numbers/{did}/request-release` | Writer | Ask to release an assigned DID |
| `POST` | `/v1/numbers/{did}/cancel-release` | Writer | Withdraw or deny a release request |

- **Pool versus owned.** `did_inventory` is the pool and can lag provisioning. `number_routing` is what calls actually route on. `/owned` reads the second and is never page-capped.
- **Carrier of a pool row** = `COALESCE(d.carrier, trunk's carrier, 'bandwidth')`. The `carrier=` filter matches the same expression.
- **`/sync`** manages only rows with `source='bandwidth_sync'`. Manually added rows never appear in `removed` and are never overwritten.
- **`/add`** body `{dids, carrier, carrier_trunk_id?, notes?}`:
  - `carrier` is required and must have at least one enabled `carrier_trunks` row, else 404 "unknown carrier".
  - `carrier_trunk_id` must belong to that carrier and be enabled, else 422.
  - Rows land `available`, `source='manual'`.
  - Returns exactly `{added, skipped_existing, invalid, count}` (TED codes against it).
- **`/assign` by `product_type`:**
  - `api` → 422 while API Calling is retired.
  - `voicemail` (+ optional `label`) creates a mailbox; `product_ref_id` is the mailbox id.
  - `ivr` (+ optional `name`) creates an `ivr_numbers` row and sets `customers.ivr_enabled=true` if it was false. 409 when `number_routing` already routes the DID.
- **`/unassign`** deletes a voicemail DID's mailbox, or an IVR DID's `ivr_numbers` row (the customer's flows stay).
- **`/subscribers`** query: `customer_id`, `product_type` (`rcf|trunk|api|voicemail|ivr`, else 422), `q` (3 or more digits, else 422), `drift_only`, `limit` 1 to 500, `offset`.
- **`/drift`** kinds, in evaluation order: `duplicate_product`, `subscriber_not_in_pool`, `subscriber_pool_not_assigned`, `orphan_pool_assignment`, `customer_mismatch`, `product_mismatch`, `ref_mismatch`.
  - One statement, so the snapshot is consistent.
  - `reserved` alone is not drift.
  - `summary` always lists all seven kinds, zeros included.
- **`/my` for a tenant:** `{did, product_type, status, city, state, assigned_at, customer_id, customer_name}`. No `notes` (the staff audit trail) and no api rows.
- **`/request`:** the body is optional; none, `{}` or `{notes}` is an `rcf` request. `readonly` and staff → 403.
- **Release workflow:** a customer cannot unassign.
  1. Customer: `request-release` moves `assigned` to `release_requested` (409 if not `assigned`).
  2. Admin approves with `unassign`, or denies with `cancel-release` (back to `assigned`).

### Voicemail (`routers/voicemail.py`)

Contract: `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §4 and §5.

Scope: an admin picks the customer with `customer_id`; a tenant sees its own customer (another customer's object → 404); `readonly` may read and play; `support` → 403. "Admin" below means `admin` only.

**Mailboxes and messages**

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/voicemail/summary` | Tenant | `{enabled, mailbox_count, unread_count, can_manage, transcription_available}` |
| `GET` | `/v1/voicemail/mailboxes` | Tenant | List |
| `POST` | `/v1/voicemail/mailboxes` | Admin | Create on an `available` DID → 201 |
| `GET` | `/v1/voicemail/mailboxes/{id}` | Tenant | One mailbox |
| `PATCH` | `/v1/voicemail/mailboxes/{id}` | Writer | Label, timezone, greeting; admin-only fields below |
| `DELETE` | `/v1/voicemail/mailboxes/{id}` | Admin | 204; deletes its transcripts at once |
| `PUT` | `/v1/voicemail/mailboxes/{id}/pin` | Writer | 4 to 10 digit PIN → 204 |
| `GET` | `/v1/voicemail/available-numbers` | Admin | `[{did, city, state}]` |
| `GET` | `/v1/voicemail/mailboxes/{id}/messages` | Tenant | `?folder=inbox\|saved\|trash` → `{items, total, unread}`, newest first |
| `PATCH` | `/v1/voicemail/messages/{id}` | Writer | Read and saved flags |
| `DELETE` | `/v1/voicemail/messages/{id}` | Writer | Move to trash |
| `POST` | `/v1/voicemail/messages/{id}/restore` | Writer | Out of trash |
| `DELETE` | `/v1/voicemail/messages/{id}/purge` | Writer | Delete object then row → 204 |
| `POST` | `/v1/voicemail/customers/{id}/crypto-erase` | Admin | Body `{confirm: "ERASE <id>"}`. Destroys the customer's key |

**Audio and greetings**

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/voicemail/messages/{id}/playback-token` | Tenant (incl. readonly) | `{url, expires_in: 120}`; marks the message read |
| `GET`, `HEAD` | `/v1/voicemail/messages/{id}/audio?t=` | Token | `audio/wav`, Range supported, `no-store` |
| `GET` | `/v1/voicemail/mailboxes/{id}/greetings` | Tenant | List |
| `POST` | `/v1/voicemail/mailboxes/{id}/greetings` | Writer | Raw `audio/wav` upload, at most 5 MB and 120 s → 201 |
| `DELETE` | `/v1/voicemail/greetings/{id}` | Writer | 204; an active greeting falls back to the standard one |
| `POST` | `/v1/voicemail/greetings/{id}/playback-token` | Tenant | `{url, expires_in}` |
| `GET`, `HEAD` | `/v1/voicemail/greetings/{id}/audio?t=` | Token | As message audio |

**Transcription**

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/voicemail/messages/{id}/transcript` | Tenant (incl. readonly) | Status and, when `done`, the text |
| `POST` | `/v1/voicemail/messages/{id}/transcript/retry` | Writer (`force`: Admin) | 202 `{message_id, status: "pending"}` |
| `GET` | `/v1/voicemail/mailboxes/{id}/transcript-snippets?ids=` | Tenant | At most 50 ids → `{items, unavailable}`. Never 5xx |
| `POST` | `/v1/voicemail/mailboxes/{id}/transcripts/backfill` | Admin | 202 `{queued}`; newest 200 messages |
| `GET` | `/v1/voicemail/transcription/status` | Admin | Queue counts, billed minutes, config problems |
| `POST` | `/v1/voicemail/transcription/requeue` | Admin | `{error_code?, limit?}` → `{requeued}` |

**FreeSWITCH-facing** (JWT-exempt, `X-Ingest-Secret`)

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/voicemail/fs/mailbox/{id}` | Is the mailbox accepting, and which greeting |
| `GET` | `/v1/voicemail/fs/greetings/{id}/audio` | Plaintext greeting WAV for playback to the caller |
| `POST` | `/v1/voicemail/fs/deposit` | Raw WAV plus `X-VM-Meta` → `{"status": "stored", "message_id": N}` |
| `POST` | `/v1/voicemail/fs/deposit-sealed` | A sealed blob from a media VM's spool, with its original time |

Notes:

- **Failing closed.** A KMS or config problem → 503, never plaintext and nothing committed.
- **Create** answers 409 when the DID is taken.
- **Admin-only mailbox fields:** `status`, `transcription_enabled`, `transcription_language` (`en-US`, `es-US`, `fr-CA`). A non-admin sending a transcription field → 403. Turning transcription on while it is unavailable → 409.
- **Every message** carries `transcript: {status, confidence}`. Listing never decrypts.
- **Transcript read:**
  - Text is returned only after an audit row is committed; an audit failure → 503.
  - `model` is returned to admins only (it hints at the vendor).
  - It does not mark the message read.
- **Retry** answers 409 with a sentence when transcription is unavailable, the mailbox is off, the message is trashed, a job is running or it is already done.
- **`deposit-sealed` answers:** 201 stored, 200 duplicate, 410 dropped (audited), 422 bad blob, 503 retry later.
- **Requeue `error_code`** must be one a failed row can carry, else 422:
  - transient: `stt_unavailable`, `stt_timeout`, `decrypt_unavailable`, `seal_unavailable`, `db`, `lease_expired`, `internal`
  - permanent: `stt_rejected`, `bad_wav`, `integrity`, `key_destroyed`, `message_gone`

### Visual IVR (`routers/ivr.py`, `routers/ivr_assist.py`)

Contract: `docs/IVR_INTERFACES.md` §8.2 and §8.3. Flow assistant: `docs/IVR_ASSIST_INTERFACES.md` §5.

Scope: an admin passes `?customer_id=` (an admin token with no customer and no param → 400 `customer_id required`); a tenant sees its own customer (another's → 404); `readonly` may GET, validate, simulate and play; `support` → 403. Every route except `/summary` → 403 `ivr_not_enabled` until the customer is entitled.

Error bodies carry extra keys beside `detail`: `current_revision`, `errors`, `warnings`, `flows`, `numbers`.

**Flows**

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/ivr/summary` | Tenant | `{enabled, numbers, flows, limits, assist: {available}}` |
| `GET` | `/v1/ivr/flows` | Tenant | List |
| `POST` | `/v1/ivr/flows` | Writer | Create `{name, draft_graph?}` → 201. At most 100 flows |
| `GET` | `/v1/ivr/flows/{id}` | Tenant | One flow |
| `PUT` | `/v1/ivr/flows/{id}` | Writer | `{name?, draft_graph?, revision}` |
| `DELETE` | `/v1/ivr/flows/{id}` | Writer | 204 |
| `POST` | `/v1/ivr/flows/{id}/validate` | Tenant (incl. readonly) | `{ok, errors, warnings}` from the server compiler |
| `POST` | `/v1/ivr/flows/{id}/publish` | Writer | `{revision}` → `{version, published_at, plan_summary}` |
| `GET` | `/v1/ivr/flows/{id}/versions` | Tenant | Version history |
| `GET` | `/v1/ivr/flows/{id}/versions/{v}` | Tenant | One version's graph |
| `POST` | `/v1/ivr/flows/{id}/versions/{v}/restore` | Writer | Copies that graph into the draft; does not publish |
| `POST` | `/v1/ivr/flows/{id}/simulate` | Tenant (incl. readonly) | Walk the flow with a caller, time and digits |

- A stale `revision` → 409 `stale_revision` with `current_revision`.
- A draft without exactly one Start block → 422 `invalid_graph`.
- Deleting a flow bound to a number → 409 `flow_in_use`.
- Publish compiles the **stored** draft on the server, in one transaction. Errors → 422 `invalid_flow` with `errors`.
- Simulate with `assist_job_id` ignores `draft_graph` and walks that Flow assistant proposal instead.

**Flow assistant**

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/ivr/flows/{id}/assist` | Writer | `{message, conversation_id?, refine_job_id?, draft_graph?}` → 202 `{job_id, conversation_id}` |
| `GET` | `/v1/ivr/flows/{id}/assist/{job_id}` | Tenant (incl. readonly) | `{status: running\|done\|failed, result?, error?}` |
| `POST` | `/v1/ivr/flows/{id}/assist/{job_id}/outcome` | Writer | `{outcome: accepted\|discarded}` → 204, recorded once |

Refusals of the POST, in order:

1. 403 `ivr_not_enabled`, then 404 for another tenant's flow.
2. 403 `ivr_assist_not_enabled`.
3. 429 `assist_rate_limited` with `retry_after_s` (6 per minute per user).
4. 409 `assist_busy` (a job for this flow is running), 429 `assist_daily_limit`, 404 or 409 `assist_not_refinable`.
5. 422 for message length (1 to 2000), `invalid_graph`, or more than 60 blocks.

A job still `running` after 300 s reads as failed `assistant_failed`.

**Numbers, destinations, prompts**

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/ivr/numbers` | Tenant | `{id, did, name, flow_id, flow_name, enabled, max_channels, published}` |
| `PUT` | `/v1/ivr/numbers/{id}` | Writer | `{name?, flow_id?}`; same-customer flow only |
| `GET` | `/v1/ivr/destinations` | Tenant | The transfer picker, grouped by product |
| `GET` | `/v1/ivr/prompts` | Tenant | List |
| `POST` | `/v1/ivr/prompts/tts` | Writer | `{name, text, voice}` → 201. Text at most 1000 characters |
| `POST` | `/v1/ivr/prompts/upload` | Writer | Multipart `name`, `file` (PCM16 WAV), `kind?` → 201 |
| `PATCH` | `/v1/ivr/prompts/{id}` | Writer | Rename |
| `DELETE` | `/v1/ivr/prompts/{id}` | Writer | Delete |
| `POST` | `/v1/ivr/prompts/tts-preview` | Writer | `{text, voice}` → `audio/wav`, not stored. 30 per minute per user |
| `POST` | `/v1/ivr/prompts/{id}/playback-token` | Tenant (incl. readonly) | `{url, expires_in: 120}` |
| `GET`, `HEAD` | `/v1/ivr/prompts/{id}/audio?t=` | Token | Canonical WAV, `no-store` |
| `GET` | `/v1/ivr/voices` | Tenant | `[{id, label, gender, license}]`, cached 5 minutes |

- Binding a flow whose published plan transfers to that same number → 422 (a loop).
- Deleting a prompt a draft uses → 409 `prompt_in_use` with `flows`. A prompt a published version plays is soft-deleted.
- Bad upload audio → 422.

**Admin (TED and the admin UI)**

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/ivr/admin/overview` | Every customer with IVR on or at least one flow, with counts |
| `GET` | `/v1/ivr/admin/customers/{id}` | `{ivr_enabled, ivr_assist_enabled, numbers, flows}` |
| `PUT` | `/v1/ivr/admin/customers/{id}/entitlement` | `{enabled?, assist_enabled?}`, at least one |
| `PUT` | `/v1/ivr/admin/numbers/{id}` | `{enabled?, max_channels? 1-500, name?}`. The per-number kill switch |
| `GET` | `/v1/ivr/admin/flows/{id}/versions[/{v}]` | Read-only version history |

- Overview row: `{customer_id, name, status, ivr_enabled, flows_total, flows_published, numbers_bound, last_published_at}`.
- Turning IVR off makes every IVR number answer 603 at FreeSWITCH. Data is kept.
- Before migration 61: `ivr_assist_enabled` is absent from the read, and sending `assist_enabled` → 503.

### Carrier trunks and carrier gateways (Admin)

| Method | Path | Description |
|---|---|---|
| `GET`, `POST` | `/v1/carrier-trunks` | List (filters: `carrier`, `direction`, `enabled`) and create |
| `GET`, `PUT`, `DELETE` | `/v1/carrier-trunks/{trunk_id}` | Read, partial update, delete |
| `GET`, `POST` | `/v1/carriers` | List and create carrier gateway cards |
| `GET`, `PATCH`, `DELETE` | `/v1/carriers/{carrier_id}` | Read, update, delete a card |
| `POST` | `/v1/carriers/{carrier_id}/test` | Probe reachability |

- **`carrier_trunks` is on the call path.** Kamailio reads it to trust carrier source IPs. FreeSWITCH reads it per zone as the termination order. Disabling a row removes it from every zone's list within about 60 s, with no redeploy.
- **The column names are a contract** with those readers. Never rename them. The list is in `docs/agents/DATABASE.md`.
- **Create:** 409 when the IP already has a row in the same direction slot (the detail names ingress or egress) or on a duplicate carrier + pop. `priority` defaults to 100.
- **Update:** `carrier` is immutable. Priorities are at least 1. A zone override accepts null (inherit `priority`); `priority` itself does not.
- **`tier1`** (migration 64): bool, default false, explicit null → 422. A `premium` customer's calls try Tier 1 rows first.
- **`carrier_gateways`** (`/v1/carriers`) is display only. Nothing on the call path reads it.

### Rates and tiers (Admin)

| Method | Path | Description |
|---|---|---|
| `GET`, `POST` | `/v1/rates` | List and create rate entries |
| `GET` | `/v1/rates/margins` | Rate versus cost |
| `GET` | `/v1/rates/lookup` | Longest-prefix match for a destination |
| `GET`, `PATCH`, `DELETE` | `/v1/rates/{rate_id}` | One rate entry |
| `GET`, `POST` | `/v1/tiers` | List and create CPS tiers |
| `GET` | `/v1/tiers/trunk` | Trunk-type tiers |
| `GET` | `/v1/tiers/api` | Api-type tiers; 404 while API Calling is retired |
| `GET`, `PATCH`, `DELETE` | `/v1/tiers/{tier_id}` | One tier |

### Billing (`routers/billing.py`, read-only)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/billing/balance` | Tenant | Balance of the caller's customer |
| `GET` | `/v1/billing/ledger` | Tenant | Ledger entries of the caller's customer |

An admin must pass `customer_id` (omitting it → 400). Nothing in the tree writes the ledger any more.

### Operations and monitoring

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/v1/sbc/stats` | Admin | Calls per SBC over the last N minutes, from `cdrs.sbc_id` |
| `GET` | `/v1/metrics/calls-active` | Admin | Fleet-wide connected calls over time |
| `GET` | `/v1/stir/attestation-summary` | Staff | Counts by attestation and verification over a window (default 7 days) |
| `POST` | `/v1/carrier-status/report` | Bearer token | Each SBC's carrier OPTIONS state, from the ops-agent |
| `GET` | `/v1/carrier-status` | Admin | The `carrier_trunk_health` view |
| `POST` | `/v1/live-trunk-stats/report` | Bearer token | Per-customer-trunk live channels and CPS, from the ops-agent |
| `GET` | `/v1/live-trunk-stats` | Admin | The `live_trunk_health` view |
| `GET` | `/v1/sipp/presets` | Admin | Load-test presets |
| `POST` | `/v1/sipp/run` | Admin | 503 until a runner is deployed |

- **`/metrics/calls-active`** (`docs/CALLS_ACTIVE_API.md`): `?hours=` 1 to 168 (default 24), `&step_seconds=` 60 to 3600 (default 300).
  - Returns `{step_seconds, start, end, points: [{t, calls, nodes}], current}`.
  - A mark with no reading is `calls: null`, never 0.
  - Metrics store down, slow or returning garbage → 503 `{detail, code: "metrics_unavailable"}`.
- **The two `/report` endpoints** answer 200 `{"ok": true}` even on a database error, so a hiccup never makes the reporters loop. 400 only for a malformed body; 401 for a missing or wrong token.
- **Why live trunk stats are in Postgres:** customer identifiers must never become metric labels.

### Homer SIP traces (`routers/homer.py`, Staff)

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/homer/aliases` | IP-to-name map for ladder diagrams |
| `GET` | `/v1/homer/search/capabilities` | `{number_index, index_covered_from, max_scan_hours: 24, max_window_days: 7}` |
| `POST` | `/v1/homer/search` | Search traces; links A and B legs |
| `GET` | `/v1/homer/pcap` | One call's signaling as a Wireshark pcap |

- **Search path** is chosen per request:
  - `index`: the ClickHouse number index covers `start_time`. Any window up to 7 days.
  - `scan`: the older text scan. Windows of 24 h or less only.
  - Otherwise 422 `window_too_wide`. A ClickHouse limit → 422 `search_too_broad`.
- **Search response adds** `legs`, `correlation_status`, `correlation_reason`, `search_path`, `index_covered_from`, `max_scan_hours`. Correlation never fails a search.
- **`/pcap`** `?call_id=&internal=false&correlated=true`:
  - `internal=false` (the default) returns edge packets only, safe to hand to a carrier or customer. `internal=true` returns the whole path.
  - 404 when there are no packets, or none after edge filtering. 400 for a bad `call_id`. 413 above about 2000 packets.

Ingest side and the number index: `docker/homer/CLAUDE.md`.

### Onboarding (`routers/onboarding.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/onboarding` | None | Public intake form |
| `GET` | `/v1/onboarding` | Admin | List requests |
| `GET` | `/v1/onboarding/{request_id}` | Admin | One request |
| `POST` | `/v1/onboarding/{request_id}/complete` | Admin | Mark complete (status only; provisions nothing) |
| `POST` | `/v1/onboarding/{request_id}/reject` | Admin | Reject |

Status moves `pending → completed` or `pending → rejected`. The POST requires two nested objects, `kyc` and `products`.

**`kyc`** (FCC 26-27 FNPRM, adopted 2026-04-30; stored in `onboarding_requests.kyc`, form version `fcc-26-27-fnprm-v2`)

- `standard` (everyone): legal business name, physical address, registered-agent or virtual-office disclosure, government ID, alternate phone, optional website.
  - Government ID is `ein` (strictly `NN-NNNNNNN`), `state_registration` (needs `state_of_registration`), `duns` or `other`.
  - The alternate phone must differ from the main phone.
- `declared_peak_cps` (1 to 1000) and `declared_max_concurrent_calls` (1 to 100000) are required.
- **High-volume threshold:** more than 1 CPS, or more than 1,000 concurrent call paths.
  - Crossing either requires `is_high_volume=true` and the `high_volume` block, else 422. The message contains "high-volume threshold" (the UI matches on it).
  - Exactly at the threshold is not high-volume. Opting in below it is allowed.
- `high_volume`: intended use (`other` needs a description), 1 to 20 originating IPs (IPv4, IPv6 or CIDR no wider than /24 or /64), optional expected daily calls.
- **Retention: 4 years.** This is policy; nothing purges automatically. Do not delete onboarding rows younger than 4 years, rejected ones included.

**`products`** (stored in `onboarding_requests.products`, form version `products-v2`)

- `selected`: one or more of `rcf`, `trunk`, `voicemail`, `ivr`, no duplicates. Each selected product's block must be present, and no other block may be.
- `rcf`: `did_count`, `porting`, `forwarding_setup` (the exact form option strings); `current_carrier` when porting.
- `trunk`: 1 to 10 `signaling_ips`, `concurrent_call_paths` 1 to 1000, optional `pbx_vendor`, `dids_needed`.
  - The signaling IPs are mandatory because trunks are IP-peering only (no REGISTER).
- `voicemail`: `mailbox_count` 1 to 10000, `attach_to` (`existing_numbers`, `new_numbers`, `unsure`).
- `ivr`: `number_count` 1 to 20, optional `notes`.
- `api`: selecting it or sending its block → 422 while API Calling is retired. It is never silently dropped.
- A `products-v1` payload (no `ivr`) is still accepted.

Rows from before KYC or before products have NULL in those columns and still work in the admin endpoints.

### FreeSWITCH xml_curl (`routers/freeswitch.py`)

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET`, `POST` | `/freeswitch/{directory\|dialplan\|configuration\|<section>}` | None | Always 200 with FreeSWITCH's "not found" XML |

RCF-V1 serves no dynamic FreeSWITCH config. The endpoint exists so `mod_xml_curl` gets a clean "no match" instead of a 404, which it logs as an error on every call.

---

## API Calling (retired)

Retired 2026-09-23. The code is kept and switched off by `API_CALLING_ENABLED`. To restore: set it to `true` on the services VM and on FreeSWITCH, flip the UI constant in `docker/ui/app/src/config/features.ts`, and restart.

While off:

| Surface | Behaviour |
|---|---|
| `/v1/calls`, `/calls` (3 routes) | Not mounted → 404. The router also depends on `config.require_api_calling_enabled` |
| `GET /v1/tiers/api` | 404 |
| `POST /v1/tiers`, `PATCH /v1/tiers/{id}` | `tier_type: "api"` → 422 |
| `POST /v1/customers` | `account_type: "api"` → 422. `hybrid` stays allowed |
| `GET /v1/customers/me/billing`, `/{id}/billing` | No API Calling line item for any account type |
| `GET /v1/customers/me` | `counts.api_dids` is `0` |
| `POST /v1/numbers/{did}/assign`, `/request` | `product_type: "api"` → 422. Existing api rows can still be listed, reconciled and unassigned |
| `POST /v1/onboarding` | An `api` selection or block → 422 |

Every 422 message starts with "API Calling is retired".

The routes, when mounted:

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/v1/calls` | Writer | Originate through ESL, CPS-limited |
| `GET` | `/v1/calls/{call_id}` | Tenant | Live or completed call status |
| `POST` | `/v1/calls/{call_id}/update` | Writer | Hang up or transfer a live call |

Left in place on purpose: the `set_default_cps_tiers` trigger (`docker/postgres/init/07_cps_tiers.sql`) still assigns `api_basic` to new `hybrid` customers. It is harmless while the flag is off.

## Payments demo (removed)

Removed 2026-09: `routers/payments.py`, `services/payments/`, `services/demo_seed.py`, `services/auto_recharge.py`.

Kept: migrations `37_payments_ledger.sql` and `38_payments_demo.sql` (tables untouched), `services/ledger.py`, the read-only `/v1/billing/*` endpoints, and `services/call_pricing.py` (used by `routers/rates.py`).

## CDR export contract

The `cdr-exporter` container ships billing CSV files to the billing consumer. Its field list, header order, derived columns, rating rule and configuration are in `docker/api/src/services/cdr_export/README.md`.

Binding rule: any change to what the export contains ships behind an opt-in flag that defaults to off, and the off state must be byte-identical to before. The owner tells the billing consumer first. `CDR_EXPORT_IVR_COLUMNS` is the example to copy.

## Visual IVR Flow assistant

Contract: `docs/IVR_ASSIST_INTERFACES.md`. Runbook: `docs/runbooks/IVR_ASSIST_DEPLOY_RUNBOOK.md`.

A customer describes a call flow in plain English. The API asks TED for a proposal, validates it with its own compiler, and the builder shows it. TED owns the single AI step; this API never calls a model.

- **Available to a customer only when all hold:** `IVR_ASSIST_ENABLED=true`, `TED_BASE_URL` and `TED_IVR_ASSIST_TOKEN` are usable, `customers.ivr_assist_enabled`, and `customers.ivr_enabled`. The summary only ever says `assist.available`; it never says why not.
- **Nothing is saved by the assistant.** The builder saves the draft on Accept. Publishing is still the customer's action.
- **No phone number and no customer identity reaches TED.** Every number becomes an alias token before the request leaves.
- **Customers see this API's own error text**, never TED's message.

Implementation (wire format, aliasing, job lifecycle, repair loop, eval): `docker/api/src/CLAUDE.md` → "ivr_assist.py".

---

## History

- 2027-01: customer account numbers (migration 66).
- 2026-12: guide restructured. Ingest internals, call-quality logic and Flow assistant internals moved to `docker/api/src/CLAUDE.md`. Endpoint tables reconciled against `docker/api/src/routers/`.
- 2026-11: `GET /v1/metrics/calls-active`; Homer number index (2026-11-03); admin redesign endpoints (`/numbers/subscribers`, `/numbers/drift`, trunk deletes; migrations 63 to 65).
- 2026-10-25: Visual IVR, Flow assistant, voicemail East-outage path (`deposit-sealed`).
- 2026-10-23: encrypted voicemail and transcription v1.1; holistic customer numbers.
- 2026-09-24: A/B leg split live (`log-b-leg` true); call quality model (migrations 50, 51).
- 2026-09-23: API Calling retired; payments demo removed.
