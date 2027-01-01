# API source (`docker/api/src/`)

The FastAPI application code. The image copies this directory to `/app/` and uvicorn runs `main:app`.

This guide is the reference for **how the code is organised and the rules for changing it**. What the API exposes (endpoints, auth per route, environment variables, deployment) is in `docker/api/CLAUDE.md`. Each fact lives in one of the two; the other links to it.

## Start here

**What is in here**

- `main.py` wires everything: lifespan, middleware, and each router mounted at `/v1/<prefix>` and `/<prefix>`.
- `routers/` holds one file per resource. Pydantic models are defined inline in the router that uses them.
- `services/` holds logic that is shared or pure: redaction, customer numbers, reporting, call quality, voicemail, IVR, CDR export.
- `db/` is the asyncpg pool and the Redis client. `auth/` and `middleware/` are JWT, roles and tenant scoping.
- There is no ORM. SQL is written by hand with positional parameters.

**Key files**

| Path | What it is |
|---|---|
| `docker/api/src/main.py` | App, lifespan, middleware, router mounts |
| `docker/api/src/config.py` | `api_calling_enabled()`, `cdr_b_leg_rows_enabled()`, read live from the environment |
| `docker/api/src/auth/dependencies.py` | `require_admin`, `require_writer`, `get_customer_filter`, `get_support_read_filter` |
| `docker/api/src/middleware/auth.py` | `JWTAuthMiddleware` and the JWT-exempt paths |
| `docker/api/src/db/database.py` | The pool and `fetch_one` / `fetch_all` / `execute` |
| `docker/api/src/db/schema_check.py` | `REQUIRED_CDR_COLUMNS`, the deploy-order guard |
| `docker/api/src/routers/cdrs.py` | CDR ingest and query; the largest file |
| `docker/api/src/services/tenant_redaction.py` | What a customer may see of a call |
| `docker/api/src/services/customer_numbers.py` | The one definition of "a customer's numbers" |
| `docker/api/src/services/call_quality.py` | The one call-quality model |
| `docker/api/src/services/cdr_export/` | The billing export (`README.md` inside) |

**Commands**

```bash
# All tests, from the repo root (tools and what skips: docs/agents/TESTING.md)
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx
# One module
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests/test_tenant_redaction.py -q -rsx
# Flow assistant eval inside the running container (no database needed)
sudo docker exec -i voip-api python -m services.ivr.assist.eval --cases - < /opt/revup/tests/fixtures/ivr_assist/eval_cases.json
```

**Rules**

- A tenant-reachable response with call data goes through `tenant_redaction`. A new `cdrs` column reaches tenants only if someone adds it to the allowlist.
- A tenant-reachable mutation depends on `require_writer` before its scope dependency, so `readonly` and `support` get 403.
- Another customer's object answers 404, never 403. A 403 would confirm it exists.
- Cast every SQL parameter (`$1::int`). PgBouncer transaction mode cannot infer types from prepared statements.
- Never re-list product tables to find a customer's numbers. Use `services/customer_numbers.py`.
- One call-quality threshold set, in `services/call_quality.py`. Never add a second.
- CDR ingest never raises to the client and never returns anything but 200.
- Any change to CDR export content is opt-in, default off, off-state byte-identical.
- Never log transcript text, a playback token, TED's URL or token, or a secret.
- Every new test must run in CI and must not skip (`tests/CLAUDE.md`).

**Read next**

