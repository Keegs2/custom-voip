# PostgreSQL + PgBouncer — Database Layer

The schema, migrations and local database image for the platform's PostgreSQL 16 + TimescaleDB database (`voip`).

This guide owns: what each migration file does, how to apply one, the roles, and the replication layout.
The short cross-component rules (who reads and writes where, PgBouncer rules for callers) are in `docs/agents/DATABASE.md`.

## Start here

**What it does**

- Holds every table the call path reads (DID lookups, `number_routing`, `carrier_trunks`) and every table the API writes (customers, CDRs, voicemail, IVR).
- `cdrs` is a TimescaleDB hypertable: weekly chunks, compressed after 1 day, 90-day retention (`init/05_schema_cdr.sql:83-98`).
- Production runs PostgreSQL bare on VMs (systemd), not in Docker: one primary in East, three streaming replicas. State: LIVE since 2026-07-22.
- The Docker image in this directory is for local development only.
- Schema changes are numbered SQL files in `init/`. They run automatically only on a first `initdb`; after that every file is applied by hand.

**Key files**

| Path | What it is |
|---|---|
| `docker/postgres/init/NN_*.sql` | Schema and migrations, `01`..`66`, run in filename order on a fresh data directory |
| `docker/postgres/backfill/*.psql` | Data backfills for migrations 50, 51 and 55. Outside `init/` on purpose: initdb never runs them |
| `docker/postgres/migrations/2026-06-10_rates_prefix_index.sql` | One older hand-applied index migration from before the `init/` numbering was used for migrations |
| `scripts/db/check_migrations.sql` | Read-only report: which hand-applied migrations are present on a database |
| `scripts/db/repro_cq_refresh_compressed.sh` | Local Docker reproduction of the 2026-10-23 compressed-chunk incident (manual) |
| `docker/postgres/Dockerfile`, `entrypoint.sh` | Local image: `timescale/timescaledb:latest-pg16` + PgBouncer package |
| `docker/postgres/pgbouncer.ini`, `userlist.txt` | Local PgBouncer config (dev credentials only; production config lives on the VMs, not in git) |
| `tests/cdr_schema.py` | Builds the scratch `cdrs` table the tests use and replays the `cdrs` column migrations on it |

**Commands**

```bash
# Local: fresh database (init scripts run only when the volume is empty)
docker compose up -d postgres

# Tests that exercise the migrations (see docs/agents/TESTING.md for tools and skips)
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rs

# Production, run by the owner on the East primary (VM `services`) only:
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/NN_name.sql
```

**Rules**

