# Database — cross-component guide

How every component uses the PostgreSQL database: who reads and writes where, the PgBouncer rules, the migration process, and the two schema contracts the call path depends on.

Detail for each migration file, the roles and the replication procedures is in `docker/postgres/CLAUDE.md`. This guide links there instead of repeating it.

## Start here

**What it does**

- One database, `voip`: PostgreSQL 16 + TimescaleDB, one primary in East and one read replica per zone. State: LIVE since 2026-07-22.
- **The API is the only writer.** FreeSWITCH and Kamailio only read, from their own zone's replica.
- Every client connects through PgBouncer in transaction-pooling mode on `:6432`.
- `cdrs` is a TimescaleDB hypertable with compressed chunks. It has its own rules.
- Schema changes are numbered files, applied by hand by the owner.

**Key files**

| Path | What it is |
|---|---|
| `docker/postgres/init/NN_*.sql` | Schema and migrations `01`..`65` |
| `docker/postgres/CLAUDE.md` | What each migration does, apply procedures, roles, replication |
| `scripts/db/check_migrations.sql` | Read-only report of which migrations a database has |
| `docker/api/src/db/database.py` | The API's asyncpg pool |
| `docker/freeswitch/scripts/lib/db_client.lua` | FreeSWITCH's reads (DID lookup, `number_routing`, termination trunks) |
| `docker/kamailio/kamailio.cfg` | Kamailio `sqlops` reads (`trunk_auth_ips`, `carrier_trunks`) |
| `docker/api/src/services/customer_numbers.py` | The API's reader of `number_routing` |
| `tests/cdr_schema.py`, `tests/conftest.py` | The ephemeral PostgreSQL test harness |

**Commands**

```bash
# Run the database tests locally (needs PostgreSQL 16 binaries; see docs/agents/TESTING.md)
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rs

# Production: the owner runs these on the East primary (VM `services`). Agents do not.
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/NN_name.sql
```

**Rules**

- **Agents never touch production.** Deliver the SQL file, its test and a single-line command list. The owner applies it.
- **Writes go through the API to the East primary.** A replica is read-only; a zone component that needs to write posts to the API.
- **asyncpg needs `statement_cache_size=0`.** PgBouncer transaction mode cannot keep prepared statements.
- **Cast every bound parameter** (`$1::int`, `$2::timestamptz`). Without a prepared statement the server cannot infer types reliably.
- **Never DML `cdrs` without a constant `start_time` bound.** It decompresses every compressed chunk (2026-10-23 outage).
- **Never rename or drop a column of `number_routing` or `carrier_trunks`.** Lua and Kamailio name them in SQL strings.
- **Tenants never see rates, costs, routing internals or exact durations.** A column being readable by the `api` role does not make it tenant-safe; see `docker/api/src/services/tenant_redaction.py`.
- **A test that skipped did not run.** The database tests skip silently without PostgreSQL 16 binaries; CI fails on any skip.

**Read next**