| Task | Go to |
|---|---|
| Add an endpoint | [Adding an endpoint](#adding-an-endpoint) |
| Add a `cdrs` column | [Adding a cdrs column](#adding-a-cdrs-column) |
| Add a product | [How a future product enrolls (checklist)](#how-a-future-product-enrolls-checklist) |
| Return call data to a customer | [Tenant redaction](#tenant-redaction) |
| Change a report | [Reporting](#reporting) |
| Change CDR ingest | [cdrs.py](#cdrspy) |
| Change the quality grade | [Call quality](#call-quality) |
| Touch the CDR export | `docker/api/src/services/cdr_export/README.md` |
| Find an endpoint's contract or an env var | `docker/api/CLAUDE.md` |
| Database rules, migrations, test layout | `docs/agents/DATABASE.md`, `docker/postgres/CLAUDE.md`, `tests/CLAUDE.md` |

---

## Directory map

```
docker/api/src/
  main.py                 App, lifespan, middleware, router mounts
  config.py               Global feature flags, read live
  auth/
    security.py           JWT create/decode, bcrypt
    dependencies.py       Role and tenant-scope dependencies
    user_status.py        users.status re-check for session tokens
    ingest.py             require_ingest_secret (X-Ingest-Secret)
    playback.py           120 s playback tokens (message | greeting | ivr_prompt)
  middleware/
    auth.py               JWTAuthMiddleware, exempt paths
  db/
    database.py           asyncpg pool and query helpers
    redis_client.py       Redis client, cache helpers, CPS limiter
    schema_check.py       Are the cdrs columns the ingest needs present?
  models/                 Empty. Models live in the routers
  utils/
    phone.py              E.164 normalisation, the one source of truth
    access_log.py         Redacts ?t= tokens from uvicorn's access log
  routers/
    auth.py               Login, users, team
    health.py             /health, /health/detailed
    customers.py          Customers, billing estimate, balance
    rcf.py                RCF numbers
    trunks.py             SIP trunks, auth IPs, DIDs, stats
    cdrs.py               CDR ingest and query
    reports.py            Customer reporting
    search.py             Admin DID and user search
    number_inventory.py   DID pool lifecycle, drift, assign
    voicemail.py          Encrypted voicemail API
    ivr.py                Visual IVR API
    ivr_assist.py         Flow assistant API
    carriers.py           carrier_gateways cards (display only)
    carrier_trunks.py     carrier_trunks registry (on the call path)
    carrier_status.py     SBC carrier-probe ingest + read
    live_trunk_stats.py   Per-customer-trunk live stats ingest + read
    rates.py              Rate entries, margins, lookup
    tiers.py              CPS tiers
    sbc.py                Calls per SBC
    stir.py               STIR attestation summary
    metrics.py            Fleet active-calls series
    billing.py            Read-only balance and ledger
    onboarding.py         Public intake + admin review
    sipp.py               SIPp presets and run (no runner deployed)
    freeswitch.py         xml_curl "not found" responder
    calls.py              API Calling (retired; mounted only by flag)
    homer.py              SIP trace search, pcap export
    homer_correlation.py  Pure A/B leg correlation helpers (no router)
    homer_index.py        Pure number-index helpers (no router)
    homer_pipeline.py     Pure dedup / ordering helpers, stdlib only (no router)
    homer_pcap.py         Pure edge classification + pcap writer, stdlib only (no router)
  services/
    tenant_redaction.py   Customer-visible shapes
    customer_numbers.py   "A customer's numbers" over number_routing
    customer_account_numbers.py  Account-number fields and input rules (migration 66)
    reporting.py          Reporting pure logic
    cdr_activity.py       /cdrs/activity windows, query, shaping
    call_quality.py       G.107 E-model, grades, per-leg rating rule
    stir_outcome.py       X-Stir-Outcome parser, badge fields, B-leg detection
    esl_client.py         FreeSWITCH Event Socket client
    bandwidth_client.py   Bandwidth Numbers API
    ledger.py             Append-only ledger reads
    call_pricing.py       Rate-deck lookups
    cdr_export/           Billing export container entrypoint
    voicemail/            Crypto, mailboxes, deposit, retention, transcription/
    ivr/                  Compiler, policy, simulator, audio, tts, store, assist/
```

`services/voicemail/` by file:

| File | Role |
|---|---|
| `crypto.py`, `keys.py`, `kms.py`, `storage.py`, `_gcp.py`, `_crc.py` | AES-256-GCM envelope, per-customer keys, GCS ciphertext, CRC32C |
| `mailboxes.py` | Create, delete, erase, purge. Shared with `routers/number_inventory.py` |
| `deposit.py`, `meta.py`, `body.py`, `wav.py` | FreeSWITCH deposit: leases, idempotency, `X-VM-Meta`, capped body, WAV parse |
| `sealed.py`, `spool_crypto.py` | Opening blobs sealed on a media VM during an East outage |
| `audio.py`, `plaintext_cache.py` | Decrypt-once cache, Range serving |
| `greetings.py`, `retention.py`, `audit.py`, `limits.py`, `errors.py`, `config.py` | Greetings, retention sweep, fail-closed audit log, limits, config |
| `transcripts.py` | Transcript read, snippets, retry, backfill, requeue |
| `transcription/` | `config.py`, `document.py` (sealed JSON), `chunking.py` (pieces of 55 s or less), `provider.py`, `gcp_stt.py`, `fake_stt.py`, `queue.py`, `worker.py`, `smoke.py` |

`services/ivr/` by file:

| File | Role |
|---|---|
| `compiler.py` | Graph → plan. The only plan writer |
| `policy.py` | US-only dial policy, pinned NANPA tables |
| `simulator.py` | Walks a flow for the builder's test panel |
| `audio.py` | Canonical 8 kHz PCM16 WAV and its sha |
| `tts.py` | Sidecar client, render cache, preview limiter |
| `store.py` | Shared SQL and shapes, inventory assign |
| `limits.py` | Caps |
| `assist/` | Flow assistant: `config.py`, `aliases.py`, `graph.py`, `schema.py` + `schemas/`, `ted_client.py`, `pipeline.py`, `jobs.py`, `eval.py` |

---

## Rules for changing code

### Adding an endpoint

1. Create or edit a file in `routers/`.
2. Define request and response models inline, Pydantic V2.
3. Import the database helpers: `from db import database as db`.
4. Pick the auth dependency (see [Authorization pattern](#authorization-pattern)).
5. Write SQL with positional parameters, each one cast.
6. Mount a new router in `main.py` at both `/v1/<prefix>` and `/<prefix>`.
7. If it must skip JWT, add it to `middleware/auth.py` and authenticate inside the router. An exempt path with no check is an open endpoint.
8. If a tenant can reach it and it returns call data, route rows through `tenant_redaction` and add a case to `tests/test_tenant_redaction.py`.
9. Add the row to the endpoint tables in `docker/api/CLAUDE.md`.
10. Add a test under `tests/` that runs in CI.

### Database query pattern

Positional parameters and an incrementing index for dynamic filters:

```python
query = "SELECT * FROM table WHERE 1=1"
values = []
idx = 1

if some_filter is not None:
    query += f" AND column = ${idx}::int"
    values.append(some_filter)
    idx += 1

query += f" ORDER BY id LIMIT ${idx}::int OFFSET ${idx + 1}::int"
values.extend([limit, offset])

results = await db.fetch_all(query, *values)
```

Transactions take a connection from the pool:

```python
pool = await db.get_pool()
async with pool.acquire() as conn:
    async with conn.transaction():
        await conn.execute(...)
        await conn.execute(...)
```

Rules that come from PgBouncer transaction pooling:

- Cast every bind. The pool runs with `statement_cache_size=0`.
- A session-level `SET` leaks to other clients. Use `SET LOCAL` inside a transaction (as the reports do).
- Advisory locks must be the transaction kind (`pg_advisory_xact_lock`), never session locks.
- No asyncpg JSONB codec is registered. JSONB arrives as a string; decode it (`onboarding._decode_json_col`).
- `dict(asyncpg.Record)` with two columns of the same name keeps the first. Do not alias onto a name `d.*` already emits.

### Authorization pattern

```python
# Any signed-in user
async def some_endpoint(user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])

# Admin only
async def admin_endpoint(admin: dict = Depends(require_admin)):
    ...

# Row-level scope: admin sees all, everyone else their own customer
async def filtered_endpoint(customer_filter: int | None = Depends(get_customer_filter)):
    if customer_filter is not None:
        query += " AND customer_id = $1::int"

# Tenant-reachable write: writer gate first, then scope
async def tenant_write(
    _writer: dict = Depends(require_writer),
    customer_filter: int | None = Depends(get_customer_filter),
):
    ...
```

"Tenant" in this codebase means the endpoint's `customer_filter` is not None.

- With `get_customer_filter`, only `admin` is staff.
- With `get_support_read_filter`, `admin` and `support` are staff. Use it only on whitelisted reads.
- `user` and `readonly` with a `customer_id` are tenants.

### Pydantic V2 conventions

- `@field_validator("name")` with `@classmethod`; `@model_validator(mode="after")` for cross-field rules.
- `model_dump(exclude_none=True)` or `exclude_unset=True` to build partial UPDATEs.
- `Optional[type] = None` on partial-update models.
- Validate in the model so a bad value is a 422 with a sentence, never a database 500.

### Adding a cdrs column

1. **Migration:** `ALTER TABLE cdrs ADD COLUMN IF NOT EXISTS …`, no default, in a new `docker/postgres/init/NN_*.sql`. Add its row to `scripts/db/check_migrations.sql`. Hypertable cautions: `docker/postgres/CLAUDE.md`.
2. **Test schema:** append the filename to `CDR_COLUMN_MIGRATIONS` in `tests/cdr_schema.py`. No test module needs to change.
3. **Ingest**, one of two ways:
   - **A post-INSERT UPDATE** (how migrations 60 and 65 did it: `_apply_ivr_columns`, `_apply_premium_fallback` in `routers/cdrs.py`). One `UPDATE … WHERE uuid = $1 AND start_time = $2`, run only when the CDR carries the variable. The INSERT and its fallback tiers stay untouched, and a missing migration is a rate-limited ERROR while the row still lands. Prefer this.
   - **A new INSERT bind.** Append it as the last parameter, add a fallback tier that is a strict tail truncation, and add the column to `REQUIRED_CDR_COLUMNS` in `db/schema_check.py`.
4. **Tenants:** the column is invisible to them by default. Add it to `TENANT_CDR_FIELDS` only if a customer may see it; otherwise add it to `FORBIDDEN_TENANT_CDR_KEYS`.
5. **Export:** `tests/test_cdr_export.py` fails until the migration is in its guard list and the column is either exported or listed as not exported. Exporting it changes the billing file, so it must be opt-in and default off (`docker/api/src/services/cdr_export/README.md`).
6. **Deploy order:** the migration goes on before the API build. Say so in the PR.

### Feature flags

- Read a flag at request or validation time, never at import. Tests flip them with `monkeypatch.setenv`.
- The one exception is router mounting in `main.py`, decided at import.
- A flag that turns a product on must be "exactly `true`" (trimmed, any case), so `1` or `yes` cannot enable it by accident.
- New API Calling surface: gate it on `config.api_calling_enabled()`.

### Cache invalidation

```python
from db import redis_client as cache

await cache.invalidate_rcf_cache(did)          # after an RCF update
await cache.invalidate_trunk_cache(ip_address) # after removing a trunk IP
```

FreeSWITCH no longer reads `rcf:{did}`; it reads PostgreSQL on every call. The delete is harmless legacy. A forwarding change applies on the next call either way.

### Sending ESL commands

```python
from services.esl_client import _send_esl_command

response = await _send_esl_command("show channels as json")
```

ESL is pinned to one FreeSWITCH node (`FREESWITCH_ESL_HOST`). A caller must handle `None` (any error returns `None`).

---

## Tenant redaction

Owner rule: a tenant must never receive rates, costs, carrier cost, margin, rating state, fraud internals, routing or supplier internals, or an exact call duration. Staff shapes are unchanged. Everything lives in `services/tenant_redaction.py`.

**Two layers**

- **SQL:** tenant queries SELECT only `TENANT_CDR_SELECT_COLUMNS`. Sensitive columns are never read.
- **Response:** every tenant CDR row is rebuilt by `redact_cdr_row()` from the allowlist `TENANT_CDR_FIELDS`.
- `FORBIDDEN_TENANT_CDR_KEYS` is the test denylist:
  - money, `rated_at`, `destination_prefix`
  - `billable_*`, `duration_seconds`, RTP byte and packet counters (they are duration proxies)
  - `fraud_*`, `traffic_grade`, `carrier_used`, `inbound_carrier*`, `on_net*`
  - `sbc_id`, `freeswitch_node`, `network_addr`, `sip_user_agent`, `bridge_uuid`
  - `leg`, `leg_attempt`

**Duration is talk time, in whole minutes**

- Per call: `duration_minutes`, half-up, from `end_time - answer_time` (`tr.TALK_MS_SQL`, Python twin `tr.talk_ms()`).
  - Never `duration_ms` (it includes ringing) and never `billable_ms`.
  - Unanswered → 0. Any answered call longer than 0 ms → at least 1.
- Totals (`total_minutes`) round the summed milliseconds once. Summing per-call minimums would mimic billing increments.
- Averages (`avg_duration_minutes`) are the mean of per-call whole minutes, one decimal. A one-call window cannot leak sub-minute precision.
- `answer_time` and `end_time` are floored to the minute. Otherwise `end - answer` gives the exact duration back. `start_time` stays exact.

**One row per call**

- Every tenant CDR query carries `leg IS DISTINCT FROM 'B'`.
- `GET /v1/cdrs/{uuid}` with a B uuid is a 404.
- The staff `leg` and `call_id` params are ignored.

**Filters**

- `rated_only`, `sbc_id` and `zone` are ignored for tenants. Otherwise they would let a tenant infer rating state or withheld routing columns.
- No cost or duration sort or filter exists.

**Where it is applied**

| Endpoint | Tenant shape |
|---|---|
| `GET /v1/cdrs`, `GET /v1/cdrs/{uuid}` | Allowlist row |
| `GET /v1/cdrs/summary` | Counts and `total_minutes` (+ `avg_duration_minutes` when grouped by destination); no `total_cost` |
| `GET /v1/trunks/{id}/stats` | `last_hour.avg_duration_minutes`; no `total_cost`, no `avg_duration_sec` |
| `GET /v1/calls/{id}` | `duration_minutes`, minute-floored times (reachable only while API Calling is on) |
| Every report | See [Reporting](#reporting) |

**Customer records**

- `TENANT_CUSTOMER_FIELDS` = `id, name, account_type, status, ucaas_enabled, created_at`. It is the only set a tenant gets.
- `GET /v1/customers` tenant rows: `redact_customer_row`.
- `GET /v1/customers/me`: `redact_my_customer` = the record allowlist plus `counts` limited to `TENANT_CUSTOMER_COUNT_KEYS` (`rcf, api_dids, trunks, numbers`), with `api_dids` forced to 0. The tenant SELECT does not even read `traffic_grade`, `daily_limit`, `cpm_limit` or the account numbers.
- `FORBIDDEN_TENANT_CUSTOMER_KEYS` (`traffic_grade`, `daily_limit`, `cpm_limit`, `fraud_*`, `balance`, `credit_limit`, and the five account numbers of migration 66) is the test denylist. `redact_customer_fields` strips them from customer-joined rows such as `GET /v1/rcf/{did}`.
- `ucaas_enabled` stays: it is the customer's own add-on flag and My Account reads it.
- Staff, including an admin using "View as Customer", keep the full shape.

**Other tenant shapes**

- `GET /v1/numbers/my`: rows rebuilt from `number_inventory.TENANT_MY_NUMBER_KEYS`. No `notes` (staff-written audit trail, not even selected), no api rows.
- `GET /v1/voicemail/messages/{id}/transcript`: `model` is admin-only (`transcripts.STAFF_ONLY_TRANSCRIPT_KEYS`). The model name hints at the vendor.

**Deliberately not redacted**

- `/customers/me/billing`: the customer's own contracted plan (quantity × unit price).
- `/trunks/call-paths`: package list prices.
- `/billing/ledger`: the customer's own money movements.
- `POST /calls` `per_call_fee`: the caller's own tier fee (retired product).

**Adding a tenant-reachable endpoint that returns call data:** route rows through `redact_cdr_row()` or `redact_summary_row()` and add a case to `tests/test_tenant_redaction.py`, which asserts the whole denylist recursively.

---

## Customer numbers

`services/customer_numbers.py` is the one definition. Plan: `docs/CUSTOMER_NUMBERS_HOLISTIC_PLAN.md`.

"A customer's numbers" is read from the `number_routing` view, the same oracle FreeSWITCH routes on. Never hand-write a union of product tables.

**Readers**

- Reporting: `/reports/numbers`, `/reports/my-numbers`, the `numbers` filter.
- The dashboard, through `/reports/my-numbers`.
- `/customers/me` `counts.numbers`.
- `/numbers/owned` (admin), `/numbers/my` (fallback arm), `/search/did` (admin).
- The IVR transfer picker, `GET /v1/ivr/destinations`.

**Rules**

- **Owned** means on the account in any product, enabled or not.
  - In, with `enabled: false`: disabled RCF numbers, disabled trunks, suspended mailboxes, mailboxes of a customer with `voicemail_enabled=false`.
  - Out: a deleted mailbox.
  - Customer status is not applied.
- **`HIDDEN_PRODUCTS = ("api",)`**. API Calling is retired, so api numbers are hidden from every customer list and from the admin counts, whatever the flag says.
  - The arm stays in the view (FreeSWITCH must 603 it) and in the staff `/numbers/my` and `/search/did`.
  - It is pruned at plan time, so `api_dids` is not even read.
  - The tenant `/numbers/my` applies it with `not_hidden_sql(column)`, which is NULL-safe.
- **`PRECEDENCE`** = rcf, api, trunk, voicemail, ivr. This is FreeSWITCH's lookup order. A DID in two product tables is listed once and the earlier product wins. It is also the display order of `by_product`.
- **Tenant shape** = `TENANT_NUMBER_KEYS` (`number, name, product, enabled, forwards_to`). `forwards_to` is set for rcf only.
- **Performance:** `owned_numbers_sql("$1::int")` pushes `customer_id = $1` into every `UNION ALL` arm so each uses its customer index (`idx_rcf_customer`, `idx_trunks_customer` → `idx_trunk_dids_trunk`, `idx_voicemail_boxes_customer`, `idx_ivr_numbers_customer`). `tests/test_customer_numbers.py` checks the plan on production-like volume.
- **IVR arm:** `enabled` = number on AND `ivr_enabled` AND a published flow bound.

**CDR filters built here**

- `product_filter()`: `product_type` of `all` or empty means no filter.
- `parse_number_param()` + `cdr_customer_number_sql()` back the `number` param: an exact canonical match on the customer-side number.
- The SQL canonicaliser agrees with `utils.phone.normalize_e164` on every CDR-shaped input. Where they differ (formatted international, a too-short `+` number) SQL passes the raw value through. That can drop a call from a number's list; it can never attribute a call to the wrong number.

### How a future product enrolls (checklist)

1. **Migration.** Create the product table, then `CREATE OR REPLACE VIEW number_routing`:
   - add one arm, and copy every existing arm verbatim (same column list, order and types; `CREATE OR REPLACE` refuses any change);
   - arm columns: `product_type='<p>'` (a plain `^[a-z_]+$` word), `customer_id`, `product_ref_id`, `product_enabled` (the on/off the customer sees), `product_name` (a customer-safe label; tenants see it), `forward_to` (NULL unless it forwards);
   - index the arm's customer path and its `did` point lookup;
   - add `'<p>'` to `did_inventory_product_type_check`;
   - add a row to `scripts/db/check_migrations.sql`.
2. **FreeSWITCH.** Add `terminate_<p>` and a `TERMINATORS` entry in `docker/freeswitch/scripts/inbound_router.lua`.
3. **Automatic from there, with no API change:** Reporting numbers, picker and filter; the dashboard numbers card and KPI; `/customers/me` `counts.numbers`; `/numbers/owned`; `/numbers/my`; `/search/did` (generic `{name, enabled}` details).
4. **Optional UI polish.** One entry in `docker/ui/app/src/config/products.ts`. Unknown products render with a title-cased fallback.
5. **Per product by design:** `number_inventory` assign, unassign and reconcile; `rate_cdr()`; the billing-estimate line; the product's own console page. Add a `details` branch to `/search/did` only if admins need more than `{name, enabled}`.

---

## Reporting

Contract: `docs/CUSTOMER_REPORTING_DESIGN.md` (read its "Implementation notes" for null and edge semantics). `routers/reports.py` owns the SQL. `services/reporting.py` is the pure logic. Tests: `tests/test_reports.py`.

**Parameters and scope**

- Common params: `start`, `end` (inclusive local `YYYY-MM-DD`, span at most 366 days), `tz` (IANA, default `America/New_York`), `numbers` (comma list), `customer_id`, `all_customers`.
- `tz` is validated case-insensitively against `pg_timezone_names`, cached 24 h per process.
- Parsed once by the `report_scope` dependency. `_scope_customer` also serves `/my-numbers`.
- Scope is `get_support_read_filter`. Staff and tenants get the same redacted shape for one customer; there is no staff-only variant.

**Query shape**

- One `WITH owned, sel, base, f` prelude on every endpoint.
- Bind layout: `$1 customer_id::int, $2 start::date, $3 end::date, $4 tz::text, $5 numbers::text[]`, then endpoint extras from `$6`.
- Time predicate: `start_time >= ($2::date::timestamp AT TIME ZONE $4)` and `< (($3::date + 1)::timestamp AT TIME ZONE $4)`. These are stable expressions of binds, so the `(customer_id, start_time DESC)` index range is used (`test_report_scan_uses_customer_time_index`).
- Local bucketing: `date_trunc(unit, start_time AT TIME ZONE tz)`. No Timescale `time_bucket`, so it runs on plain PostgreSQL in CI.
- Zero-fill: `generate_series`.
- Query count: overview 2 (totals with the previous period in one filtered pass; day, hour and cause in one `GROUPING SETS` pass), calls 2 (count and page), the rest 1. All have a LIMIT.
- `base` carries `c.leg IS DISTINCT FROM 'B'`. No report has a `leg` param.

**"The customer's number" on a call**

- `destination` for inbound, `caller_id` for outbound. Anything not `'outbound'` is inbound.
- Canonicalised in SQL (`customer_numbers.cdr_customer_number_sql`) and matched against `customer_numbers.owned_numbers_sql`.
- The `numbers` filter is canonicalised in Python and intersected with the owned set in SQL (`sel`). It can only narrow. A number the customer does not own is dropped.
- An on-net RCF → voicemail forward belongs to the dialled RCF number (the CDR `destination` is the first-hop DID). The mailbox's own row counts direct dials.

**Redaction**

- Minutes only, from talk time: `tr.TALK_MS_SQL AS talk_ms`, `tr.call_minutes_sql('talk_ms')` per call, `aggregate_minutes` on each sum, `average_minutes` for averages.
- Never selected or returned: costs, rates, billable time, answer and end times, carrier, SBC, FreeSWITCH or network columns, SIP codes.
- `hangup_cause` is read only to map it to a plain-English missed reason (`reporting.MISSED_REASONS`). It is never returned.
- `tests/test_reports.py::assert_report_safe` walks every response and the CSV text for forbidden keys and values.

**Staff "all customers"** (`scope.all_customers`)

- Every `_ALL_*` SQL string is derived from the per-customer one by `_variant`, a checked substitution. Each `old` text must match exactly once or the module fails to import.
- So the per-customer SQL is never edited. `test_per_customer_sql_and_responses_unchanged` pins its sha256 and the response of every per-customer request. **Never update those pins for an all-customers change.**
- Same bind layout. `$1` and `$5` are bound NULL and referenced only by fail-closed guards (`$1::int IS NULL`, `$5::text[] IS NULL`), so the variant returns nothing if a customer id or a filter ever reaches it (`test_all_customers_sql_fails_closed`).
- `/numbers` aggregates per (customer_id, number) and joins the owner on both keys.
- `/calls` and the CSV select the page in a `page` CTE, then join `customers` for the name.
- Plan: the `start_time` range on the hypertable's `cdrs_start_time_idx`, never `idx_cdrs_customer_time` (`test_all_customers_scan_uses_start_time_index`). Cost grows with platform volume in the range.

**Statement timeout**

- Each endpoint runs its queries in one `BEGIN READ ONLY` transaction that first does `SET LOCAL statement_timeout = REPORT_STATEMENT_TIMEOUT_MS`.
- `SET LOCAL` is transaction-scoped, so it is safe under PgBouncer (a test asserts it does not leak).
- A cancel → 503. The pool's `command_timeout=30` is the client-side backstop.

**CSV**

- `StreamingResponse`. A `count(*) … LIMIT cap+1` probe sets `X-Report-Truncated` before streaming starts.
- Then keyset pages of `CSV_CHUNK_ROWS` (5000) on `(start_time, id)` descending, each in its own short read-only transaction. A slow download never pins a pool connection.
- Cap: `rp.CSV_ROW_CAP` = 100,000.
- Formula-injection guard `rp.csv_safe` prefixes `'` on `= @ - \t \r`, and on `+` not followed by a phone number.
- `main.py` exposes `Content-Disposition` and `X-Report-Truncated` through CORS so the SPA can read them.

**Adding a metric:** aggregate in SQL inside the existing passes (no N+1, no per-row Python loops over CDRs), put minutes through `tenant_redaction`, and extend `assert_report_safe`.

---

## main.py

### Startup (lifespan)

1. `install_access_log_redaction()`. It also runs at import. Each `--workers 4` child configures logging and then imports `main`, so the filter must be installed there to survive in every worker. It rewrites `t=<value>` to `t=<redacted>` on the `uvicorn.access` logger only. Test: `tests/test_access_log_redaction.py`.
2. `init_db()` creates the pool.
3. `schema_check.run_startup_check()`. A missing `cdrs` column logs CRITICAL with the exact `psql` remedy. It never raises.
4. `init_redis()`: 5 attempts, 2 s apart, then continues without Redis.
5. Voicemail retention task, unless `VOICEMAIL_RETENTION_ENABLED=false`. It runs in every worker; a PG advisory transaction lock lets one sweep at a time.
6. Transcription worker, only when `VOICEMAIL_TRANSCRIPTION_ENABLED` is exactly `true`. One per uvicorn worker.

### Shutdown

1. `services.ivr.assist.jobs.shutdown()` cancels in-flight Flow assistant jobs. Each marks its row failed so the builder's poll ends.
2. The transcription worker and the retention task are cancelled. In-flight transcription jobs are abandoned; the lease reaper re-queues them.
3. `close_db()`, then `close_redis()`.

### Middleware order

Registered in this order: `CORSMiddleware`, `JWTAuthMiddleware`, the timing middleware. Starlette puts the last one registered outermost, so a request passes:

1. Timing (adds `X-Response-Time-Ms`)
2. `JWTAuthMiddleware`
3. `CORSMiddleware`
4. the route

Consequences:

- A CORS preflight works because `JWTAuthMiddleware` lets every `OPTIONS` through, not because CORS runs first.
- A 401 produced by `JWTAuthMiddleware` never passes through `CORSMiddleware`, so it carries no CORS headers. A cross-origin browser client sees a network error instead of a 401. The portal is not affected when it calls the API same-origin through its proxy.

### Router mounting

- Every router: `/v1/<resource>` and `/<resource>`.
- `health.router` and `freeswitch.router` are mounted once, without `/v1`.
- `calls.router` is mounted only when `config.api_calling_enabled()` is true at import.
- `ivr.router` and `ivr_assist.router` share the `/v1/ivr` prefix.
- `main.py` registers `ivr.IvrApiError` → `ivr_error_handler`.

---

## Routers

Endpoint lists and per-route auth are in `docker/api/CLAUDE.md`. This section holds what you need to know before editing each file.

### auth.py

- Models: `LoginRequest`, `RegisterRequest`, `UpdateMeRequest`, `UserUpdate`, `UserOut`.
- Login joins `users` to `customers` for `account_type` and the UCaaS flag.
- **Login does not enumerate accounts.** The password is verified first. An unknown email still runs one bcrypt check against `_TIMING_EQUALISER_HASH` (cost 12, the same as `hash_password`) so it takes about as long. An unusable stored hash is a 401, not a 500.
- Roles: `admin`, `support` (migration 39), `user`, `readonly`. Statuses: `active`, `disabled`.
- `/team` derives its scope from the JWT only, never from a client-supplied id.

### health.py

- `/health` checks the database (`SELECT 1`) and Redis (`ping`), and always returns 200.
- The Redis check only inspects the existing client. It never reconnects, so a dead Redis does not cost a connection attempt per probe.
- `/health/detailed` adds `schema` from `db.schema_check.check_cdr_schema()`, time-bounded.

### customers.py

- `compute_billing_estimate` (`/me/billing`, `/{id}/billing`): an RCF line by provisioned `rcf_numbers`, a SIP Trunking line for trunk and hybrid, an API Calling line only when the flag is on.
- Voicemail has no estimate line (owner decision O1). The commented-out block shows the shape if it is ever priced.
- `traffic_grade` accepts `enterprise` or `premium` (`TRAFFIC_GRADES`). The validator maps legacy values.
- **Account numbers** (migration 66): field names and input rules are in `services/customer_account_numbers.py`, shared by create and update through the `AccountNumbers` model. Never log them.
  - `PUT` uses the fields actually sent for these five only, so `null` clears. Every other field keeps `exclude_none`.
  - The validator raises `RequestValidationError` itself, so the 422 never repeats the refused value.
  - Write to `customers` through `_write_customer`: PostgreSQL's constraint error carries the whole row, and that must not reach the log.
- Delete is one transaction over `rcf_numbers`, `api_dids`, `trunk_dids`, `trunk_auth_ips`, `sip_trunks`, `api_credentials`.
- Delete refuses with 409, never a foreign-key 500, when the customer has a live mailbox or an active voicemail key, or an erased key tombstone (migration 54 `ON DELETE RESTRICT`). The guard checks `voicemail_schema_present`, so it works before 54.
- Balance: `available = balance + credit_limit`.

### rcf.py

- Reads are tenant-scoped. Create and delete are admin-only. Update is for writers, tenant-scoped.
- `failover_to` is stored, validated and editable, but nothing routes on it (`docker/freeswitch/scripts/inbound_router.lua` never reads it). An open product decision, left as is.
- `forward_to` accepts E.164 or a 3 to 6 digit extension. A tenant may not set an extension, because FreeSWITCH dials a local extension as `user/<ext>@domain` (the internal directory). The rule fires only when a tenant sends `forward_to`; existing rows are untouched.
  - Mismatch to know about: FreeSWITCH's `is_local_extension` matches only `10xx` (`^10%d%d$`). Any other extension an admin stores is not dialled as a local user.
- `ring_timeout` is 5 to 120 seconds.
- `{identifier}` is a numeric id or an E.164 DID.

### calls.py (retired product)

- Mounted only by flag; every route also depends on `config.require_api_calling_enabled`.
- **STIR attestation-A gate.** The `from_did` lookup in `create_call` (an enabled `api_dids` row plus the tenant check) is the ownership proof that justifies attestation A. The originate site passes `stir_attest="A"`. Do not weaken that lookup without revisiting the STIR policy.
- CPS uses the Redis sliding window (`check_cps_limit`); velocity (calls per minute) is a second guard.
- The per-call fee is a `BackgroundTasks` job that decrements `customers.balance`.
- Status reads `active_calls` first, then `cdrs`.
- Tests: `tests/test_api_calling_retired.py` (flag off), `tests/test_api_calls.py` (flag on).

### trunks.py

- Auth types: `ip`, `credential`, `both`.
- `_check_trunk_owner` scopes every sub-resource by the parent trunk's customer.
- `TrunkIP` validates in the model: one host address via `ipaddress`, stored as `str(ip)`; `description` at most `TRUNK_IP_DESCRIPTION_MAX` (100).
- The admin-only `POST /trunks` `auth_ips` list is older code: its `::inet` failure is caught as a 422 that echoes the database error.
- `/stats`: channel count from ESL `show channels as json`, plus last-hour CDR aggregates.
- `_reserve_former_trunk_dids()` upserts each former DID's pool row to `reserved` in one statement inside the delete transaction.
- Removing an IP invalidates `trunk_ip:{ip}`.

### cdrs.py

The largest router. Ingest is billing-critical: a mistake here loses or double-counts billable rows.

**Field extraction**

- Fields come from `variables`, `callflow[0].caller_profile` and the top-level `core-uuid`.
- `caller_id_number` is cleaned of SIP `"Display" <+1234>` formatting.
- Durations in milliseconds: `duration_ms` ← `mduration`, `billable_ms` ← `billmsec`, falling back to seconds × 1000 (`_ms_duration`).
- Timestamps: `*_uepoch` (microseconds), falling back to `*_epoch` (`_leg_timestamp`).
- Rounding happens once, in the rater.

**The INSERT and its tiers**

- The INSERT binds 73 positional parameters, each with an explicit `::type` cast.

| Parameters | Columns | Migration |
|---|---|---|
| `$1`–`$49` | base columns and RTP metrics | 05, 16, 18 |
| `$50`–`$53` | `origin_customer_id`, `terminating_customer_id`, `on_net`, `on_net_hops` | 23 |
| `$54`–`$55` | `inbound_carrier`, `inbound_carrier_pop` | 40 |
| `$56`–`$57` | `stir_outcome`, `stir_eff_actual` | 47 |
| `$58`–`$60` | `leg`, `call_id`, `leg_attempt` | 48 |
| `$61`–`$73` | `_QUALITY_COLUMNS` | 50 |

- `_execute_cdr_insert` catches `asyncpg.UndefinedColumnError` and steps down: 73 → 60 (pre-50) → 57 (pre-48) → 55 (pre-47). Each tier is a strict tail truncation; nothing is renumbered.
- It logs ERROR once per 300 s per worker per tier, naming the remedy.
- Any other missing column is not swallowed; it surfaces as `status=error`.
- B rows may use the pre-50 tier and never lower (`allow_fallback=False`). A B row without `leg` would count as a call, so it is dropped with an ERROR instead.
- Duplicates: `WHERE NOT EXISTS (SELECT 1 FROM cdrs WHERE uuid = $1)`. `cdrs` has a composite primary key for TimescaleDB, so `uuid` alone is not unique by constraint.

**After the INSERT (each its own statement, none affects the 200)**

- `cdr_refresh_call_quality($1::varchar, $2::timestamptz)` on every A and carrier-B ingest. See [Call quality](#call-quality).
- `_apply_ivr_columns` (migration 60): one UPDATE when the A-leg carries any `ivr_*` variable.
  - Junk becomes NULL: exit must match `^[a-z_]{1,16}$`, `transfer_to` must be E.164, path is cut at 512 with `…`, seconds are clamped at 0 or more.
  - No `ivr_*` variable → no statement at all.
- `_apply_premium_fallback` (migration 65, TED contract C7): one UPDATE setting `term_premium_fallback = true` when the A-leg carries `term_premium_fallback=1`. FreeSWITCH sets it when a `premium` customer's call found no Tier 1 carrier and used the full list.
- Both pin `uuid` and `start_time`, so they touch one chunk. A missing migration is a rate-limited ERROR with the remedy; the call row still lands. Their columns are deliberately not in `REQUIRED_CDR_COLUMNS`.

**On-net and attribution columns**

- `customer_id` stays the terminal customer, so `rate_cdr()` is unchanged. Off-net: `origin_customer_id == customer_id`, `on_net=false`. See `docs/ONNET_ROUTING_DESIGN.md`.
- `inbound_carrier` and `inbound_carrier_pop` are the FreeSWITCH channel variables, stored verbatim. Absent or empty → NULL.

**A/B leg split** (contract `docs/CDR_LEG_SPLIT_CONTRACT.md`, which wins over the plan)

- Every A-leg writes `leg='A'`, `call_id=uuid`, `leg_attempt=NULL`.
- A B-leg body becomes a `leg='B'` row only when all hold:
  - it is a B-leg by topology (below);
  - it carries `cdr_leg=B` and `cdr_carrier_leg=true`;
  - `CDR_B_LEG_ROWS` is on.
- A B row's attribution comes only from the `cdr_*` variables (`_b_leg_row_context`): `customer_id`, `product_type`, `trunk_id`, the on-net set, `inbound_carrier*`, `sbc_id`, `call_id` = `cdr_call_id`, `leg_attempt` = `cdr_leg_attempt`. `direction` is forced to `'outbound'`.
  - Never from the ingest defaults (`customer_id=0`, `direction='inbound'`, `product_type='trunk'`).
  - Missing `cdr_customer_id`, `cdr_call_id` or `cdr_product_type` → ERROR and dropped.
- Timing, durations, destination, caller, hangup, quality and STIR outcome are the B channel's own.
- B rows get no `call_attestations` write. Otherwise `GET /v1/stir/attestation-summary` would double-count.
- Any other B-leg (no `cdr_carrier_leg`, flag off, on-net PBX delivery) writes no row.
- A body FreeSWITCH calls an A-leg that still carries `cdr_leg=B` (the variable leaked through `export` without `nolocal:`) is kept as the A row, with an ERROR.
- Result status for every B-leg body is `b_leg`. Still HTTP 200.

**B-leg detection by topology (billing-critical: a false positive is a lost billable row)**

- A body is a B-leg exactly when `mod_json_cdr` itself would call it one:
  - `callflow[].caller_profile.originator` is present in the JSON, or
  - `variables.originating_leg_uuid` is set (FreeSWITCH assigns it to originated peer channels only).
- Not detectors, and why:
  - `signal_bond` and `bridge_uuid` are set on both legs. Using either would drop every bridged RCF A-leg.
  - `other_leg_unique_id` is not a channel variable at all (it is an event header), so it is a resolver only.
  - `direction=outbound` alone is not a B-leg: API and ESL-originated first legs are outbound.
- Interlock: a resolved A-leg uuid equal to the body's own uuid is incoherent and falls back to the INSERT path.
- `log-b-leg` is `true` in `docker/freeswitch/conf/autoload_configs/json_cdr.conf.xml` (live since 2026-09-24). Every originated B-leg posts its own CDR, so this detection runs on every bridged call.
- Code: `services/stir_outcome.b_leg_a_uuid`. The FreeSWITCH source lines behind each statement are cited in the comments there and in `cdrs.py`.

**STIR outcome**

- Source: `variables.stir_outcome` first. `inbound_router.lua` resets the capture slots before every bridge attempt, reads `sip_rh_X-Stir-Outcome` / `sip_ph_X-Stir-Outcome` after it, pins the value and deletes the raw slots.
- Fallback: `variables.sip_rh_X-Stir-Outcome`, case-insensitive. This is what a FreeSWITCH without that Lua leaves behind.
  - Caveat: without the Lua nothing resets the slot between attempts. If the final attempt fails locally, the header from an earlier failed attempt survives and describes the wrong attempt.
- Format: `eff=<div|A|B|C|base-only|unsigned>;mode=<…>;identities=<n>;base=<n>;div=<0|1>;stripped=<n>`. The raw string goes to `cdrs.stir_outcome`; the `eff=` token to `cdrs.stir_eff_actual` (bounded to 255 characters).
- `_b_leg_stir_update`: a B-leg may only `UPDATE cdrs SET stir_outcome, stir_eff_actual WHERE uuid = <A-leg uuid>`, and only from an **answered** carrier leg. A failed failover attempt never overwrites the winner.
  - No time predicate: `uuid` is a point lookup on `idx_cdrs_uuid`, and any window would silently drop disk-fallback CDRs re-ingested days later.
  - A-leg uuid resolved from `originator_caller_profiles[0].uuid` → `originating_leg_uuid` → `other_leg_unique_id` → `bridge_uuid` → `signal_bond`.
  - If the A row is not there yet (a race), it is a no-op with a log line. No retry.
- The intent-derived `call_attestations` upsert (`_store_call_attestation`) is A-leg only.
- **One badge serializer:** `services.stir_outcome.badge_fields` produces the five `stir_*` keys on every CDR-shaped response.
  - The CDR list and detail fetch intent by a scalar sub-select on `call_attestations`. A JOIN would make the filter builder's unqualified `customer_id` ambiguous.
  - The attestation and Homer paths fetch actual by `LEFT JOIN LATERAL … cdrs c WHERE c.uuid = ca.call_id … LIMIT 1`.

**`sip_code` precedence** (`_derive_sip_code`)

1. `sip_term_status`
2. `proto_specific_hangup_cause` (`sip:N`)
3. `last_bridge_proto_specific_hangup_cause` (`sip:N`). An answered call accepts it only when it is a 2xx; an unanswered call accepts any code.
4. 200 if answered (`answer_epoch > 0`)
5. `sip_invite_failure_status`
6. NULL

Why this order:

- `sip_term_status` is set only on the leg that received the BYE or whose dialog ended with a status. It is never mirrored to the partner.
- `last_bridge_proto_specific_hangup_cause` is written by every originate attempt, not only the answered one. After 503 → answered, the A-leg keeps a stale `sip:503`. That is why an answered call trusts it only when it is a 2xx.
  - The variable name is assembled by token pasting in FreeSWITCH, so grepping the literal finds nothing.
- Rule 4 fixed the "NULL on most answered calls" bug: the INVITE completed 200 OK and FreeSWITCH sent the BYE, so no leg-local status exists.
- `sip_invite_failure_status` can be stale on the local leg (the success branch clears it on the partner only), so it sits below the answered rule.

**`freeswitch_node`** (`_derive_fs_node`)

1. `variables.fs_node` (set by the FreeSWITCH Lua from `FS_NODE_ID`; the only source that tells fs-1 from fs-2)
2. `variables.fs_zone`
3. top-level `switchname`, only if it is not the shared default `voiceplatform`
4. zone from `local_media_ip`: `192.168.10.x` east, `.20.x` west, `.30.x` central → `"<zone>-fs"`. Present only once media is negotiated.
5. NULL

- `FreeSWITCH-Hostname` is an event header, never a channel variable. It does not exist in a `mod_json_cdr` body.
- Deliberately not consulted:
  - `sip_local_network_addr` and `advertised_media_ip`: both profiles advertise the public IP, so they never carry a `192.168.x` address.
  - `core-uuid`: an opaque per-process id. Every dashboard zone CASE ends in `ELSE 'east'`, so a non-zone string would count West and Central failures as East.

**Query side**

- `_build_cdr_filters` is shared by the list, the total and every summary grouping, so they agree.
- `ONE_ROW_PER_CALL_SQL` = `leg IS DISTINCT FROM 'B'`.
- `call_id=` compiles to `(call_id = $n OR uuid = $n)`, chosen over `COALESCE(call_id, uuid) = $n` so `idx_cdrs_call_id` and `idx_cdrs_uuid` can BitmapOr. It replaces the date window; the page is capped at `CALL_ID_LOOKUP_LIMIT` (50).
- Staff rows add `_STAFF_LEG_COLUMNS_SQL` (`leg`, `COALESCE(call_id, uuid)`, `leg_attempt`).
- Other one-row-per-call surfaces: `trunks.py` stats, `sbc.py`, `search.py` DID history, `calls.py`, every report, `scripts/backup/asr_guard.sh`.

**Tests:** `tests/test_cdr_leg_split.py`, `test_cdr_onnet_ingest.py`, `test_cdr_stir_outcome.py`, `test_cdr_schema_guard.py`, `test_cdr_quality_metrics.py`, `test_cdr_search_filters.py`, `test_cdr_activity.py`.

### search.py

- DID search reads the `number_routing` view joined to `customers`, with LIKE on normalised digits.
- It pages first (`ORDER BY did, product precedence`), then builds `details` for that page only, by correlated sub-selects on `product_ref_id` / `trunk_id`.
- The rcf, api and trunk shapes are byte-identical to the old per-table union (golden-compared in `tests/test_customer_numbers.py`).
- Totals come from `COUNT(*) OVER()`.

### number_inventory.py

- `did_inventory` is the pool. `POST /rcf` and `POST /trunks/{id}/dids` never write it, which is why `/owned` reads `number_routing` instead.
- **Carrier attribution** (migrations 41, 42): `source` (`bandwidth_sync` or `manual`), nullable `carrier_trunk_id`, and a `carrier` column (NULL means legacy Bandwidth).
  - `_CARRIER_COALESCE` = `COALESCE(d.carrier, ct.carrier, 'bandwidth')`.
  - The item shape folds it in Python (`_shape_item`). A SQL alias would silently return the raw NULL, because `d.*` already emits `carrier` and `dict(Record)` keeps the first.
- **`/add`:** normalises with `utils.phone`, dedupes in the batch, `ON CONFLICT DO NOTHING`. A carrier with only disabled trunks counts as unknown (404). A bad trunk is 422 (body consistency).
- **Sync ownership guard:** `_compute_sync_sets()` manages only `source='bandwidth_sync'` rows, even when a manual row's DID shows up in the Bandwidth feed.
- **`PUT /{did}/carrier-trunk`** accepts a disabled trunk (attribution is metadata). Setting a trunk also sets `d.carrier`; clearing it leaves `d.carrier`.
- **`/my`:** `did_inventory` rows UNION one `number_routing` fallback arm with the same `NOT IN did_inventory` predicates. Fallback-only rows have `assigned_at: null`.
- **`/request`:** the body is `Body(None)` because the deployed portal sends no body or only `{notes}`.
- **Release:** `request-release` appends an audit line to `notes`. The status values are in `docker/postgres/init/34_release_requested_status.sql`.
- **IVR assign** is `services/ivr/store.assign_number`: one transaction that locks the inventory row, refuses a DID already routed (409), inserts `ivr_numbers`, assigns the pool row and enables IVR for the customer. Voicemail assign takes `label`; only ivr takes `name`.
- Reconcile is `_reconcile_product_tables()`. It never touches `source` or `carrier_trunk_id`, and it has an `ivr` arm.
- Assignment changes invalidate the relevant Redis keys and are logged.

### voicemail.py

Contract: `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §4 and §5 (§4.9 and the §5 server notes are the as-built refinements). The router scopes; logic is in `services/voicemail/`.

- **Scope** (`vm_scope`, `vm_writer`, `vm_admin`): a voicemail-disabled customer gets `[]`, `enabled: false` or 404. Handler `detail` strings are short sentences the UI shows.
- **FreeSWITCH routes** carry `Depends(require_ingest_secret)`. Every route under `/fs/` must: the middleware exempts the whole prefix.
- **Deposit** (`deposit.py`):
  - strict `X-VM-Meta` (`meta.py`);
  - 10 MB cap: 413 on Content-Length before reading, plus a streamed counter;
  - 5 concurrent per worker, else 503 with `Retry-After: 2`;
  - WAV parse that tolerates a wrong size field (`wav.py`, mirrors the FreeSWITCH Lua);
  - a `pending` row first, with a fencing token and lease (`deposit_attempt_id`, `deposit_lease_until`);
  - idempotent on `msg_uuid`: stored → 200 same id; live lease → 503; failed or expired → takeover; purged → 409;
  - an 11 s deadline that does not cancel the seal. Late seals finish in the background under a renewed lease;
  - the `deposit` audit row is in the same transaction as `stored`.
- **Playback:** decrypt once per token per worker into `audio.PLAYBACK_CACHE` (64 MB). Audit `play` / `download` / `greeting_play` once per token across workers (`uq_vm_access_log_playback_jti` + `ON CONFLICT DO NOTHING`) before serving. Audit failure → 503. HEAD is answered from `size_bytes`.
- **Lifecycle** (`mailboxes.py`):
  - `create_mailbox` ensures the KMS key before the claim transaction. DID claim, box, `voicemail_enabled=true` and audit are atomic.
  - `delete_mailbox` marks deleted, frees the DID and audits, then purges objects and rows. Leftovers go to retention.
  - `erase_customer` destroys the KMS key first.
- **Transcription** (`transcripts.py`; plan §10 and §13; owner decisions in §0.1 win):
  - The message list stays one query: `LEFT JOIN voicemail_transcripts` (`vmt.SUMMARY_COLUMNS`, `SUMMARY_JOIN`). No row → `pending` if the mailbox transcribes, else `disabled`.
  - Turning a mailbox's transcription off flips its `pending` rows to `disabled` in the same transaction.
  - Reads decrypt through `vmt.SLOTS` (4 per process, 2 s wait → 503). A slot is held until KMS returns even if the reader leaves; that bounds the shared I/O pool.
  - Snippets share the slots with one 2 s budget and one audit row per batch.
  - **Gotcha:** never bound an `UPDATE … WHERE id IN (SELECT … LIMIT n FOR UPDATE SKIP LOCKED)`. A rescanned subquery skips rows the same command already updated, so the UPDATE exceeds `n`. Use `WITH pick AS MATERIALIZED (…)` (`vmt.REQUEUE_SQL`).
- Tests: `tests/test_voicemail_api.py`, `test_voicemail_deposit.py` (runs the real FreeSWITCH Lua encoder), `test_voicemail_retention.py`, `test_voicemail_billing.py`, `test_voicemail_transcription_api.py`. Shared harness: `tests/voicemail_api_harness.py`.

### ivr.py

Contract: `docs/IVR_INTERFACES.md` §8.2 (customer) and §8.3 (admin). Plan: `docs/IVR_PRODUCT_PLAN.md`. The router scopes and runs the transactions; logic is in `services/ivr/`.

- **Errors:** `IvrApiError` bodies are `{"detail": <code>, …extra}`. `Issue` = `{code, message, node_id?, handle?}`.
- **Scope** (`ivr_scope`, `ivr_writer`): the voicemail pattern. `readonly` may also call the read-only POSTs `validate`, `simulate`, `playback-token`.
- **Entitlement:** `_require_entitled` → 403 `ivr_not_enabled`. `customers.ivr_enabled` is set from TED or by the first IVR number assign.
- **Never trust the browser (D2).** Publish compiles the stored draft at the given revision, in one transaction:
  1. `FOR UPDATE` the flow; check the revision (409).
  2. Take the per-customer advisory lock (`store.IVR_LOCK_CLASS`).
  3. Compile and apply the dial policy against the customer's live prompts, current numbers (`customer_numbers.owned_numbers_sql`) and the numbers bound to this flow (self-transfer).
  4. Check every prompt sha is in `ivr_prompt_audio` (`FOR KEY SHARE`, which blocks the audio garbage collector).
  5. Insert the immutable `call_flow_versions` row and flip `published_version_id`.
  - Any failure rolls back everything (tested with an injected trigger fault).
- **Drafts** are stored verbatim (unknown fields round-trip) after `compiler.check_graph_shape`: exactly one Start, valid unique ids, at most 200 blocks, 1000 edges, 512 KB.
- **Numbers:** the composite foreign key from migration 59 backs "same customer's flow". `name: null` clears; absent leaves it.
- **Prompts:**
  - Upload needs Content-Length, at most 24 MB raw; any PCM16 WAV at 8 to 48 kHz, mono or stereo, is converted to canonical.
  - Limits, checked under the advisory lock: 100 live prompts and 50 MB of distinct audio per customer.
  - Delete: the audio row is locked first, then the checks run. Audio is garbage-collected once no prompt row and no version plan references its sha.
  - Playback tokens are kind `ivr_prompt`, signed with `VOICEMAIL_PLAYBACK_SECRET`.
  - Preview limiter: a Redis fixed window shared by all workers; an in-process sliding window, per worker, when Redis is down.
- **TTS render cache:** key `sha256(engine_version|voice|text)` → canonical sha, in an in-process LRU and Redis `ivr:tts:<key>` (30 days), used only while that audio row still exists.
  - Why: the TTS engine adds sampling noise, so two renders of the same text are not bit-identical. The cache is what makes the same text reuse one audio row.
- **Destinations:** the customer's numbers from `customer_numbers`, grouped rcf, voicemail, ivr, trunk, each with a human `detail`.
- **Admin:** `ADMIN_OVERVIEW_SQL` in `services/ivr/store.py` is one read-only query; its comment defines each count. Tenants never see a staff publisher's email (`published_by_email: null`).
- **Flow assistant hooks:** `assist_jobs.customer_flags` is the one reader of `ivr_enabled` / `ivr_assist_enabled`. Before migration 61 it returns `ivr_assist_enabled: None` and nothing references the missing column.
- Tests: `tests/test_ivr_api.py`, `test_ivr_compiler.py` (golden fixtures in `tests/fixtures/ivr/`), `test_ivr_policy.py`, `test_ivr_simulator.py`, `test_ivr_audio.py`, `test_ivr_migration.py`, `test_ivr_admin_overview.py`.

### ivr_assist.py

Contract: `docs/IVR_ASSIST_INTERFACES.md`. TED owns the AI step; this code never calls a model. The router validates and scopes, reusing `ivr.py`'s `ivr_scope`, `ivr_writer`, `_require_entitled`, `_scoped_flow`, `_check_draft`. `services/ivr/assist/jobs.py` raises `AssistRejected(status, code, **extra)`, which the router turns into `IvrApiError`.

**Request handling**

- The message has control characters replaced by spaces and is trimmed.
- The base graph is, in order: the refine job's proposal; else `draft_graph`; else the stored draft. A draft with only the seeded Start sends `base: null`.
- An unknown, foreign or older-than-24-h `conversation_id` silently starts a new conversation. The response carries the id in use.

**The job** (`jobs.py`)

- The POST checks availability and the per-user rate limit (Redis fixed window; in-process when Redis is down).
- Then, in one transaction under `pg_advisory_xact_lock(6101, customer_id)`: stale-job sweep, one running job per flow (also a unique partial index), the per-customer UTC-day cap, refine and conversation resolution, a 90-day retention batch (500 rows), INSERT.
- The worker is an asyncio task in the accepting process, held in the module set `_TASKS` (a strong reference, so it is not garbage-collected).
- It holds no database connection while TED works. Any API worker answers the poll from `ivr_assist_jobs`.
- It stores the result with `WHERE status='running' AND created_at > now() - 300 s`, so a late worker cannot overwrite a job that already reads as failed.
- History sent to TED: the customer message and the assistant's summary, question or refusal of each done job, last 10 turns.
- `max_new_prompts` = min(20, 100 − live prompts), so Accept never exceeds the prompt cap.
- `pipeline.run` has a 280 s deadline after which it starts no new TED call.

**Wire** (`ted_client.py`)

- `POST {TED_BASE_URL}/api/triggers/crag/ivr-assist`, header `X-TED-Trigger-Token`.
- Body: `{"v": 1, "payload_b64": <base64url, no padding, of the UTF-8 JSON request>}`. One opaque field, so TED's edge filter never inspects customer prose.
- The request is validated against `assist_request.schema.json` before sending, and the 200 body against `assist_response.schema.json`.
- The schemas in `services/ivr/assist/schemas/` are byte copies of `docs/ivr_assist/` (a test compares the bytes). `schema.py` evaluates them and refuses any keyword it does not implement.

| TED answer | Job error code |
|---|---|
| 400, 409, 413, 502, anything unexpected | `assistant_failed` |
| 401 (logged ERROR), 503, timeouts, network, other 5xx | `assistant_unavailable` |
| 429 | `assistant_busy` (+ `retry_after_s`) |

**Privacy** (`aliases.py`)

- Every text sent goes through `AliasBook.alias_text`: the message, history, number labels, prompt names and texts, block labels, compiler issue messages.
- NANP numbers in any common form become `[D<n>]` (one of the customer's numbers) or `[N<n>]` (any other number; stable for the conversation, at most 20).
- `+`-international numbers and any other run of 7 or more digits become `[number removed]`.
- Labels are the number's name or a neutral phrase ("Forwarding number 1"). No customer id, name, email or DID is sent.
- Property test: no request for any eval case contains a phone number (`tests/test_ivr_assist_eval.py`).

**Propose and repair** (`pipeline.py`, no database)

- The proposal is converted back to a draft: model node ids kept, new `e_<nanoid>` edge ids, every position `{x:0, y:0}`, new messages as negative placeholder prompt ids `-1 … -20`.
- It is compiled with the customer's real `CompileContext` plus a synthetic `PromptRef` per new message.
- Compiler errors go back to TED with `round: "repair"`, at most 2 repairs.
- A proposal that still has errors is returned with them in `issues`. It is not a failed job.
- A reference that resolves to nothing becomes something the compiler rejects, so the repair sees it.

**Eval and tests**

- `python -m services.ivr.assist.eval --cases -` runs 36 cases with synthetic customers; exit 0 means all pass. `--ted-url URL --token-stdin` runs against another TED, with the token as the first line of stdin.
- Tests: `tests/test_ivr_assist_unit.py`, `test_ivr_assist_api.py`, `test_ivr_assist_pre61.py` (deploy-order guard), `test_ivr_assist_eval.py`, `test_ivr_assist_migration.py`. The strict fake TED is `tests/ivr_assist_fake_ted.py`.

### carriers.py

CRUD for `carrier_gateways`, display cards only. `POST /{carrier_id}/test` probes reachability.

### carrier_trunks.py

CRUD for `carrier_trunks`. Two SQL contracts ride its column names; the readers and the column list are in `docs/agents/DATABASE.md`.

- **Uniqueness** (migration 53): one ingress row (`inbound`/`both`) and one egress row (`outbound`/`both`) per `source_ip`, plus UNIQUE (carrier, pop). Any lookup by IP must filter direction.
- `_conflict_409` maps each unique index to its own 409: ingress slot, egress slot, the legacy pre-53 `carrier_trunks_source_ip_key`, and carrier + pop.
- `source_ip` is validated with `ipaddress` (a bare IP, no CIDR) and returned as `host(source_ip)`.
- `traffic_class` is `any`, `ld` or `tollfree`.
- PUT uses `exclude_unset`, so nullable fields can be cleared. `carrier` is immutable: delete and recreate to re-home an IP.
- `tier1` arrives with migration 64 (two comments in this file say 63).

### carrier_status.py and live_trunk_stats.py

- Both are ingest-plus-read pairs fed by the ops-agent sidecar on each SBC (`docker/carrier-monitor/CLAUDE.md`).
- `_bearer_ok` compares with `hmac.compare_digest` and fails closed when the token is unset.
- The ingest validates, swallows transient database errors, and returns 200.
- Limits: 100 trunks per carrier-status report, 5000 per live-trunk-stats report.
- They upsert `carrier_trunk_status` (one row per carrier target per SBC) and `live_trunk_stats` (one row per customer trunk per SBC). The reads serve the `carrier_trunk_health` and `live_trunk_health` views.

### rates.py, tiers.py, sbc.py, stir.py, billing.py, sipp.py, freeswitch.py

- **rates.py:** `rate_tables` / `rates`. Static routes (`/margins`, `/lookup`) are declared before `/{rate_id}`.
- **tiers.py:** `GET /api` stays registered while retired so `/api` never falls into `/{tier_id}`'s integer parse (which would be a 422).
- **sbc.py:** aggregates `cdrs.sbc_id` (`docker/postgres/init/18_sbc_id_column.sql`).
- **stir.py:** group-by counts over `call_attestations`, filtered by `created_at`.
- **billing.py:** `_resolve_customer_id` enforces tenant isolation. Its docstring cites `docs/PAYMENTS_SYSTEM_DESIGN.md`, which is not in the repo.
- **sipp.py:** forwards to `SIPP_SERVICE_URL` when set. There is no mock path.
- **freeswitch.py:** always returns `FS_NOT_FOUND_XML` with 200. Never return a bare 404 to `mod_xml_curl`; it logs an error on every call.

### metrics.py

Contract: `docs/CALLS_ACTIVE_API.md`.

- One constant PromQL text, `CALLS_BY_NODE_QUERY`. The caller's two integers only set `start`, `end` and `step`.
- The query returns one series per FreeSWITCH node. The router adds them and reports how many nodes each point is made of.
- **Per node:** the newest `freeswitch_calls_active` at the mark, at most 60 s old (`FRESH_S`, written as `last_over_time(...[60s])`), reduced `max by (freeswitch_node, zone)`, and kept only if `freeswitch_esl_scrape_ok` was 1 at least once in those 60 s.
  - Why the last rule: the exporter repeats its last-good count while FreeSWITCH does not answer.
- **Snapshot**, not average or peak.
- **Time grid:** `end` = the newest multiple of the step at least 30 s old (`SETTLE_S`). `start` = the first multiple at or after `end - hours`.
- **Failure:** the two upstream reads share one 5 s limit (`UPSTREAM_TIMEOUT_S`). Anything wrong (unreachable, non-200, non-JSON, wrong shape, a sample off the grid, a non-finite or negative value) → 503. Never a 500, never an empty series.
- Tests swap `_client` (an `httpx.MockTransport`) and `_now`: `tests/test_metrics_calls_active.py`.

### homer.py and its helpers

Queries qryn (a Loki-compatible API over ClickHouse) and ClickHouse directly.

**Modules**

| File | Holds |
|---|---|
| `homer.py` | The routes, upstream clients, `CANONICAL_ALIASES` |
| `homer_pipeline.py` | Dedup, causality ordering, hairpin marking, needle normalisation. Stdlib only |
| `homer_correlation.py` | X-CID parsing, windows, ClickHouse SQL, leg groups |
| `homer_index.py` | Number-index lookup SQL with query parameters, coverage, limit errors |
| `homer_pcap.py` | Edge versus internal classification, pcap bytes. Stdlib only |

`homer_pipeline.py` and `homer_pcap.py` are stdlib-only on purpose: their tests load them by file path, with no FastAPI installed.

**A/B leg correlation** (`_correlate_legs`)

1. X-CID harvested from the fetched INVITEs.
2. A ClickHouse `samples_v3` X-CID scan bounded to each A call's setup window, then fingerprint → `call_id` through `time_series`.
3. The `cdrs` B rows (isolated from failure, 3 s limit).

- The capture agent's `call_id` label is each packet's own Call-ID. There is no A-leg label.
- Leg fetches go straight to ClickHouse with `IN (...)`, chunked and paginated. qryn's regex engine returns 500 on large Call-ID alternations.
- `correlation_truncated` is deprecated.

**Storage quirks the pipeline must survive** (`tests/fixtures/homer_ground_truth_20260610.md`)

- Some rows carry an ingest timestamp 15 to 20 ms late, so display order comes from SIP causality, not timestamps alone.
- Up to 3 stored copies of one on-wire message; `_deduplicate_results` keeps the copy with the most trustworthy timestamp.
- Rows where source and destination are both the SBC VIP are real and must be kept.

**Number index (2026-11-03)**

- Three search paths: `call_id` (label lookup), `index`, `scan`.
- `index`: full numbers (10 or more digits) match exactly; shorter needles are partials. 50 calls per page, newest first, paged by call.
- Rules for edits:
  - every value into ClickHouse is a query parameter (`{name:Type}` + `param_name=`) built in `homer_index.py`;
  - needles are digit-validated;
  - every direct ClickHouse request carries `CH_QUERY_CAPS` / `hx.INDEX_QUERY_SETTINGS` (read-only plus time, memory and bytes caps).
- The capability is cached 60 s per process. `_reset_capability_cache()` clears it; `tests/conftest.py` resets it per test.

**pcap export**

- `HEP_IP_ALIASES` in `homer_pcap.py` mirrors the Lua table in `docker/homer/scripts/ip-alias.lua`, entry for entry. The capture server rewrites IPs to names at ingest, so the on-wire IP is gone and this map restores it.
- `tests/test_homer_pcap_export.py` parses the Lua file and fails when the two differ. Edit both together.

**Tests:** `tests/test_homer_leg_correlation.py`, `test_homer_index_search.py`, `test_homer_number_search.py`, `test_homer_pipeline.py`, `test_homer_pcap_export.py`, `test_homer_west_teardown.py`. Shared ClickHouse fake: `tests/homer_ch_fake.py`. The materialised view against a real ClickHouse: `scripts/homer/test_sip_number_index_clickhouse.py` (local Docker, not in CI).

### onboarding.py

The payload contract is in `docker/api/CLAUDE.md` → "Onboarding". Implementation notes:

- `KycPayload` holds `is_high_volume`, `standard: KycStandard`, `high_volume: KycHighVolume | None`, and the two capacity declarations. `KycPayload.validate_high_volume` applies the threshold.
- The old 50,000 calls per month validator on `OnboardingSubmit` is gone. `monthly_volume` is informational only.
- `alternate_phone` reuses `utils.phone.normalize_e164`. Originating and signaling IPs share `_validate_ip_or_cidr` (private ranges are accepted; the check is syntactic).
- `ProductsPayload` validates "present if and only if selected" in both directions. Blocks: `RcfIntake`, `TrunkIntake`, `ApiIntake`, `VoicemailIntake`, `IvrIntake`.
  - `RcfIntake` uses `Literal`s of the exact form option strings. DID counts contain en dashes and porting options contain em dashes; copy them, do not retype.
- `kyc` is bound `$11::jsonb` and `products` `$12::jsonb`, both through `json.dumps`.
- The server stamps `form_version`. A document without `ivr` keeps the v1 key set.
- Legacy top-level RCF fields (`did_count`, `porting`, `current_carrier`, `forwarding_setup`) are optional and nullable (migration 36). When `rcf` is selected the INSERT backfills them from `products.rcf` so older admin queries still work.
- Migrations: `35_onboarding_kyc.sql`, `36_onboarding_products.sql`. The v2 capacity fields ride in the JSONB; no migration was needed.

---

## Call quality

Contract: `docs/CALL_QUALITY_ACCURACY_PLAN.md`. Migrations 50 and 51.

**One model, one grade**

- `services/call_quality.py` is pure and stdlib-only. The FreeSWITCH lab (`docker/freeswitch/lab/eval_cdrs.py`) imports it read-only.
- ITU-T G.107 E-model, packet-loss impairment only: `R0=93.2`, `ID=0`; G.711 `Ie=0`, `Bpl=25.1`; G.729 `Ie=11`, `Bpl=19`; an unknown codec is treated as G.711.
- MOS from R by Annex B. A clean G.711 call is **4.41**, not 4.50.
- `grade_for_mos`, on the stored 2-decimal MOS: great ≥ 4.34, good ≥ 4.02, fair ≥ 3.60, else poor.
- The SQL mirrors (`cq_r_factor`, `cq_mos`, `cq_grade`, `cq_grade_rank`, `cq_leg_status`) are float8-identical. `tests/test_cdr_quality_migration50.py` and `test_cdr_quality_migration51.py` enforce parity.
- Thresholds are named constants in `call_quality.py` only. `services/reporting.grade_for_mos` delegates to it.

**Rating rule, per leg (A and B rows), first match wins**

| Condition | `quality_status` | Result |
|---|---|---|
| Unanswered | `unanswered` | not graded |
| No `rtp_audio_in_packet_count` | `no_data` | not graded |
| Billable under 5 s | `short` | not graded |
| Inbound packets under 10 % of expected (`NO_RTP_RATIO`) and outbound at least 50 % (`ONE_WAY_MIN_OUT_RATIO`) | `no_rtp` | true one-way audio: grade poor, MOS NULL |
| Inbound under 10 % and outbound low or unknown | `no_media` | no audio either way: not graded, never counted as one-way |
| Under 250 packets | `low_sample` | not graded |
| Loss input missing | `no_data` | not graded |
| Otherwise | `rated` | carries mos, r_factor, loss, jitter, burst_ratio |

- "Expected" is `billable_ms / ptime`.
- Only `rated` rows carry numbers. Everything else is NULL. A 0 means a measured zero.

**Ingest** (`_extract_quality_metrics` → `cq.assess_leg`)

- Patched FreeSWITCH (`rtp_audio_in_qpatch=1` plus `rtp_audio_in_seq_*`): `quality_source='fs_patch_v1'`, loss = `100 * seq_lost / seq_expected`, burst ratio from `seq_loss_events`, RFC 3550 jitter.
- Unpatched FreeSWITCH: `fs_legacy`, loss from `rtp_audio_in_jitter_loss_rate` (a 0 to 1 fraction; a value above 1 is logged and treated as a percent), burst ratio 1, jitter NULL. Jitter is never invented.
- `quality_pct` and `jitter_min_ms` are always NULL.
- Raw FreeSWITCH values go to `fs_mos`, `fs_quality_pct`, `fs_jitter_max_std_ms`, `rtp_audio_in_skip_packet_count`. The last is what `packet_loss_count` used to hold; it is not loss.
- An extraction failure sets the whole set NULL with `quality_status='no_data'`. The status is never NULL.

**Call level: the worse direction**

- After its INSERT (inserted or duplicate), each A and carrier-B ingest runs `cdr_refresh_call_quality(<A uuid>, <this row's start_time>)`.
- It writes `call_quality_status`, `call_quality_grade`, `call_mos`, `call_quality_leg` on the A row, and is correct in either arrival order.
- A missing function is a rate-limited ERROR. Other failures are a WARNING.
- Migration 55 replaced the function body after the 2026-10-23 disk-full incident. Re-applying 50 reverts it; re-apply 55 afterwards (`docker/postgres/CLAUDE.md`).

**Read side**

- `GET /v1/cdrs/{uuid}` adds `quality_by_direction: {caller_audio, callee_audio}` (the A row and the answered carrier B row). It is `null` on a B row.
- Tenant blocks carry only `tenant_redaction.TENANT_QUALITY_DIRECTION_KEYS`. Staff add `uuid`, `quality_source`, `packets_expected`, `packets_reordered`, `ssrc_changes`, `fs_mos`.
- Tenant allowlist includes: `quality_status`, `quality_grade`, `call_quality_status`, `call_quality_grade`, `call_mos`, `burst_ratio`, `loss_bursts`, `inbound_media_ratio`, `quality_by_direction`.
- Forbidden for tenants: `packets_expected` (a duration proxy), `rtp_audio_in_skip_packet_count`, `packets_reordered`, `ssrc_changes`, `fs_*`, `quality_source`, `call_quality_leg`.
- Rows from before migration 50 that are not backfilled (`quality_source IS NULL`) have `packet_loss_count` and `packet_loss_pct` nulled for tenants, because those held the old skip-counter meaning.
- Reports read `call_mos AS mos, call_quality_grade AS grade`. `no_rtp` shows "Poor" in the CSV; `no_media` shows "Not rated".

**Deploy**

- Migration 50 before the API build, then `docker/postgres/backfill/50_cdr_quality_backfill.psql`.
- Migration 51, then `docker/postgres/backfill/51_reclassify_no_media.psql`.
- No alerting or paging on quality (owner decision 2026-09-24). One-way audio shows on dashboards only.

---

## db/

### database.py

- Module-level `pool`. `init_db()` parses `DATABASE_URL` with a regex into user, password, host, port and database.
  - A URL the regex does not match falls back to the built-in default with no error. A password containing `:` or `@` would do this.
- Pool: `min_size=3`, `max_size=25` (4 workers → up to 100 connections to PgBouncer), `max_inactive_connection_lifetime=300`, `command_timeout=30`, `statement_cache_size=0`.
- Helpers: `fetch_one`, `fetch_all`, `execute`, `execute_many`, and `get_pool()` for transactions.

### schema_check.py

- `REQUIRED_CDR_COLUMNS` lists every column the ingest INSERT binds that is not in the base `05_schema_cdr.sql` table, with the migration that adds it: 47, 48 and the 17 columns of 50.
- Used at startup (CRITICAL log) and by `/health/detailed`.
- Remedy commands use `-v ON_ERROR_STOP=on` from migration 48 on.
- When the INSERT gains a column, add it here.

### redis_client.py

- Module-level `client`. Every helper returns `None`, `0` or `False` when it is unset, so the API never crashes on Redis.
- `init_redis()` retries 5 times, 2 s apart, then sets `client = None`.

| Function | Use |
|---|---|
| `cache_get`, `cache_set`, `cache_delete` | String cache with TTL |
| `incr_with_ttl` | Atomic increment with expiry |
| `get_velocity(customer_id)` | Calls per minute and daily spend counters |
| `invalidate_rcf_cache(did)`, `invalidate_trunk_cache(ip)` | Delete `rcf:{did}`, `trunk_ip:{ip}` |
| `sync_cps_tier_to_redis`, `get_cps_tier_from_redis` | The `account:{customer_id}:limits` hash. `sync_cps_tier_to_redis` has no caller in the tree |
| `check_cps_limit` | Lua-scripted sorted-set sliding window. Returns `(allowed, current_cps)`. Fails open when Redis is down |
| `get_current_cps`, `record_cps_hit` | Read or record without enforcing. Default `tier_type="api"`; the only caller is `calls.py` |

Keys the API uses:

- Written: `cps:{type}:{customer_id}`, `bandwidth:tns` (5 minutes), `ivr:tts:<key>` (30 days), the IVR preview and Flow assistant rate-limit windows.
- Written by the retired `calls.py` only: `vel:{customer_id}:cpm`.
- Read only: `spend:{customer_id}:{date}`.
- Deleted only: `rcf:{did}`, `trunk_ip:{ip}`. Nothing in the repo writes them.

The full key list and who else uses Redis: `docker/redis/CLAUDE.md`.

---

## auth/

### security.py

- `JWT_SECRET_KEY` is required. Importing the module raises `RuntimeError` without it.
- HS256. `JWT_EXPIRE_MINUTES` defaults to 480.
- `create_access_token(data)` adds `exp` and `typ: "session"`. Callers cannot override `typ`.
- `decode_access_token(token)` rejects a token whose `typ` is present and not `session`, and any token with an `aud`. Tokens from before `typ` existed stay valid until they expire.

### dependencies.py

| Function | Behaviour |
|---|---|
| `get_current_user` | Reads `request.state.user`; 401 if missing |
| `require_admin` | 403 unless `role == "admin"` |
| `require_support_or_admin` | `admin` or `support`. Whitelisted reads only |
| `require_writer` | `WRITER_ROLES` = admin, user. `readonly` → 403 "Read-only accounts can't change this." `support` → 403 "Support accounts can't change this." Unknown roles fail closed. It does not scope |
| `get_customer_filter` | `None` for admin; otherwise the caller's `customer_id`. A non-admin with no customer → 403 "No customer scope" |
| `get_support_read_filter` | As above, but admin and support get `None` |

Voicemail (`vm_writer`) and IVR (`ivr_writer`) have their own writer dependencies with the same semantics.

### user_status.py

`session_user_active(claims)` is the middleware's `users.status` re-check.

- `sub` must be a user id (1 to 2³¹−1), else refused without a lookup.
- One primary-key read: `SELECT status FROM users WHERE id = $1::int`. Allowed only if `active`.
- Per-process cache, `STATUS_TTL_S` = 30 s, bounded at `MAX_ENTRIES`. A disabled, deleted or re-enabled user takes effect within it; each uvicorn worker has its own cache.
- **Fail open:** no pool, a query error, or no answer within `LOOKUP_TIMEOUT_S` (2 s) → allowed, cached for `FAIL_OPEN_TTL_S` (5 s), one WARNING per `WARN_INTERVAL_S` (60 s).
  - Why: a database blip must not sign every customer and the TED service account out at once. Nearly every route needs the database anyway. The signature and expiry are still enforced.
- `_clock` is a module attribute so tests drive the TTLs. `reset()` clears the cache; `tests/conftest.py` calls it before every test.
- Tests: `tests/test_user_status.py`, `tests/test_tenant_write_guards.py`.

### ingest.py and playback.py

- `require_ingest_secret`: constant-time check of `X-Ingest-Secret`. 503 when `INGEST_SHARED_SECRET` is unset or short.
- `playback.py`: mints and verifies 120 s tokens with a separate key, `aud` and `typ` of `vm-playback`, bound to a kind (`message`, `greeting`, `ivr_prompt`) and an object id.

---

## middleware/

### auth.py (`JWTAuthMiddleware`)

- A Starlette `BaseHTTPMiddleware`. The exempt paths are listed in `docker/api/CLAUDE.md` → "Authentication and roles".
- `is_voicemail_exempt` and `is_ivr_exempt` are evaluated on `scope["path"]`, not `request.url.path`. The latter goes through `urlsplit`, which drops tab, CR and LF, so the two can disagree.
  - Any control character refuses the exemption.
  - A dot segment under the `/fs/` prefix refuses it too, so a proxy that does not normalise paths can never walk out of the prefix.
  - The audio patterns use `fullmatch` with `re.ASCII`.
- On failure it returns a `JSONResponse` with 401 directly. It never raises `HTTPException`.
- `/ws/*` is exempted, but no WebSocket route exists on this branch.

---

## services/

### esl_client.py

A raw TCP Event Socket client with no third-party library. Each command opens a new connection:

1. Connect to `FREESWITCH_ESL_HOST:FREESWITCH_ESL_PORT`.
2. Read `auth/request`; send `auth {password}`; read `+OK`.
3. Send `api {command}`; read until a blank line.
4. Close.

- Timeouts of 5 to 10 s. Any error returns `None`.
- `originate_call(uuid, from_did, to, customer_id, traffic_grade, webhook_url, timeout, stir_attest)` builds `sofia/external/{to}@{SBC_PROXY_IP}:5060`.
  - `sip_h_X-Carrier` is hardcoded to `primary`. `traffic_grade` is only a channel variable; it does not select the carrier.
  - `stir_attest="A"` adds `stir_attest`, `sip_h_X-Attestation`, `stir_attest_intent`, `stir_inbound_signed=0`. The header must ride the originate variables because this leg is the carrier-bound INVITE and no dialplan runs before it. Only `A` and `B` are honoured.
  - Reachable only through the retired `/v1/calls`.
- Also: `get_call_status` (`uuid_dump`), `hangup_call` (`uuid_kill`), `transfer_call` (`uuid_transfer`), `send_dtmf` (`uuid_send_dtmf`).
- `_send_esl_command` is shared with `trunks.py`, which is why the module stays.

### bandwidth_client.py

- OAuth2 `client_credentials` against `https://api.bandwidth.com/api/v1/oauth2/token`. The token is cached in the module and refreshed 30 s early; a 401 triggers one retry.
- The Numbers API returns **XML**. `xml.etree.ElementTree` parses `<TelephoneNumbersResponse>`; each number is normalised to E.164.
- Pagination follows `<Links><next>`: page size 500, safety limit 200 pages.
- Results are cached in Redis (`bandwidth:tns`, 5 minutes). On an upstream failure it serves the stale cache.
- `list_tns`, `get_all_tns`, `invalidate_cache`, `_credentials_configured` (the router answers 503 when false).

### Others

| Module | Note |
|---|---|
| `ledger.py` | Append-only ledger (migration 37). Read by `billing.py`; nothing in the tree writes it since the payments demo was removed |
| `call_pricing.py` | Rate-deck lookups for `rates.py`. `quote_call_price` is now unused |
| `cdr_activity.py` | Pure window and shaping logic for `/cdrs/activity`, plus `run_activity_query` with its own statement timeout |
| `stir_outcome.py` | `extract_outcome`, `parse_outcome`, `badge_fields`, `b_leg_a_uuid` |
| `cdr_export/` | Runs as its own container (`python -m services.cdr_export`). See its `README.md` |
| `utils/phone.py` | `normalize_e164` is the one normaliser. A bare 10-digit number gets `+1`; a number with a country code is never altered |

---

## History

- 2027-01: customer account numbers (migration 66, `services/customer_account_numbers.py`).
- 2026-12: guide restructured. Endpoint lists moved to `docker/api/CLAUDE.md`; ingest internals, call quality and Flow assistant internals moved here. Directory map completed (`utils/`, the Homer helpers, `carrier_status.py`, `live_trunk_stats.py`, `stir.py`, `billing.py`, `freeswitch.py`). Middleware order corrected.
- 2026-11: `metrics.py`; Homer number index; admin redesign (`/numbers/subscribers`, `/numbers/drift`, trunk deletes); `_apply_premium_fallback` (migration 65).
- 2026-10-25: `ivr.py`, `ivr_assist.py`, sealed voicemail deposit.
- 2026-10-23: voicemail and transcription; `customer_numbers.py` became the one definition of a customer's numbers.
- 2026-09-24: A/B leg split; `call_quality.py`; `sip_code` and `freeswitch_node` derivation rewritten.
- 2026-09-23: API Calling retired (`calls.py` kept, unmounted). Payments demo removed: `routers/payments.py`, `services/payments/`, `services/demo_seed.py`, `services/auto_recharge.py`.