- **Agents never touch production.** The owner applies every migration by hand. An agent delivers the SQL file, its test, and a paste-ready single-line command list.
- **Apply on the East primary only.** Replicas are read-only; schema arrives by replication.
- **Every migration is idempotent**, with the one exception of `43` (one-shot data backfill, never re-run).
- **Never DML `cdrs` without a constant `start_time` bound.** Otherwise TimescaleDB decompresses every compressed chunk; this filled the primary's disk on 2026-10-23. See [cdrs: DML and DDL rules](#cdrs-dml-and-ddl-rules).
- **Never `DROP COLUMN` on `cdrs`.** It rewrites a compressed hypertable. Rollback means "stop writing the column".
- **New `cdrs` columns are nullable with no DEFAULT, CHECK or index.** That keeps the `ALTER` metadata-only.
- **Never rename a column of `number_routing` or `carrier_trunks`.** FreeSWITCH Lua and Kamailio SQL name them. See `docs/agents/DATABASE.md`.
- **Re-applying an old file can revert a newer one.** Views and functions are replaced whole. See [Re-apply hazards](#re-apply-hazards).
- **Tenant-facing columns stay customer-safe.** `number_routing.product_name` is shown to tenants. Tenants never see rates, costs, routing internals or exact durations.
- **A migration needs a test that runs.** A skipped test did not run; CI fails on skips (`docs/agents/TESTING.md`).

**Read next**

| Task | Go to |
|---|---|
| Add a table or column | [Adding a New Table](#adding-a-new-table), then [Migration process](#migration-process) |
| Add a `cdrs` column | [cdrs: DML and DDL rules](#cdrs-dml-and-ddl-rules), `tests/cdr_schema.py`, and `docker/api/src/CLAUDE.md` → "Adding a cdrs column" |
| Write an `UPDATE`/`DELETE` on `cdrs` | [cdrs: DML and DDL rules](#cdrs-dml-and-ddl-rules) |
| Add a product (a new kind of number) | `number_routing` contract in `docs/agents/DATABASE.md`, then migrations `54` and `59` below as the pattern |
| Add or change a carrier trunk column | `carrier_trunks` contract in `docs/agents/DATABASE.md`, then `40`/`42`/`44`/`53`/`64` below |
| Change `carrier_trunk_health`, `rate_cdr()` or `number_routing` | [Re-apply hazards](#re-apply-hazards) first |
| Find what a migration did | [Schema Files (Init Order)](#schema-files-init-order) |
| Apply a migration in production (owner) | [Applying migrations — recorded procedures](#applying-migrations--recorded-procedures) |
| Replica, slot or failover question | [Multi-Zone Replication](#multi-zone-replication--live-since-2026-07-22), `docs/runbooks/DB_FAILOVER_RUNBOOK.md`, `docs/runbooks/DB_RESTORE_RUNBOOK.md` |
| Connect from code through PgBouncer | `docs/agents/DATABASE.md` → PgBouncer rules |
| Run the stack locally | `docs/agents/LOCAL_DEV.md` |

---

## Where PostgreSQL runs

| Environment | How | Ports |
|---|---|---|
| Production primary | Bare PostgreSQL on VM `services` (10.142.0.103), systemd. PgBouncer also on the host | PG `:5432`, PgBouncer `:6432` |
| Production replicas | Bare PostgreSQL on `east-db-standby`, `west-db`, `central-db`, each zone replica with its own PgBouncer | same |
| Local dev | Container `voip-postgres` built from this directory (`docker-compose.yml:17`) | `5432` and `6432` published |

Local dev differences, from the files:

- **PgBouncer is installed in the local image but not started.**
  - `Dockerfile` copies `entrypoint.sh` to `/usr/local/bin/custom-entrypoint.sh` but sets no `ENTRYPOINT` or `CMD`, and `docker-compose.yml` sets none either. The base image's own entrypoint runs PostgreSQL only.
  - Local services connect straight to `:5432`: the API uses `postgres:5432` (`docker-compose.yml:175`), FreeSWITCH and Kamailio default `DB_PORT` to `5432` (`docker-compose.yml:89,140`).
  - Port `6432` is published but nothing listens on it unless you start PgBouncer yourself.
- **The image tag is not pinned** (`timescale/timescaledb:latest-pg16`). Production's TimescaleDB version is recorded as 2.26.3 (source: `PRODUCTION_ARCHITECTURE.md` §8; not checkable from this repo).
- `init/01_extensions.sql` sets small memory limits with `ALTER SYSTEM` (for Docker Desktop). They are not production settings.
- `init/` is both copied into the image and bind-mounted read-only by `docker-compose.yml:27`. The bind mount wins, so editing a file needs no image rebuild, only an empty volume.
- A fresh local volume applies every file in `init/` through 65 (run 2026-12-22). `init/11a_schema_did_assignment.sql` targets the UCaaS `extensions` table, which exists only on the `unified` branch; it is guarded and does nothing here.

## Migration process

1. **Number the file.** Next free number in `docker/postgres/init/`, name `NN_what_it_does.sql`. The last one is `66`.
2. **Write it idempotent.** `IF NOT EXISTS`, `CREATE OR REPLACE`, `ON CONFLICT DO NOTHING`, guarded `DO` blocks. A second run must be a no-op.
3. **Guard role grants.** Wrap `GRANT ... TO api` / `grafana_ro` in a `pg_roles` check. An unguarded grant aborts the file on a cluster without that role (the test databases).
4. **Bound the lock wait** when the file locks a call-path object (`customers`, `number_routing`, `cdrs`): `SET LOCAL lock_timeout`. Files 54–61 use `5s`, 63/64/66 use `1s`, 65 uses `3s`. On timeout the owner re-runs it.
5. **Put the production command in the header**, as one line, with the `hostname` guard.
6. **Add it to `scripts/db/check_migrations.sql`** with a check that is true only when the file's last object exists.
7. **Add a test** that applies the real file twice on a scratch database. If it changes `cdrs`, add it to `CDR_COLUMN_MIGRATIONS` in `tests/cdr_schema.py`.
8. **State the deploy order** in the header and here: before or after the API build, before or after the media `git pull`.

What `scripts/db/check_migrations.sql` covers:

- It reports `22`, `23` and `37`..`66`. It has **no check for `24`..`36`** (`scripts/db/check_migrations.sql`).
- It is read-only and safe to run at any time.
- `43` shows `applied` only when its marker row exists in `data_migrations`.
- `55` shows `applied` only when the function body carries the sentinel `cq-refresh-v55`, so a replay of `50` shows as MISSING.
- `62` shows `applied` only when the `carrier_trunk_health` view contains the Verizon arm, so a replay of `53` shows as MISSING.

### Re-apply hazards

Views and functions are replaced whole. Re-running an older file reinstalls the older body.

| Object | Defined or replaced by | What goes wrong | Rule |
|---|---|---|---|
| `carrier_trunk_health` (view) | `25`, `40`, `44`, `45`, `52`, `53`, `62` | Since `45` the older files' view statement fails with "cannot drop columns from view" and the newer view stays. `53` has exactly `62`'s column list, so re-applying `53` succeeds and silently removes the Verizon arms | After re-applying any of `40`..`53`: re-apply `53`, then `62` last |
| `cdr_refresh_call_quality()` | `50`, then `55` | Re-applying `50` restores the pre-incident body that decompresses every compressed chunk | Re-apply `55` after any replay of `50` |
| `rate_cdr()` | `05`, `54`, `59` | Each later file re-creates the previous body byte-for-byte plus one clause. Re-applying `54` drops the IVR clause; `05` also drops the voicemail clause | Re-apply `59` last |
| `number_routing` (view) | `22`, `54`, `59` | Each later file repeats the earlier arms verbatim plus one arm, with the same column list. So re-applying `22` or `54` succeeds and drops the newer arms: voicemail or IVR numbers stop resolving as on-net | Re-apply `59` last |
| `cq_leg_status()` | `50` (4-arg), `51` (5-arg overload) | Different signatures, so they coexist. No hazard | — |
| `43_jitter_units_backfill.sql` | — | Converts jitter by `sqrt`; a second conversion would corrupt data. A marker row in `data_migrations` aborts a second run | Never re-run it |

Where each row comes from: `carrier_trunk_health` and `cdr_refresh_call_quality()` are recorded in the root `CLAUDE.md` Gotcha 16. The `rate_cdr()` and `number_routing` rows are inferred from the SQL (`CREATE OR REPLACE` with an unchanged signature / column list); they were not replayed during this docs pass.

### cdrs: DML and DDL rules

`cdrs` is the hypertable. Chunks older than 1 day are compressed, segmented by `customer_id` (`init/05_schema_cdr.sql:88-95`).

**DML (UPDATE / DELETE)**

- Bound `start_time` with **constants**. A scalar `col = const` qual is filtered on compressed batches (the STIR `WHERE uuid = $1` update is safe).
- `= ANY(array)` quals and JOIN quals are **not** filtered: every compressed chunk becomes an UPDATE target and is decompressed whole, WAL-logged.
- Check a new statement with `EXPLAIN`: one `Update on _hyper_*` per intended chunk, no `Tuples decompressed`.
- This behaviour was observed on TimescaleDB 2.26.3 (migration `55` header).

**DDL**

- `ADD COLUMN IF NOT EXISTS`, nullable, no DEFAULT / CHECK / index. That is metadata-only. A non-NULL default is the form that trips TimescaleDB.
- Never `DROP COLUMN`. Rollback is to stop writing the column; nullable columns are inert.
- No `CREATE INDEX CONCURRENTLY` on a hypertable. Use `WITH (timescaledb.transaction_per_chunk)` and never wrap it in a transaction (`49`).
- An `ADD COLUMN` takes a brief ACCESS EXCLUSIVE lock on `cdrs`; CDR inserts queue behind a waiting lock. Use a short `lock_timeout` and low traffic (`65`).

**Reading**

- One row per call: `leg IS DISTINCT FROM 'B'`.
- Call identity: `COALESCE(call_id, uuid)`.

**Backfills**

- Live in `docker/postgres/backfill/`, never in `init/`.
- They are psql scripts: autocommit, one UPDATE per chunk, never `-1` / `--single-transaction` / `BEGIN`.
- Details under [Applying migration 50 + its backfill](#applying-migration-50--its-backfill--east-primary-only-replicates).

---

## Schema Files (Init Order)

Files in `init/` run in filename order on first database creation. The number is the migration id used everywhere else.

### Index of migrations 22 and 40 to 66

One row per file; each has a section below. Two tests read these rows (`tests/test_cdr_refresh_call_quality_55.py`, `tests/test_customer_numbers.py`), so a new migration adds its row here.

| File | What it is |
|---|---|
| `22_number_routing.sql` | the on-net routing oracle |
| `40_carrier_trunks.sql` | multi-carrier trunk registry |
| `41_did_carrier_source.sql` | DID carrier attribution |
| `42_carrier_priorities.sql` | termination order |
| `43_jitter_units_backfill.sql` | one-shot data backfill. Never re-run |
| `44_sinch_termination.sql` | traffic class |
| `47_cdr_stir_outcome.sql` | STIR egress outcome on the CDR |
| `48_cdr_call_legs.sql` | A/B leg split, columns only |
| `49_cdr_call_legs_index_cagg.sql` | leg split part 2, a psql script |
| `50_cdr_quality_accuracy.sql` | call-quality accuracy |
| `51_cdr_quality_no_media.sql` | `no_rtp` vs `no_media` |
| `52_sinch_tf_origination.sql` | See its section below. |
| `53_sinch_redundant_termination.sql` | See its section below. |
| `54_voicemail.sql` | encrypted voicemail v1 |
| `55_cdr_refresh_call_quality_fix.sql` | incident fix 2026-10-23 |
| `56_voicemail_transcription.sql` | transcription v1.1 |
| `57_trunk_dids_trunk_index.sql` | See its section below. |
| `58_vm_outage_resilience.sql` | voicemail survives an East outage |
| `59_ivr.sql` | Visual IVR v1 |
| `60_cdr_ivr.sql` | IVR CDR columns |
| `61_ivr_assist.sql` | Flow assistant |
| `62_verizon_trunks.sql` | Verizon IPsec trunks (dark) |
| `63_admin_redesign.sql` | See its section below. |
| `64_carrier_tier1.sql` | See its section below. |
| `65_cdr_premium_fallback.sql` | See its section below. |
| `66_customer_account_numbers.sql` | account numbers on the customer record |

### 01–23: base schema

| File | Purpose |
|---|---|
| `01_extensions.sql` | Extensions `timescaledb`, `pg_stat_statements`, `btree_gin`. Creates the `freeswitch` and `api` users (dev passwords). Local-only `ALTER SYSTEM` tuning. |
| `02_schema_core.sql` | Core tables: `customers`, `rcf_numbers`, `sip_trunks`, `trunk_auth_ips`, `trunk_dids`. Hash indexes for point lookups by DID and IP. |
| `03_schema_api.sql` | API Calling: `api_credentials`, `api_dids`, `active_calls`. Product **retired 2026-09-23** (`API_CALLING_ENABLED` off, code kept). The tables are kept, not dropped. |
| `04_schema_fraud.sql` | Fraud: `fraud_rules`, `high_risk_prefixes`, `customer_destination_whitelist`. Rates: `rate_tables`, `rates`, `customer_rate_assignments`. |
| `05_schema_cdr.sql` | `cdrs` hypertable (1-week chunks, compress after 1 day, retain 90 days), `cdr_daily_stats`, continuous aggregate `cdr_hourly_stats`, functions `get_rate()` (longest-prefix match) and `rate_cdr()`. `EXECUTE` on `get_rate` goes to `freeswitch` and `api`; on `rate_cdr` to `api` only (`:249-250`). |
| `06_seed_data.sql` | Rates only: the default rate table and sample rates. No customers, DIDs or trunks (that seed is `14`). |
| `07_cps_tiers.sql` | `cps_tiers`, `cps_usage_log`, `cps_tier_changes` (audit), `call_path_packages`, view `customer_tiers`. Triggers assign a default tier and log tier changes. Carries the final prices of `28`/`29` for fresh installs. |
| `08_carrier_gateways.sql` | `carrier_gateways` (display metadata for the carrier cards). Seeds Bandwidth Dallas and LA. Nothing on the call path reads it (`46` header). |
| `09_schema_users.sql` | `users` for JWT login. Seeds a platform admin with a well-known dev password: local use only. |
| `11a_schema_did_assignment.sql` | UCaaS DID-to-extension mapping. Guarded: a no-op on this branch, where no `extensions` table exists (it belongs to `unified`). Before 2026-12-22 the bare `ALTER TABLE` stopped a fresh initdb at this file. |
| `14_granite_accounts.sql` | Seed: the Granite Telephony customer, its users, and RCF DID +16174544217 → +17744045256. |
| `16_cdr_detail_columns.sql` | Idempotent `ALTER` adding SIP detail columns to `cdrs`. |
| `17_did_inventory.sql` | `did_inventory`: every DID and its assignment. Inventory only; routing never reads it (`22` header). |
| `18_sbc_id_column.sql` | `cdrs.sbc_id VARCHAR(30)` + partial index (SBC failover tracking, `/v1/sbc/stats`). |
| `19_onboarding_requests.sql` | `onboarding_requests` (public signup intake). |
| `20_rcf_max_channels.sql` | `rcf_numbers.max_channels INT DEFAULT 0` (0 = unlimited). FreeSWITCH enforces it with `limit_hash`. |
| `21_cdr_export.sql` | `cdrs.exported_at` watermark + partial index; `cdr_export_log`, `cdr_export_lock`. Backs the CDR export (`docker/api/src/services/cdr_export/README.md`). |
| `22_number_routing.sql` | The `number_routing` view. See below. |
| `23_onnet_cdr_columns.sql` | `cdrs.origin_customer_id`, `terminating_customer_id`, `on_net BOOLEAN DEFAULT false`, `on_net_hops SMALLINT` + partial index on `origin_customer_id`. `customer_id` stays the terminal customer, so `rate_cdr()` is unchanged. |

#### `22_number_routing.sql` — the on-net routing oracle

- `CREATE OR REPLACE VIEW number_routing`: one `UNION ALL` over the product DID tables joined to `customers`.
- File `22` defines three arms (`rcf_numbers`, `api_dids`, `trunk_dids`). `54` adds `voicemail_boxes`; `59` adds `ivr_numbers`. The live view has five arms.
- **Unfiltered on enabled/active, on purpose.** The resolver must tell "not ours" (0 rows → carrier path) from "ours but disabled" (row present → hard reject).
- A point lookup by `did` uses each arm's index on `did` and returns 0 or 1 row.
- It routes off the product tables, not `did_inventory`, which can lag.
- `GRANT SELECT` to `freeswitch` and `api`.
- It is also the API's customer-numbers oracle (`docker/api/src/services/customer_numbers.py`).
- The column contract and the rules for adding an arm are in `docs/agents/DATABASE.md`.

### 24–39: monitoring, onboarding, STIR, payments, roles

| File | Purpose |
|---|---|
| `24_grafana_ro.sql` | Role `grafana_ro`: login, no write privilege anywhere, `pg_monitor` member, `SELECT` on the analytics tables that exist. The password is set by hand, never committed. Later files REVOKE its default privileges from sensitive tables (voicemail, IVR). |
| `25_carrier_trunk_status.sql` | `carrier_trunk_status`: one row per (carrier duid, reporting SBC), upserted by `POST /v1/carrier-status/report`. First version of the `carrier_trunk_health` view. |
| `26_live_trunk_stats.sql` | `live_trunk_stats`: per (customer, trunk, SBC) live channels / CPS, upserted by `POST /v1/live-trunk-stats/report`. View `live_trunk_health`. Exists because customer identifiers must never become Prometheus labels. |
| `27_onboarding_simplify.sql` | `onboarding_requests.status` reduced to `pending` / `completed` / `rejected`. Finds the old unnamed CHECK from the catalog. |
| `28_tiers_reprice.sql` | Adds `cps_tiers.call_paths`; reprices tiers in place. **Its numbers are superseded by `29`.** |
| `29_tiers_cps_reprice.sql` | Current tier prices. Values only, no schema change. Tier `name`s are stable (a trigger and FKs reference them). |
| `30_schema_ivr.sql` | `ivr_flows` (JSON node graph) and API-credential management columns. This is the **older** IVR persistence; Visual IVR (2026-10-25) uses the `59` tables instead. |
| `31_did_canonicalize.sql` | Rewrites every stored number to +E.164 and adds named CHECK constraints on `rcf_numbers`, `api_dids`, `trunk_dids`, `did_inventory`. `forward_to`/`failover_to` may also be a 3–6 digit extension. Run its detection query first (header). |
| `32_call_attestations.sql` | `call_attestations`: per-call STIR/SHAKEN intent (`signed_attestation`, `attest_intent`, inbound attest/verstat). Separate table so `cdrs` is untouched. |
| `33_call_attestation_sip_callid.sql` | `call_attestations.sip_call_id` + partial btree, to join attestations to Homer search results. |
| `34_release_requested_status.sql` | `did_inventory.status` CHECK += `release_requested`, re-created with the name `did_inventory_status_check`. |
| `35_onboarding_kyc.sql` | `onboarding_requests.kyc JSONB` (FCC KYC intake data). |
| `36_onboarding_products.sql` | `onboarding_requests.products JSONB` (product-aware intake). |
| `37_payments_ledger.sql` | `ledger_entries` (append-only), `payment_methods`, `payment_transactions`, `auto_recharge_settings`, `invoices`. On this branch it does **not** change `rate_cdr()`; billing stays estimates-only. |
| `38_payments_demo.sql` | `customers.is_demo`, `mpp_sessions`, `demo_scenarios`, function `reset_demo_ledger()`. The payments demo UI was removed 2026-09; the schema remains. |
| `39_users_support_role.sql` | `users.role` CHECK += `support` (read-only troubleshooting staff). |

### 40–46: carrier trunks

The column contract these files build is summarised in `docs/agents/DATABASE.md`.

#### `40_carrier_trunks.sql` — multi-carrier trunk registry

- Table `carrier_trunks`: one row per carrier trunk. `UNIQUE (carrier, pop)`.
- 40's `UNIQUE (source_ip)` was replaced by 53's two per-direction partial unique indexes.
- Seeds Bandwidth Dallas/LA and Sinch Denver/Chicago.
- Columns `carrier`, `pop`, `trunk_group`, `source_ip`, `test_tn`, `direction`, `cps_limit`, `enabled` are the Kamailio `sqlops` contract.
- Grants: `SELECT` to `freeswitch`, `ALL` to `api`.
- Also adds `cdrs.inbound_carrier VARCHAR(20)` and `inbound_carrier_pop VARCHAR(50)`.
- Replaces `carrier_trunk_health`, widening setid (2,3) → (2,3,6,7) for the Sinch dispatcher groups. `25` is amended in place for fresh installs.

#### `41_did_carrier_source.sql` — DID carrier attribution

- `did_inventory.carrier_trunk_id` (FK → `carrier_trunks`, `ON DELETE SET NULL`; NULL = implicit Bandwidth) + partial index.
- `did_inventory.source VARCHAR(20) NOT NULL DEFAULT 'bandwidth_sync'`, CHECK `('bandwidth_sync','manual')` named `did_inventory_source_check`.
- `source` is the sync ownership boundary: `POST /v1/numbers/sync` manages only `bandwidth_sync` rows, so manually added DIDs (`POST /v1/numbers/add`) are invisible to it.
- Requires `40`.

#### `42_carrier_priorities.sql` — termination order

- `carrier_trunks.priority INT NOT NULL DEFAULT 100` (lower = tried first).
- Per-zone overrides `priority_east` / `priority_west` / `priority_central` (NULL = use `priority`).
- Seeds use default-guarded UPDATEs, so they never overwrite an operator edit: bandwidth/dallas 10 (west 20), bandwidth/la 20 (west 10), sinch denver 10 / chicago 20 with `direction` left `inbound`.
- `source_ip` doubles as the termination target. A separate `term_ip` column is the documented, unbuilt escape hatch.
- Also adds `did_inventory.carrier VARCHAR(50)` with a backfill. Readers use `COALESCE(d.carrier, ct.carrier, 'bandwidth')`.
- Requires `40` + `41`.

#### `43_jitter_units_backfill.sql` — one-shot data backfill. Never re-run

- Converts historical `cdrs` jitter columns from variance (ms²) to standard deviation (ms) with `sqrt`, and recomputes `packet_loss_pct` from `flaw_total`.
- Not idempotent. Guard: one transaction whose first write inserts a marker into `data_migrations` (primary key); a second run aborts.
- Needs `-v cutoff=<UTC time the new API came up>`. On a fresh initdb the file defaults the cutoff to epoch: nothing is converted and the marker is recorded.

#### `44_sinch_termination.sql` — traffic class

- `carrier_trunks.traffic_class TEXT NOT NULL DEFAULT 'any'`, CHECK `('any','ld','tollfree')`.
- Seeds the Sinch outbound rows `sinch/atlanta-ld` (`ld`) and `sinch/denver-tf` (`tollfree`).
- FreeSWITCH filters the termination list on it per call. Kamailio's `X-Carrier-IP` validation does not read it (direction and enabled only); Kamailio's carrier-trust lookup does select it for toll-free ingress enforcement (`docker/kamailio/kamailio.cfg`, `SELECT carrier, pop, cps_limit, COALESCE(traffic_class, 'any')`).
- Replaces `carrier_trunk_health`, widening the setid filter beyond (2,3,6,7) for the Sinch termination groups.

#### `45`, `46`

| File | Purpose |
|---|---|
| `45_orig_trunk_passive_health.sql` | `carrier_trunk_health` becomes passive-OR-probe: an origination-only trunk that answers no OPTIONS shows `up` from recent inbound CDRs or `passive`, never a false `down`. Appends `health_source`. From here on, older files' view statements fail on re-apply. |
| `46_sinch_carrier_gateways.sql` | Sinch rows for `carrier_gateways` (display cards only; changes no routing). |

### 47–51: CDR outcome, leg split, call quality

#### `47_cdr_stir_outcome.sql` — STIR egress outcome on the CDR

- `cdrs.stir_outcome TEXT`, `stir_eff_actual TEXT`. No default, no index.
- `stir_outcome` = the raw `X-Stir-Outcome` Kamailio hands back (`eff=..;mode=..;identities=..;base=..;div=..;stripped=..`).
- `stir_eff_actual` = its `eff=` token (`div|A|B|C|base-only|unsigned`). No CHECK on purpose: a new Kamailio label must never fail an INSERT.
- This is the actual wire result. `call_attestations.signed_attestation` (`32`) is intent. The API badge prefers actual.
- Written by `/v1/cdrs/ingest`: on the A-leg INSERT, or by a B-leg CDR's `UPDATE … WHERE uuid = <A-leg>`. Never an INSERT from a B-leg.
- Grants are role-guarded and belt-and-braces: table-level privileges already cover later columns.
- **Order:** apply before the API build that names the columns in its INSERT.

#### `48_cdr_call_legs.sql` — A/B leg split, columns only

- Contract: `docs/CDR_LEG_SPLIT_CONTRACT.md`.
- `cdrs.leg VARCHAR(1)`, `call_id VARCHAR(64)`, `leg_attempt SMALLINT`. No DEFAULT, no index.
- `leg` = `'A'` call row, `'B'` one carrier bridge attempt, NULL legacy (= A).
- `call_id` = the A-leg uuid (equal to `uuid` on an A-leg).
- Plain SQL, re-runnable.

#### `49_cdr_call_legs_index_cagg.sql` — leg split part 2, a psql script

- Uses `\gset` / `\if`. Refuses to run without `48`.
- **Index:** `idx_cdrs_call_id`, partial btree `ON cdrs (call_id) WHERE call_id IS NOT NULL`, built `WITH (timescaledb.transaction_per_chunk)`.
  - An INVALID leftover from an interrupted build is dropped and rebuilt (otherwise `IF NOT EXISTS` would skip it forever).
  - Plain index when TimescaleDB is absent (the test harness).
- **Continuous aggregate:** `cdr_hourly_stats` is dropped and recreated with 05's columns plus `WHERE leg IS DISTINCT FROM 'B'`.
  - `timescaledb.materialized_only = false` is explicit. 05's implicit default flipped to TRUE in TimescaleDB 2.13, which is why history was never materialized.
  - Refresh policy start offset widened from 3 hours to 3 days.
  - DROP, CREATE (`WITH NO DATA`), policy and grants run in one transaction, so a failed CREATE rolls the DROP back.
  - `CALL refresh_continuous_aggregate(..., NULL, NULL)` then runs outside the transaction.
- Skips the rebuild when the definition already has the predicate; the refresh re-runs (idempotent).

#### `50_cdr_quality_accuracy.sql` — call-quality accuracy

- Contract: `docs/CALL_QUALITY_ACCURACY_PLAN.md` §B.3/§B.4/§C. Requires `48`.
- 17 nullable columns on `cdrs`:
  - per leg: `quality_status`, `quality_grade`, `quality_source`
  - traceability: `fs_mos`, `fs_quality_pct`, `fs_jitter_max_std_ms`, `rtp_audio_in_skip_packet_count`
  - patched-FreeSWITCH counters: `packets_expected`, `loss_bursts`, `packets_reordered`, `ssrc_changes`
  - `burst_ratio`, `inbound_media_ratio`
  - call level, on the A row: `call_quality_status`, `call_quality_grade`, `call_mos`, `call_quality_leg`
- COMMENTs record the changed meaning of `mos`, `r_factor`, `packet_loss_pct`, `packet_loss_count`, `jitter_*_ms`, `quality_pct`.
- Functions: IMMUTABLE `cq_r_factor`, `cq_mos`, `cq_grade`, `cq_grade_rank`, `cq_leg_status` (float8-identical mirrors of `docker/api/src/services/call_quality.py`) and VOLATILE `cdr_refresh_call_quality(call_id, anchor)`.
- **Its `cdr_refresh_call_quality()` is superseded by `55`.** Re-apply `55` after any replay of `50`.

#### `51_cdr_quality_no_media.sql` — `no_rtp` vs `no_media`

- Functions, comments and grants only. No column, no data. Requires `50`.
- New 5-arg overload `cq_leg_status(bool,int,int,int,int)`:
  - inbound < 10% of expected and outbound ≥ 50% of expected → `no_rtp` (true one-way audio, graded poor)
  - otherwise, or outbound NULL → `no_media` (no audio either way, not graded)
- The 4-arg function from `50` is unchanged and still used by the 50 backfill.
- Thresholds mirror `NO_RTP_RATIO` and `ONE_WAY_MIN_OUT_RATIO` in `docker/api/src/services/call_quality.py`.
- Data: `backfill/51_reclassify_no_media.psql`.

### 52–53: Sinch toll-free origination and redundant termination

#### `52_sinch_tf_origination.sql`

- Seeds `sinch/atlanta-tf-orig` (206.146.98.25) and `sinch/denver-tf-orig` (206.146.100.25): `inbound`, `tollfree`, cps 10. `ON CONFLICT DO NOTHING` because the owner inserted them by hand first.
- Replaces `carrier_trunk_health`: adds probe-less rows for the two toll-free origination duids (`passive` or `up` from inbound CDRs, never `down` or `stale`).
- The header documents the manual production relabel `traffic_class 'any' → 'ld'` (strict 8YY).

#### `53_sinch_redundant_termination.sql`

- Replaces `UNIQUE (source_ip)` with two partial unique indexes:
  - `carrier_trunks_ingress_ip_key` `WHERE direction IN ('inbound','both')`
  - `carrier_trunks_egress_ip_key` `WHERE direction IN ('outbound','both')`
- One IP may now hold one inbound row and one outbound row. A `both` row takes both slots. **Every lookup by IP must filter direction.**
- The indexes are built before the old constraint is dropped.
- Seeds `sinch/denver-ld` (206.146.100.25, `outbound`, `ld`, priority 35) and `sinch/atlanta-tf` (206.146.98.25, `outbound`, `tollfree`, 45), both `enabled=false`, `trunk_group` NULL until Sinch confirms. The enable statements are in the header.
- Two disabled `carrier_gateways` cards.
- Replaces `carrier_trunk_health`: setids += 11, 12 and an appended `trunk_enabled` column. Status strings are unchanged (consumers map unknown statuses to red).
- Apply after `52`.

### 54–58: voicemail and the incident fix

#### `54_voicemail.sql` — encrypted voicemail v1

- Contract: `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §1. One transaction, `lock_timeout 5s`.
- `customers.voicemail_enabled BOOLEAN NOT NULL DEFAULT false`.
- `did_inventory.product_type` CHECK += `voicemail`, re-created as `did_inventory_product_type_check`.
- Tables:
  - `voicemail_customer_keys`: one KMS key per customer. Never deleted; erase marks it `destroyed`.
  - `voicemail_boxes`: E.164 CHECK, unique live DID (`uq_voicemail_boxes_did_live`).
  - `voicemail_messages`, `voicemail_greetings`: composite `(mailbox_id, customer_id)` FKs; `status='stored'` requires every crypto field.
  - `voicemail_access_log`: no FKs. **`api` has SELECT + INSERT only** (append-only).
- Deposit lease columns `voicemail_messages.deposit_attempt_id` / `deposit_lease_until`, index `idx_vm_messages_live_mailbox`, and `uq_vm_access_log_playback_jti` (one audit row per playback token across API workers).
- `number_routing`: 22's three arms verbatim + the `voicemail` arm (`product_ref_id` = mailbox id; `product_enabled` = box active AND `voicemail_enabled`; a deleted box = 0 rows).
- `freeswitch`, `grafana_ro` and PUBLIC are REVOKEd from every voicemail table. FreeSWITCH reads only the view.
- `rate_cdr()`: 05's text byte-for-byte + a clause that rates `product_type='voicemail'` to 0 with no balance debit.
- **Order:** on the East primary before the voicemail API and Lua.
- Tests: `tests/test_voicemail_migration54.py`, `tests/test_voicemail_billing.py`.

#### `55_cdr_refresh_call_quality_fix.sql` — incident fix 2026-10-23

- **Rule it enforces:** `cdr_refresh_call_quality()` never DMLs a compressed chunk.
- **Root cause:** 50's `UPDATE cdrs t ... FROM a, agg WHERE t.id = a.id AND t.start_time = a.start_time` is a JOIN qual. Every chunk became an UPDATE target, and TimescaleDB decompressed every compressed chunk whole before updating one current-week row. Over 100k tuples → `tuple decompression limit exceeded` → rollback → repeated on every CDR ingest → about 0.3 GB of WAL per refresh → disk full.
- **Fix:** same signature (`RETURNS int`, API unchanged), now plpgsql.
  - The A-row lookup binds its bounds as constants (`EXECUTE ... USING`), so chunks are excluded at plan time.
  - If TimescaleDB is present and the A row or its B window `[A.start, A.end + 1 min]` is in a compressed chunk: `RETURN 0`, no DML.
  - The UPDATE targets `id = $1 AND start_time = $2`: exactly one chunk.
  - The aggregation logic is verbatim from `50` (differential-tested).
- **Fail-fast guard:** function-level `SET timescaledb.enable_dml_decompression = off`. Not `max_tuples_decompressed_per_dml_transaction`, which 2.26.3 checks only after decompressing.
- Body sentinel `cq-refresh-v55`. Refuses to run without `50`. Drops the incident-time stub first.
- Then refill: `backfill/55_cdr_call_quality_refill.psql`.
- Repro: `scripts/db/repro_cq_refresh_compressed.sh` (local Docker, manual). Tests: `tests/test_cdr_refresh_call_quality_55.py`.

#### `56_voicemail_transcription.sql` — transcription v1.1

- Contract: `docs/VOICEMAIL_TRANSCRIPTION_PLAN.md` §4. Two transactions, each `lock_timeout 5s`.
- **Part 1 (call path):** `voicemail_boxes.transcription_enabled BOOLEAN NOT NULL DEFAULT false` (every mailbox starts off; admin-only switch) and `transcription_language VARCHAR(16) NOT NULL DEFAULT 'en-US'` with a shape-only CHECK. The allowed list lives in `docker/api/src/services/voicemail/transcription/config.py`.
- **Part 2:** table `voicemail_transcripts`, one row per message, PK `message_id`.
  - Job state: `status` (pending / processing / done / empty / failed / disabled), `attempts`, `next_attempt_at`, `lease_until`, fencing `attempt_id`, machine-only `error_code`.
  - The sealed transcript: `ciphertext`, `wrapped_dek`, `kek_version`, `iv`. Ciphertext only, never plaintext.
  - Usage: `billed_ms`.
  - CHECKs: crypto fields present exactly when `done`; `processing` requires lease + token; iv 12 bytes; ciphertext 17..65552 bytes; confidence 0..1.
  - Composite FK to the message, `ON DELETE CASCADE`.
- Trigger `trg_vm_messages_purge_transcript`: when a message becomes `purged`, its transcript is deleted in the same transaction.
- View `voicemail_transcription_stats` (counts only).
- Grants: `api` SELECT/INSERT/UPDATE/DELETE; `freeswitch`, `grafana_ro`, PUBLIC nothing on the table; `grafana_ro` SELECT on the view.
- **Order:** before the transcription API build. The v1 API tolerates it.
- Tests: `tests/test_voicemail_migration56.py`; every voicemail test database applies it (`tests/voicemail_db.py`).

#### `57_trunk_dids_trunk_index.sql`

- `idx_trunk_dids_trunk ON trunk_dids (trunk_id)`: the customer path of the `number_routing` trunk arm (`docs/CUSTOMER_NUMBERS_HOLISTIC_PLAN.md` §3.3/§3.4).
- Without it the API's `WHERE customer_id = $1` read joined `trunk_dids` by sequential scan.
- Not the FreeSWITCH point lookup (`idx_trunk_did_lookup` on `did` is unchanged).
- Independent of the API build: apply any time.
- Tests: `tests/test_customer_numbers.py` (EXPLAIN names every arm's customer index).

#### `58_vm_outage_resilience.sql` — voicemail survives an East outage

- View `vm_fs_mailbox(mailbox_id, did, customer_id, status, accepting, max_message_seconds, reason)`: one row per non-deleted mailbox.
- `accepting` / `reason` follow the same rules as the API's `GET /fs/mailbox/{id}`; `tests/test_voicemail_outage_migration58.py` compares them.
- FreeSWITCH reads it from the zone replica only when the East API lookup fails.
- Grants: `freeswitch` SELECT on the view only; `api`, `grafana_ro`, PUBLIC revoked.
- **Order:** before the media-VM pull. The Lua treats a missing view as "replica unavailable".

### 59–61: Visual IVR

#### `59_ivr.sql` — Visual IVR v1

- Contract: `docs/IVR_INTERFACES.md` §1. One transaction, `lock_timeout 5s`. **Refuses to run without `54`.**
- `customers.ivr_enabled BOOLEAN NOT NULL DEFAULT false`.
- `did_inventory.product_type` CHECK += `ivr`.
- Tables:
  - `call_flows`: draft graph JSONB, `revision` optimistic lock, `published_version_id`.
  - `call_flow_versions`: immutable. A BEFORE UPDATE trigger refuses every UPDATE. `UNIQUE (flow_id, version)`.
  - `ivr_numbers`: E.164 CHECK, `enabled` (the staff kill switch), `max_channels` 1–500.
  - `ivr_prompts`: tts / upload / recording, soft delete, sha256 FK to the audio.
  - `ivr_prompt_audio`: content-addressed canonical 8 kHz WAV, at most 1,920,044 bytes.
- Composite FKs: a number binds only a flow of its own customer; a flow publishes only its own version.
- `number_routing`: 54's four arms verbatim + the `ivr` arm. `product_ref_id` = `ivr_numbers.id::int`; `product_enabled` = number enabled AND `ivr_enabled` AND a published flow.
- View `ivr_fs_number`: FreeSWITCH's only IVR read path. One row per IVR DID with `enabled`, flow id/version and `plan_json`. A NULL plan makes FreeSWITCH answer 603.
- Grants: `api` ALL on the 5 tables + SELECT on both views. **`freeswitch` SELECT on `ivr_fs_number` and `ivr_prompt_audio` only.** `grafana_ro` and PUBLIC nothing.
- `rate_cdr()`: 54's text byte-for-byte + a clause marked `>>> 59_ivr.sql`: `product_type='ivr'` rates to 0, no balance debit.
- **Order:** before the IVR API build.
- Tests: `tests/test_ivr_migration.py` (`number_routing` rows byte-identical before and after).

#### `60_cdr_ivr.sql` — IVR CDR columns

- `cdrs.ivr_flow_id BIGINT`, `ivr_flow_version INT`, `ivr_exit VARCHAR(16)`, `ivr_path VARCHAR(512)`, `ivr_transfer_to VARCHAR(20)`, `ivr_seconds INT`. No DEFAULT / CHECK / index.
- Written by the ingest's one guarded UPDATE of an IVR A-leg, only when the CDR carries an `ivr_*` variable.
- Appended to the CDR export after the 50 block.
- **Order:** after `59`, before the API build.

#### `61_ivr_assist.sql` — Flow assistant

- Contract: `docs/IVR_ASSIST_INTERFACES.md` §8/§9. One transaction, `lock_timeout 5s`. **Refuses to run without `59`.**
- `customers.ivr_assist_enabled BOOLEAN NOT NULL DEFAULT false` (the per-customer opt-in).
- Table `ivr_assist_jobs`, one row per customer message:
  - `id UUID` PK, `customer_id`, `flow_id`, `user_id`, `conversation_id`, `status` (running / done / failed).
  - `message TEXT` (the customer's own words, 1..2000), `result JSONB` (`state` never reaches a client), `error_code`, `rounds` 0..3, `ted_request_ids TEXT[]`, `outcome` (accepted / discarded / NULL), timestamps.
  - Composite FK `(flow_id, customer_id) → call_flows`, `ON DELETE CASCADE`: a job always belongs to a flow of its own customer.
  - CHECKs tie the state machine together.
- Indexes: `(customer_id, created_at)` for the daily cap; UNIQUE `(flow_id) WHERE status = 'running'` (one running job per flow); `(conversation_id, created_at)`; `(created_at)` for 90-day retention.
- Grants: `api` SELECT/INSERT/UPDATE/DELETE; `freeswitch`, `grafana_ro`, PUBLIC nothing.
- Not on the call path. An older schema reads as "assistant unavailable".
- Rollback = `IVR_ASSIST_ENABLED=false`. Never drop the table or column.
- Tests: `tests/test_ivr_assist_migration.py`.

### 62–65: Verizon trunks and the admin redesign

#### `62_verizon_trunks.sql` — Verizon IPsec trunks (dark)

- Plan: `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` §7/§8.3. Plain SQL, idempotent.
- Seeds six `carrier_trunks` rows, `carrier='verizon'`, **all `enabled=false`**, with RFC 5737 placeholder IPs `192.0.2.11/.12/.13`. Replace them (on both rows of a pop pair) before enabling.
  - Three `outbound` / `ld` rows, pops `east|west|central`, base priority 50, per-zone overrides own 50 / nearer 51 / far 52, cps 25.
  - Three `inbound` / `any` rows, pops `east-orig|west-orig|central-orig`, same IPs. Not on the call path (Kamailio trusts `VERIZON_SIP_NETS` statically); they exist so inbound attribution joins a row.
- Three disabled `carrier_gateways` cards.
- Replaces `carrier_trunk_health` with 53's exact column list. Every non-Verizon row is byte-identical.
  - A second probe arm for setid 13, **keyed by the probed IP, not the dispatcher duid**.
  - A probe IP equal to the `source_ip` of a Verizon `outbound`/`both` row shows as `verizon-<pop>`.
  - Any other probed IP shows as `verizon-unmapped-<ip-with-dashes>` with `trunk_enabled` NULL.
  - Per (IP, SBC) only the newest report counts.
- The Verizon arms are data-driven from `carrier_trunks`, so an IP replacement needs no further migration. Put the real IP on the rows before or with setting `VERIZON_PROBE_IPS`, or the probe reads unmapped.
- An extra gateway IP per zone = one more `outbound` row (pop `<zone>-2`); the header has the INSERT.
- Harmless to apply early: probe rows for an unknown setid are filtered out.

#### `63_admin_redesign.sql`

- One transaction, `lock_timeout 1s`. Apply at low traffic and check `pg_stat_activity` for idle-in-transaction sessions first: `customers` is on the call path and East FreeSWITCH reads the primary.
- Role-guarded `GRANT DELETE ON live_trunk_stats TO api` (so `DELETE /v1/trunks/{id}` can remove the trunk's stats rows).
- **Traffic pattern:** `customers.traffic_grade` ∈ `enterprise` | `premium`.
  - Every existing customer becomes `enterprise`, once: only in the run that installs the new CHECK, so a re-run never resets a customer later set to `premium`.
  - DEFAULT `enterprise`. 02's inline CHECK is replaced by `customers_traffic_grade_check`.
  - Historic `cdrs.traffic_grade` is untouched.
- **Order:** apply, then rebuild the API right away (the old API creates customers with `standard`).
- Tests: `tests/test_admin_redesign_63.py`.

#### `64_carrier_tier1.sql`

- `carrier_trunks.tier1 BOOLEAN NOT NULL DEFAULT false`. Bandwidth rows are seeded `true` only in the run that adds the column.
- FreeSWITCH selects it with the termination list: a `premium` customer's attempts try `tier1` rows first, then the others.
- Load-bearing column name.
- **Order:** before the API build (every carrier-trunk route selects it) and before the media pull (the Lua retries the pre-64 SELECT if it runs first).
- One transaction, `lock_timeout 1s`.

#### `65_cdr_premium_fallback.sql`

- `cdrs.term_premium_fallback BOOLEAN`, nullable, no default.
- Set by one guarded A-row UPDATE in the ingest when FreeSWITCH sets `term_premium_fallback=1` (a premium call attempted on a non-tier-1 carrier).
- Not in the CDR export (`tests/test_cdr_export.py` `_NOT_EXPORTED`).
- One transaction, `lock_timeout 3s`.

`63`, `64` and `65` touch no view and are re-runnable in any order after `62`. The recorded order is 63 → 64 → 65.

### 66: customer account numbers

#### `66_customer_account_numbers.sql`

- Five nullable TEXT columns on `customers`. No default, no backfill, no index, not unique. TED finds, shows and edits customers by them.

| Column | CHECK (`customers_<column>_check`; NULL passes) |
|---|---|
| `macnum`, `parent_macnum` | 8 digits, zero-padded, not `00000000` |
| `salesforce_account_id` | exactly 18 ASCII letters or digits |
| `connectwise_account_number`, `connectwise_company_id` | at most 64 characters, no format rule |

- Staff only. Tenants never receive them (`docker/api/src/CLAUDE.md` → Tenant redaction).
- **Order:** apply before the new API build, which selects the columns (without them the staff list and `GET /v1/customers/{id}` answer 500). The old API keeps working after it. Nothing on the media VMs or SBCs reads them.
- One transaction, `lock_timeout 1s`. Apply at low traffic, as `63`. Touches no view; safe to re-run at any time.
- Tests: `tests/test_customer_account_numbers.py`.

---

## Applying migrations — recorded procedures

These are the procedures the owner ran. They are kept as the pattern for the next migration. Every command is a single line, guarded so it runs only on the VM named `services`.

### Applying migration 61 (Visual IVR Flow assistant) — East primary only (replicates)

After `59`. Safe with the current API and FreeSWITCH running. Brief ACCESS EXCLUSIVE lock on `customers` (`lock_timeout` 5 s; re-run on a timeout). Runbook: `docs/runbooks/IVR_ASSIST_DEPLOY_RUNBOOK.md`.

```
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/61_ivr_assist.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT has_table_privilege('api','ivr_assist_jobs','INSERT'), has_table_privilege('freeswitch','ivr_assist_jobs','SELECT'), has_table_privilege('grafana_ro','ivr_assist_jobs','SELECT')"
```
Expected: `61_ivr_assist | applied`, then `t|f|f`.

### Applying migrations 59 + 60 (Visual IVR) — East primary only (replicates)

Order: **58 → 59 → 60 → API build (+ tts) → FreeSWITCH.**

- Both are safe with the current API and FreeSWITCH running: no `ivr` row exists until the first IVR number is assigned, and an old FreeSWITCH Lua hard-rejects an unknown `product_type` (never a carrier hairpin).
- `59` takes brief ACCESS EXCLUSIVE locks on `customers`, `did_inventory` and `number_routing` (`lock_timeout` 5 s; re-run on a timeout).

```
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/59_ivr.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/60_cdr_ivr.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT has_table_privilege('freeswitch','ivr_fs_number','SELECT'), has_table_privilege('freeswitch','call_flows','SELECT'), has_table_privilege('grafana_ro','ivr_prompt_audio','SELECT')"
```
Expected: `59_ivr | applied`, `60_cdr_ivr | applied`, then `t|f|f`.

### Applying migration 55 + the call-quality refill — East primary only (replicates)

Order: **55 → refill.**

- `55` replaces the incident-time `SELECT 0` stub in place and is safe with the API running.
- The refill refuses to run until 55's function is installed.

The refill, `docker/postgres/backfill/55_cdr_call_quality_refill.psql`:

- psql script, autocommit, one statement per batch of `-v batch` (default 500) A rows with `call_quality_status IS NULL AND start_time >= :since`.
- `-v since` is required.
- Prints a progress line per batch and totals.
- Skips rows in compressed chunks (the function refuses them too).
- Only the function's `call_*` UPDATE touches `cdrs`: never billing or rating columns, per-leg quality or `exported_at`.
- Idempotent. Records `data_migrations` row `55_cdr_call_quality_refill`.

```
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/55_cdr_refresh_call_quality_fix.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT l.lanname, p.proconfig FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang WHERE p.oid = 'cdr_refresh_call_quality(varchar, timestamptz)'::regprocedure"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT count(*) FROM cdrs WHERE leg IS DISTINCT FROM 'B' AND call_quality_status IS NULL AND start_time >= '2026-10-23 09:00+00'"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -v since='2026-10-23 09:00+00' -f /opt/revup/docker/postgres/backfill/55_cdr_call_quality_refill.psql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT count(*) FROM cdrs WHERE leg IS DISTINCT FROM 'B' AND call_quality_status IS NULL AND start_time >= '2026-10-23 09:00+00'"
```
Expected: `plpgsql|{timescaledb.enable_dml_decompression=off}`, N, batch lines, `0`.

The general rule this incident produced is in [cdrs: DML and DDL rules](#cdrs-dml-and-ddl-rules).

### Applying migration 50 + its backfill — East primary only (replicates)

Order: **50 → API deploy → backfill → 51 → 51 reclassify.**

- Re-run the backfill once after every API node is on the new build. Re-runs are no-ops for processed rows.
- The old API tolerates `50` (it names none of the columns).
- The new API's read endpoints select the new columns, so `50` must come first. Its INSERT tier fallback is only a safety net.
- Since 2026-10-23, apply `55` after `50` (see [Re-apply hazards](#re-apply-hazards)).

```
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/50_cdr_quality_accuracy.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT count(*) FROM information_schema.columns WHERE table_name='cdrs' AND column_name IN ('quality_status','quality_grade','quality_source','call_quality_grade','call_mos')"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT round(cq_mos(cq_r_factor(0,1))::numeric,2), round(cq_mos(cq_r_factor(1,1))::numeric,2)"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/backfill/50_cdr_quality_backfill.psql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT count(*) FROM cdrs WHERE quality_source IS NULL"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/51_cdr_quality_no_media.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/backfill/51_reclassify_no_media.psql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -Atc "SELECT quality_status, count(*) FROM cdrs WHERE quality_status IN ('no_rtp','no_media') GROUP BY 1 ORDER BY 1"
```
Expected: `5`, `4.41|4.33`, backfill report, `0`.

Backfill rules (`docker/postgres/backfill/50_cdr_quality_backfill.psql`):

- psql script, autocommit, one UPDATE per TimescaleDB chunk (`timescaledb_information.chunks` + `\gexec`).
- Sets `timescaledb.max_tuples_decompressed_per_dml_transaction = 0`.
- **Never** `-1` or `BEGIN`.
- Idempotent: processes only `quality_source IS NULL`.
- Snapshot first: `cdr_quality_backfill_50_snapshot`. The UPDATE is driven from the snapshot.
- Ring-fenced: never billing or rating columns, never `exported_at`.
- The exact rollback command is in the file header. Keep the snapshot table until the release is accepted.
- The TimescaleDB chunk branch runs in production only. Tests exercise the plain-PostgreSQL branch with the same UPDATE body.

`51_reclassify_no_media.psql` follows the same rules:

- Snapshot `cdr_quality_reclass_51_snapshot` of every leg it converts and every A row it re-refreshes.
- Idempotent: only rows still `no_rtp`.
- Re-run it after any re-run of the 50 backfill, which still applies the inbound-only gate.

Never `DROP COLUMN` any 50 column. Rollback of `50` = stop writing.

### Applying the leg-split migrations (48 → 49) — East primary only (replicates)

Order: **47 (if not yet) → 48 → API deploy → 49.** `49` may also run right after `48`; it does not depend on the API build.

`48` must precede the API build. That build still lands every A-leg row on an older schema through its tiered INSERT fallback, but it drops carrier B-leg rows, and its CDR read endpoints filter on `leg` (they return 500 without the column).

```
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/48_cdr_call_legs.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -c "\d+ cdrs" | grep -E "leg|call_id|leg_attempt"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/49_cdr_call_legs_index_cagg.sql
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -c "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'idx_cdrs_call_id';"
hostname | grep -q '^services$' && sudo -u postgres psql -d voip -c "SELECT view_name, materialized_only FROM timescaledb_information.continuous_aggregates WHERE view_name = 'cdr_hourly_stats';"
```

- **Never `-1` / `--single-transaction` / a surrounding `BEGIN` for `49`.** `transaction_per_chunk` and `refresh_continuous_aggregate` refuse to run in a transaction block.
- **Never `DROP COLUMN`** `leg` / `call_id` / `leg_attempt`. Rollback = stop writing them.
- To suppress already-written B rows from the CDR export: `UPDATE cdrs SET exported_at = now() WHERE leg = 'B' AND exported_at IS NULL;` (`docs/CDR_BILLING_REMEDIATION_PLAN.md` §6). Any change to what the export sends is the owner's call: the billing consumer is told first.

### Test harness for `cdrs` migrations

- `tests/cdr_schema.py` replays `CDR_COLUMN_MIGRATIONS` on every scratch `cdrs`: `23`, `47`, `48`, `50`, `51`, `55`, `60`, `65` (`tests/cdr_schema.py:49-71`).
- `49` is run through the real `psql` binary by `tests/test_cdr_leg_split.py` on vanilla PostgreSQL. The TimescaleDB branch is **not** exercised there.
- How the harnesses work: `tests/CLAUDE.md`.

---

## Hot-Path Tables (Call Setup)

These are read during call setup and must stay fast. Each zone reads its local replica (East reads the primary).

| Object | Read by | Lookup |
|---|---|---|
| `rcf_numbers` | `docker/freeswitch/scripts/inbound_router.lua` via `lib/db_client.lua` | DID → `forward_to`. Hash index `idx_rcf_did_lookup` on `did` |
| `number_routing` (view) | `resolve_destination()` in `docker/freeswitch/scripts/lib/db_client.lua`, on every RCF forward | One `WHERE did = $1`, pushed into every arm's index on `did`. 0 or 1 row |
| `ivr_fs_number` (view, `59`) | FreeSWITCH IVR engine | One `WHERE did = $1` per IVR call (`ivr_numbers` UNIQUE(did) + PK joins). Prompt audio is read by sha from `ivr_prompt_audio` only on a cache miss |
| `customers` | Joined by `rcf_numbers` lookups and every `number_routing` arm | Index `idx_customers_id_status (id, status)` |
| `trunk_auth_ips` | Kamailio `sqlops` (`route[TRUNK_AUTH]`) | Hash index `idx_trunk_ip_lookup` on `ip_address` |
| `carrier_trunks` | Kamailio `sqlops` (carrier trust, `X-Carrier-IP` validation) and FreeSWITCH (termination order) | Trust: point read on `carrier_trunks_ingress_ip_key`. Termination scan: `idx_carrier_trunks_enabled_direction` over a handful of rows |
| `high_risk_prefixes` | Fraud prefix check | `idx_hrp_prefix` (`text_pattern_ops`) |

Notes:

- `number_routing` is defined on the primary and arrives on every replica by replication. It must exist on the primary before any replica is re-cloned.
- `carrier_trunks` admin CRUD is `/v1/carrier-trunks` (see `docker/api/CLAUDE.md`). FreeSWITCH caches the termination list for 60 s.
- A new call-path table needs an index for its point lookup and a measured query latency under 5 ms.

## Database Users

| Role | Privileges | Used by | Created by |
|---|---|---|---|
| `voip` | Superuser, owner | Local schema init | The image's `POSTGRES_USER`. Not created by init SQL |
| `freeswitch` | `SELECT` on core tables and specific views; `SELECT, INSERT` on `cdrs`; nothing on voicemail or IVR tables | FreeSWITCH Lua, Kamailio `sqlops` | `init/01_extensions.sql` |
| `api` | `ALL` on most tables; `SELECT, INSERT` only on `voicemail_access_log` | FastAPI | `init/01_extensions.sql` |
| `grafana_ro` | Read-only + `pg_monitor`; revoked from voicemail and IVR tables | Grafana dashboards, primary only | `init/24_grafana_ro.sql` |
| `postgres` | Superuser | The owner, for every production migration (`sudo -u postgres psql`) | PostgreSQL itself |

Roles referenced by config but **not created by any file in this repo** (hand-provisioned in production):

- `replicator`: streaming replication.
- `metrics_ro`: `postgres-exporter` (`docker-compose.services.yml:590`), direct to `:5432`.
- `pgb_stats`: `pgbouncer-exporter` (`docker-compose.services.yml:617`).

After a restore without globals, re-grant from the `GRANT` statements in the `init/` files (`docs/runbooks/DB_RESTORE_RUNBOOK.md` step 5).

## PgBouncer Configuration

File: `docker/postgres/pgbouncer.ini`. This is the local config; it documents the settings the platform expects. The production files are on the VMs.

| Setting | Value |
|---|---|
| `pool_mode` | `transaction` |
| `max_client_conn` | 1000 |
| `default_pool_size` | 100 (`reserve_pool_size` 20) |
| `auth_type` | `md5` via `userlist.txt` locally. Zone replicas in production use `scram-sha-256` (source: this guide's replication notes; not in git) |
| Listen | `0.0.0.0:6432` |
| `server_reset_query` | `DISCARD ALL` |

What transaction pooling requires from callers (prepared statements, explicit casts, session state) is in `docs/agents/DATABASE.md`. The API's pool settings are in `docker/api/src/db/database.py:43-47`.

## Multi-Zone Replication — LIVE (since 2026-07-22)

`central-db` was serving Central by the 2026-07-23 three-zone go-live. The node facts below come from `PRODUCTION_ARCHITECTURE.md` §8 and the runbooks; they describe live VMs and cannot be checked from this repo.

| Node | Role | IP | Zone | Slot |
|---|---|---|---|---|
| `services` | Primary (read-write) | 10.142.0.103 | us-east1-b | — |
| `east-db-standby` | HA hot standby (failover target) | 10.142.0.87 | us-east1-c | `east_standby` |
| `west-db` | West read replica | 10.138.0.2 | us-west1-b | `west_standby` |
| `central-db` | Central read replica | 10.128.0.2 | us-central1-b | `central_standby` |

- Streaming physical replication, role `replicator`, one physical slot per standby.
- Recorded replay lag: about 2 ms same-region, about 130 ms cross-region.
- **Each zone runs its own PgBouncer** on the local replica (`:6432` → local `:5432`, transaction pool).
- Zone FreeSWITCH and SBCs point `DB_HOST` at the local replica. **All writes go to the East primary through the API.**
- The local Docker setup is single-node. Do not assume single-node when reasoning about production.
- Runbooks: failover `docs/runbooks/DB_FAILOVER_RUNBOOK.md` (promote `east-db-standby`); restore and PITR `docs/runbooks/DB_RESTORE_RUNBOOK.md` (pgBackRest).

**After any primary disk or WAL incident**

- Run `SELECT slot_name, active FROM pg_replication_slots` and check all three standbys.
- A missing slot means that replica must be re-cloned.
- `sandbox_replica` is gone: the old sandbox replica (10.142.0.102) has no slot on the primary (`PRODUCTION_ARCHITECTURE.md` §8.1, verified 2026-09-04; tracked there as §12 #2). Do not count it.

**Adding or re-cloning a zone replica (the Central procedure)**

1. `pg_basebackup` from the primary.
2. Set recovery parameters (`max_worker_processes` and the like) **≥ the primary's**.
3. Pin TimescaleDB to the **exact** primary extension version (`timescaledb-2-postgresql-16=<ver>`), or PostgreSQL will not start.
4. Strip any `recovery_target` / `restore_command` from `postgresql.auto.conf`. Clones inherit them from an earlier `--type=immediate` restore and then pause instead of streaming.
5. Stand up the local PgBouncer, with its userlist generated from the replica's own `pg_authid`.
6. Add a `voip-media-<zone>` → replica `:6432` firewall rule. The media subnet is not covered by `default-allow-internal`.

**Gotchas**

- Replication slots are not in pgBackRest backups. Recreate them after any restore, before re-cloning standbys.
- Debian keeps PostgreSQL config in `/etc`. Use `pg_ctlcluster`, not `pg_ctl -D`.

## Adding a New Table

1. Create `NN_schema_name.sql` in `init/` with the next number.
2. Add indexes: hash or btree for exact lookups, btree for ranges.
3. Grant deliberately. Default to `GRANT ALL ... TO api`. Grant `freeswitch` `SELECT` only when the call path reads it; for sensitive data give FreeSWITCH a narrow view instead (the `vm_fs_mailbox` and `ivr_fs_number` pattern) and REVOKE `grafana_ro`'s default privileges.
4. Role-guard the grants (`pg_roles` check).
5. If the table is on the call path, index the point lookup and measure query latency under 5 ms.
6. Follow [Migration process](#migration-process): check line, test, header command.
7. Production: the owner runs the SQL on the East primary. Init scripts run only on a first `initdb`.

## History

- 2026-07-22: streaming replication live; `central-db` serving by 2026-07-23.
- 2026-09-04: `sandbox_replica` slot confirmed absent on the primary.
- 2026-09-22 → 09-25: CDR leg split (48/49), STIR outcome (47), call-quality accuracy (50/51).
- 2026-09-23: API Calling retired; `03` tables kept.
- 2026-10-15: Sinch toll-free origination (52).
- 2026-10-23: Sinch redundant termination (53), encrypted voicemail (54), transcription (56), customer-numbers index (57).
- 2026-10-23: **PG primary disk-full incident.** Runaway WAL from `cdr_refresh_call_quality()` decompressing compressed chunks. Fixed by migration 55. The `central_standby` slot was lost; `central-db` was re-cloned from the primary (owner-confirmed 2026-10-24).
- 2026-10-25: voicemail outage resilience (58), Visual IVR (59/60), Flow assistant (61).
- 2026-10-30: Verizon trunks (62) verified against 01..61 in a throwaway TimescaleDB container, applied twice.
- 2026-11-03: admin redesign (63), tier-1 carriers (64), premium fallback breadcrumb (65) committed.
- 2026-12-22: guide restructured; rows added for migrations 24–39 and 43–46, which the previous version did not list.
- 2027-01: customer account numbers (66).