| Task | Go to |
|---|---|
| Write a migration | [Migrations](#migrations), then `docker/postgres/CLAUDE.md` → Migration process |
| Add a `cdrs` column or write DML on `cdrs` | [The `cdrs` hypertable](#the-cdrs-hypertable) |
| Add a product (a new kind of number) | [`number_routing` contract](#number_routing-contract) |
| Add a carrier or a trunk column | [`carrier_trunks` contract](#carrier_trunks-contract) |
| Query from the API | [PgBouncer rules](#pgbouncer-rules), then `docker/api/src/CLAUDE.md` |
| Query from FreeSWITCH Lua | `docker/freeswitch/scripts/CLAUDE.md` |
| Replica lag, slots, failover, restore | `docker/postgres/CLAUDE.md` → Multi-Zone Replication; `docs/runbooks/DB_FAILOVER_RUNBOOK.md`; `docs/runbooks/DB_RESTORE_RUNBOOK.md` |
| Run a database locally | `docs/agents/LOCAL_DEV.md` |
| How the test databases are built | `tests/CLAUDE.md` |

---

## Who reads and writes where

| Component | Connects to | Does | Role |
|---|---|---|---|
| API (East, VM `services`) | PgBouncer on the same host, `host.docker.internal:6432` → the primary | All writes: provisioning, CDR ingest, voicemail, IVR. All API reads | `api` |
| FreeSWITCH, East | PgBouncer on `services` → the **primary** | Reads only: DID lookup, `number_routing`, `carrier_trunks`, `ivr_fs_number`, `vm_fs_mailbox` | `freeswitch` |
| FreeSWITCH, West / Central | The zone db VM's PgBouncer → the zone **replica** | Same reads | `freeswitch` |
| Kamailio SBCs | Same target as their zone's FreeSWITCH (`DB_HOST`) | Reads only: `trunk_auth_ips` (trunk auth), `carrier_trunks` (carrier trust, `X-Carrier-IP` validation) | `freeswitch` |
| Grafana | The primary, direct `:5432` | Dashboards | `grafana_ro` |

- Replica reads can lag the primary: about 130 ms cross-region (recorded in `PRODUCTION_ARCHITECTURE.md` §8). A number provisioned through the API reaches West and Central a moment later.
- FreeSWITCH never writes CDRs to the database itself. `mod_json_cdr` posts them to the East API (`/v1/cdrs/ingest`).
- Because East FreeSWITCH reads the primary, a migration that waits on a lock on `customers` can queue East call setup. That is why migrations set a short `lock_timeout`.
- The node list, slots and re-clone procedure are in `docker/postgres/CLAUDE.md` → Multi-Zone Replication.
- Local dev has one PostgreSQL container and no running PgBouncer: `docs/agents/LOCAL_DEV.md`.

## PgBouncer rules

PgBouncer runs in `pool_mode = transaction`: a server connection belongs to a client only for one transaction.

| Rule | Why | Where it is done |
|---|---|---|
| `statement_cache_size=0` in asyncpg | A prepared statement lives on one server connection; the next query may use another | `docker/api/src/db/database.py:47` |
| Explicit `::type` cast on every parameter | Unnamed statements give the server no stable type information. The CDR INSERT casts every one of its parameters | `docker/api/src/routers/cdrs.py` |
| No session state | `SET`, advisory session locks, `LISTEN` and temp tables do not survive past the transaction. Use `SET LOCAL` inside a transaction | — |
| Keep transactions short | A long transaction pins a pooled connection | — |
| Monitoring connects direct to `:5432` | Pooling hides per-session statistics | `docker-compose.services.yml` (`postgres-exporter`) |

The API pool is 3–25 connections per worker with a 30 s command timeout (`docker/api/src/db/database.py:43-46`).

## Migrations

The full process, the per-file reference and the recorded apply procedures are in `docker/postgres/CLAUDE.md`. The essentials:

1. Files live in `docker/postgres/init/`, numbered. The next number after `65` is free.
2. They run automatically **only on a first `initdb`** of an empty data directory. On any existing database, including production, each file is applied by hand.
3. The owner applies it on the East primary. It reaches every replica by replication.
4. Every file must be safe to run twice. The one exception is `43` (a one-shot data backfill): never re-run it.
5. Before a deploy the owner runs `scripts/db/check_migrations.sql`. It reports `22`, `23` and `37`..`65`; it has no check for `24`..`36`.
6. Each migration states its order relative to the API build and the media `git pull`. Most must be applied **before** the code that names the new column.
7. Each migration ships with a test that applies the real file twice on a scratch database.

**Re-apply hazards.** `CREATE OR REPLACE` replaces a whole view or function, so re-running an older file reinstalls the older body:

- `carrier_trunk_health` → after re-applying any of `40`..`53`, re-apply `53` and then `62`.
- `cdr_refresh_call_quality()` → after re-applying `50`, re-apply `55`.
- `number_routing` and `rate_cdr()` → re-apply `59` last.

The table with reasons is in `docker/postgres/CLAUDE.md` → Re-apply hazards.

## The `cdrs` hypertable

`cdrs` is partitioned by `start_time` into weekly chunks. Chunks older than 1 day are compressed. Retention is 90 days (`docker/postgres/init/05_schema_cdr.sql:83-98`).

| Doing this | Rule |
|---|---|
| `UPDATE` / `DELETE` | Bound `start_time` with constants so one chunk is targeted. A JOIN qual or `= ANY(array)` makes TimescaleDB decompress every compressed chunk |
| Checking a new statement | `EXPLAIN` shows one `Update on _hyper_*` per intended chunk and no `Tuples decompressed` |
| Adding a column | `ADD COLUMN IF NOT EXISTS`, nullable, no DEFAULT, no CHECK, no index |
| Removing a column | Never. Stop writing it instead |
| Building an index | `WITH (timescaledb.transaction_per_chunk)`, outside any transaction. No `CONCURRENTLY` |
| Counting calls | `WHERE leg IS DISTINCT FROM 'B'` (one A row per call; B rows are carrier bridge attempts) |
| Identifying a call | `COALESCE(call_id, uuid)` |
| Backfilling data | A psql script in `docker/postgres/backfill/`, autocommit, one statement per chunk |

When you add a `cdrs` column:

1. Write the migration (rules above).
2. Add the file to `CDR_COLUMN_MIGRATIONS` in `tests/cdr_schema.py`, so every scratch `cdrs` has it.
3. Decide whether the CDR export sends it. **Any change to export content ships behind an opt-in flag, default off, with the off state byte-identical, and the owner tells the billing consumer first.** See `docker/api/src/services/cdr_export/README.md`.
4. Decide whether tenants may see it. Add it to the redaction layer if not.

The incident that produced the DML rule, and the fix, are under migration `55` in `docker/postgres/CLAUDE.md`.

## `number_routing` contract

`number_routing` is a view: one `UNION ALL` arm per product's number table, joined to `customers`. It answers "is this number ours, and whose?".

Defined by `docker/postgres/init/22_number_routing.sql`, extended by `54_voicemail.sql` (voicemail arm) and `59_ivr.sql` (IVR arm). Current arms: `rcf`, `api`, `trunk`, `voicemail`, `ivr`.

**Columns** (every arm returns all of them, same types, same order):

`did`, `product_type`, `customer_id`, `product_ref_id`, `product_enabled`, `customer_status`, `forward_to`, `pass_caller_id`, `ring_timeout`, `max_channels`, `product_name`, `voice_url`, `fallback_url`, `trunk_id`

**Readers**

| Reader | Query | Uses |
|---|---|---|
| FreeSWITCH `resolve_destination()` in `docker/freeswitch/scripts/lib/db_client.lua` | `WHERE did = $1`, 0 or 1 row | On-net routing on every RCF forward |
| API `docker/api/src/services/customer_numbers.py` | `WHERE customer_id = $1` | Every "a customer's numbers" surface: Reporting, dashboard, `/numbers/owned`, `/numbers/my`, `/search/did` |

**Rules**

- **The view is not filtered on enabled or active.** 0 rows means "not ours, use the carrier". A row with `product_enabled = false` or `customer_status <> 'active'` means "ours but off": hard reject. Filtering would send a disabled number out to the carrier.
- **`product_name` is shown to tenants.** It must be a customer-safe label.
- **`product_enabled` is the customer-visible on/off.** `forward_to` is NULL unless the product forwards.
- **`product_ref_id` is `INT`.** An arm with a wider key casts it (`ivr_numbers.id::int`).
- **Route from the product tables, never `did_inventory`**, which is reconciled and can lag.
- **Both access paths must be indexed in every arm:** by `did` (call path) and by customer (API). Migration `57` added the missing trunk-arm customer index.

**Adding a product arm**

1. New migration: `CREATE OR REPLACE VIEW number_routing` with every existing arm copied verbatim plus the new arm. The column list cannot change.
2. Index the new table by `did` and by `customer_id`.
3. Re-assert the grants (`freeswitch`, `api`).
4. Add a terminator in `docker/freeswitch/scripts/inbound_router.lua` (`TERMINATORS` map). An old Lua hard-rejects an unknown `product_type`; it never hairpins.
5. Test that existing rows are byte-identical before and after (`tests/test_ivr_migration.py` is the pattern).
6. Follow the enrollment checklist in `docker/api/src/CLAUDE.md` → Customer numbers.

## `carrier_trunks` contract

One row per carrier trunk. It is both the inbound trust list and the outbound termination order. Managed by staff through `/v1/carrier-trunks`; a change takes effect in about 60 s with no redeploy.

**Load-bearing columns** (named in SQL strings outside the API):

| Column | Added by | Read by | Meaning |
|---|---|---|---|
| `carrier`, `pop` | `40` | Kamailio, FreeSWITCH | Identity. `UNIQUE (carrier, pop)`. Stamped on CDRs as the inbound carrier / PoP |
| `source_ip` | `40` | Kamailio, FreeSWITCH | The carrier signaling IP. Inbound: the trust match key. Outbound: the termination target |
| `direction` | `40` | Kamailio, FreeSWITCH | `inbound`, `outbound` or `both` |
| `enabled` | `40` | Kamailio, FreeSWITCH | Off = not trusted and not used |
| `cps_limit` | `40` | Kamailio | Per-trunk inbound CPS limit |
| `trunk_group`, `test_tn` | `40` | Staff tooling | The carrier's trunk-group id and test number |
| `priority`, `priority_east`, `priority_west`, `priority_central` | `42` | FreeSWITCH | Lower is tried first. A zone column overrides `priority` when not NULL |
| `traffic_class` | `44` | FreeSWITCH; Kamailio carrier trust | `any`, `ld` or `tollfree`. 8YY destinations use only `tollfree` rows |
| `tier1` | `64` | FreeSWITCH | `premium` customers try `tier1` rows first |

**The queries that depend on it**

- FreeSWITCH termination list (`docker/freeswitch/scripts/lib/term_trunks.lua:30-34`):
  `SELECT carrier, pop, host(source_ip) AS term_ip, traffic_class, tier1, COALESCE(priority_<zone>, priority) AS eff_priority FROM carrier_trunks WHERE direction IN ('outbound','both') AND enabled = true ORDER BY eff_priority, id`
- Kamailio carrier trust: `WHERE source_ip = '$si'::inet AND direction IN ('inbound','both') AND enabled = true`.
- Kamailio `X-Carrier-IP` validation: `WHERE host(source_ip) = <header> AND direction IN ('outbound','both') AND enabled = true`.

**Rules**

- **Every lookup by IP filters `direction`.** Since migration `53` one IP may hold one inbound row and one outbound row (two partial unique indexes). A lookup without the filter can match the wrong trunk.
- **Never rename these columns.** A rename breaks call routing in every zone at once.
- **A new column the Lua selects needs a compatibility window.** Either apply the migration before the media `git pull`, or make the Lua retry the older SELECT (as it does for `tier1`).
- **Seeds never overwrite operator edits:** `ON CONFLICT DO NOTHING` and default-guarded `UPDATE`s.
- **New trunks are seeded `enabled = false`** until the carrier confirms.
- **Toll-free fails closed.** With no enabled `tollfree` row, an 8YY call gets `NO_ROUTE_DESTINATION`. It is never sent to a long-distance trunk.
- The view `carrier_trunk_health` reads this table and is replaced by several migrations; see the re-apply hazards above.

Carrier behaviour, PoP addresses and the live priority order are in `docs/agents/ARCHITECTURE.md` and `docker/kamailio/CLAUDE.md`. The enabled state of each trunk lives in the table, not in the migration files.
