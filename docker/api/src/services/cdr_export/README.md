# CDR export forwarder

A standalone process that reads unexported rows from `cdrs`, writes them to a CSV file, uploads the file over FTP to the billing gateway (FileMage), and marks the rows as exported. The billing consumer downstream is Equinox.

Last checked against the code: 2026-12-22.

## Start here

**What it does**

- Selects settled, unexported CDRs (`exported_at IS NULL`, older than a lag window), oldest first, up to a batch size.
- Builds one CSV per batch: billing fields first, then every other stored column. The header row names each field.
- Uploads the file by FTP, then sets `cdrs.exported_at` on the shipped rows and records the file in `cdr_export_log`.
- Delivery is at least once. A file can be sent twice, a row is never silently dropped.
- It is not part of the FastAPI app. It has its own process, its own DB pool, and no router or lifespan hook, so it cannot affect the API or `/health`.
- **State:** switched by `CDR_EXPORT_ENABLED`, default off. Whether it is on in production is set in the services VM's `.env`, which is not in this repository.

**Key files**

| Path | What it is for |
|---|---|
| `docker/api/src/services/cdr_export/exporter.py` | `SELECT_COLUMNS`, `SELECT_DERIVED`, `select_batch`, `build_file`, `send_batch`, `run_once`, `run_loop`, `dry_run`, the lease |
| `docker/api/src/services/cdr_export/formatter.py` | `EquinoxFormatter`, `_BILLING_BLOCK`, `_FIDELITY_BLOCK`, `FIELDS`, `IVR_FIELDS`. The only place that knows the file's column order and value formats. Pure, no I/O. |
| `docker/api/src/services/cdr_export/config.py` | `ExportConfig.from_env()`: every `CDR_EXPORT_*` variable and its default |
| `docker/api/src/services/cdr_export/ftp_client.py` | `FTPClient`: `test_connection()`, `upload_bytes()`. Retries transient errors (3 attempts). Never logs the password. |
| `docker/api/src/services/cdr_export/__main__.py` | CLI: `test-connection`, `dry-run`, `run-once`, `run-loop` |
| `docker/postgres/init/21_cdr_export.sql` | `cdrs.exported_at`, index `idx_cdrs_unexported`, tables `cdr_export_log` and `cdr_export_lock` |
| `docker-compose.services.yml` (service `cdr-exporter`) | The scheduled runner, behind the `cdr-export` compose profile |
| `tests/test_cdr_export.py` | Unit tests, the schema drift guard, and a real-PostgreSQL select test |
| `docs/CDR_LEG_SPLIT_CONTRACT.md` | The A/B leg contract the file implements |

**Commands**

```bash
# Tests (from the repo root; see docs/agents/TESTING.md for tools and skips)
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests/test_cdr_export.py -q -rs

# Preview the next file. Read-only: no upload, nothing marked.
sudo docker compose -f docker-compose.services.yml --profile cdr-export run --rm cdr-exporter python -m services.cdr_export dry-run
```

The operator commands for a first send and for the scheduled runner are in [CLI and operation](#cli-and-operation). Agents do not run them: production is the owner's.

**Rules**

- **Any change to what the file contains ships behind an opt-in flag, default off.** With the flag off the file must be byte-identical to before. The owner tells the billing consumer first and turns the flag on after they confirm. `CDR_EXPORT_IVR_COLUMNS` is the pattern to copy.
- **Never move or rename an existing column.** The consumer maps by position and name. New columns are appended at the end.
- **Never hold a DB transaction across the FTP upload, and never use a session advisory lock.** PgBouncer runs in transaction mode. See [Delivery and locking](#delivery-and-locking).
- **Keep the `start_time` bounds on the watermark UPDATE.** Without them the UPDATE decompresses every compressed `cdrs` chunk. This was the 2026-10-23 WAL incident.
- **Every SQL parameter carries an explicit `::type` cast**, and the pool uses `statement_cache_size=0`. PgBouncer rules: `docs/agents/DATABASE.md`.
- **Never log `ftp_password`.** Log `cfg.redacted()`.
- **A new `cdrs` column must be either exported or listed as not exported.** The drift guard in `tests/test_cdr_export.py` fails until one of the two is done.

**Read next**

- Adding a `cdrs` column to the export → [Adding a column](#adding-a-column)
- What the consumer receives → [File format](#file-format) and [Field contract](#field-contract)
- Configuration → [Environment variables](#environment-variables)
- Sending for the first time, or running the loop → [CLI and operation](#cli-and-operation)
- Duplicates and the lease → [Delivery and locking](#delivery-and-locking)
- Backlog, compression, retention → [Compression and retention](#compression-and-retention)
- How CDR rows are written in the first place → `docker/api/src/CLAUDE.md` (CDR ingest) and `docs/CDR_LEG_SPLIT_CONTRACT.md`
- The `cdrs` table, hypertable cautions and migrations → `docs/agents/DATABASE.md`, `docker/postgres/CLAUDE.md`

## File format

- CSV, UTF-8, lines end with CRLF (`exporter.LINE_TERMINATOR`), including the last line.
- One header row, always. No trailer row (the formatter supports one, it is off).
- Minimal quoting through Python's `csv` module, comma delimiter.
- Filename: `{prefix}{timestamp}_{8 hex}{ext}`, for example `CDR_20260724150405_1a2b3c4d.csv`. The suffix prevents collisions within one second.
- **89 columns by default. 95 with `CDR_EXPORT_IVR_COLUMNS=true`.**

Column order (`formatter._FIELD_DEFS`, asserted by `test_header_billing_block_first_exact_order`):

1. **Billing block, 23 columns:** `call_id`, `leg`, `uuid`, `customer_id`, `product_type`, `direction`, `answered`, `billed_seconds`, `billed_ms`, `ring_ms`, `duration_ms`, `billable_ms`, `start_time`, `answer_time`, `end_time`, `caller_id`, `destination`, `carrier_used`, `on_net`, `origin_customer_id`, `terminating_customer_id`, `hangup_cause`, `sip_code`.
2. **Every remaining stored column** in schema order: the base table (`05_schema_cdr.sql`, starting with `id`), then `sbc_id` (18), `on_net_hops` (23), `inbound_carrier`, `inbound_carrier_pop` (40).
3. **Later migrations, appended:** `stir_outcome`, `stir_eff_actual` (47), `leg_attempt` (48), then the 17 call-quality columns of migration 50, ending at `call_quality_leg`.
4. **Only with the IVR flag on:** `ivr_flow_id`, `ivr_flow_version`, `ivr_exit`, `ivr_path`, `ivr_transfer_to`, `ivr_seconds` (60).

What is not in the file:

| Column | Why |
|---|---|
| `exported_at` | The watermark itself. It is NULL at export time. |
| `term_premium_fallback` (migration 65) | A routing breadcrumb, kept out so the file is unchanged. Listed in `_NOT_EXPORTED` in `tests/test_cdr_export.py`. |

Fields that are computed in the SELECT, not stored (`exporter.SELECT_DERIVED`):

| Field | Definition |
|---|---|
| `answered` | `answer_time IS NOT NULL` |
| `billed_ms` | `0` when unanswered, else `billable_ms` (never negative) |
| `billed_seconds` | `ceil(billed_ms / 1000)` |
| `ring_ms` | `start_time` to `answer_time`, or to `end_time` when unanswered |
| `call_id` | `COALESCE(call_id, uuid)`, so rows older than the leg split still carry one |
| `leg` | `COALESCE(leg, 'A')`, so rows older than the leg split are exported as A-legs |

Value formats (`formatter.py`):

| Column group | Rendering |
|---|---|
| Timestamps (`start_time`, `answer_time`, `end_time`, `rated_at`) | ISO-8601 UTC without microseconds: `2026-07-24T15:04:05Z` |
| Money (`rate_per_min`, `total_cost`, `carrier_cost`, `margin`) | 6 decimal places |
| Quality numerics (`mos`, `jitter_*`, `packet_loss_pct`, `r_factor`, `fs_*`, `burst_ratio`, `call_mos`, ...) | The stored value, unchanged |
| Integers (durations in ms, counts, bytes, ids, codes) | Plain integer |
| `fraud_flags` (JSONB) | Compact JSON, no spaces |
| Booleans (`on_net`, `answered`) | `true` / `false` |
| `traffic_grade` | `enterprise` is written as `standard`. Every other value is unchanged. The consumer keeps receiving the words used before migration 63 (owner decision 2026-11-03). |
| Text | Unchanged |
| NULL | Empty string |

## Field contract

This is what the rater relies on. It is also in the comment above `_BILLING_BLOCK` in `formatter.py` and in `docs/CDR_LEG_SPLIT_CONTRACT.md`.

| Field | Meaning |
|---|---|
| `call_id` | Call identity. Group the legs of one call on it. |
| `leg` | `A` = the call. `B` = one carrier bridge attempt of that call. |
| `uuid` | Unique per row (the FreeSWITCH channel uuid). **The dedup key.** |
| `answered` | `true` / `false` |
| `billed_seconds` | **The quantity to rate.** `0` when `answered=false`. |
| `billed_ms` | Exact billable milliseconds, answer to hangup |
| `ring_ms` | Not billable |
| `duration_ms` | Not billable: whole channel life including ringing |
| `billable_ms` | The raw stored value, for fidelity only |
| `leg_attempt` | 1..N on B rows, empty on A rows |

Rating rules:

- Count calls as `leg='A'` rows.
- Rate every row on its own `billed_seconds`.
- Never rate a leg by reference to its partner leg.
- Unanswered rows are exported on purpose, with `billed_seconds=0`. They must not be rated. Exporting them lets the consumer reconcile row counts against `cdr_export_log.row_count`.

Product notes:

- Visual IVR rows (`product_type=ivr`, A-leg and transfer B-legs) are rated to zero for now by `rate_cdr()` (migration 59).
- Voicemail rows are rated at $0. The root guide lists "Equinox must skip `product_type=voicemail`" as an open item.

## Adding a column

1. Add the column to `cdrs` in a new migration under `docker/postgres/init/`. Process: `docs/agents/DATABASE.md`.
2. Decide with the owner whether it is exported.
3. **Not exported:** add its name to `_NOT_EXPORTED` in `tests/test_cdr_export.py` and add the migration file to the list in `test_drift_guard_covers_every_cdrs_add_column_migration`. Stop here.
4. **Exported:** append it to the end of `exporter.SELECT_COLUMNS` and to the end of `formatter._FIDELITY_BLOCK`, with the right formatter.
5. Put it behind an opt-in flag, default off, the way the IVR columns are:
   - a `CDR_EXPORT_*` boolean in `config.py`;
   - a name tuple like `exporter.IVR_COLUMNS` / `formatter.IVR_FIELDS`, filtered out of the SELECT and the header when the flag is off;
   - the variable passed through in `docker-compose.services.yml` (`cdr-exporter` service) and listed in `.env.services.example`.
6. Add tests that the default header is unchanged and that the flag appends exactly the new columns (see `test_ivr_columns_off_by_default_header_ends_at_call_quality_leg`).
7. The owner tells the billing consumer, then turns the flag on.

With the flag off the new column is not even selected, so the exporter keeps working on a database that does not have the migration yet.

## Environment variables

All are read in `config.py`. `DATABASE_URL` is read by the shared `db.database` module.

| Variable | Default | Meaning |
|---|---|---|
| `CDR_EXPORT_ENABLED` | `false` | Master switch. Off: `run-once` and `run-loop` do nothing and say so. `test-connection` and `dry-run` still work. |
| `CDR_EXPORT_IVR_COLUMNS` | `false` | Adds the 6 Visual IVR columns at the end. Off: the file ends at `call_quality_leg`, byte-identical to before migration 60. |
| `CDR_EXPORT_FTP_HOST` | `10.142.0.71` | Gateway host |
| `CDR_EXPORT_FTP_PORT` | `21` | FTP control port |
| `CDR_EXPORT_FTP_USER` | empty | FTP user |
| `CDR_EXPORT_FTP_PASSWORD` | empty | FTP password. Never logged. |
| `CDR_EXPORT_FTP_DIR` | `/` | Remote directory |
| `CDR_EXPORT_FTP_PASSIVE` | `true` | Passive mode |
| `CDR_EXPORT_FTP_TLS` | `false` | `true` = explicit FTPS (`FTP_TLS` + `PROT P`) |
| `CDR_EXPORT_FTP_TIMEOUT` | `30` | Socket timeout, seconds |
| `CDR_EXPORT_BATCH_SIZE` | `5000` | Maximum rows per file |
| `CDR_EXPORT_LAG_SECONDS` | `120` | Only rows with `end_time` older than this are exported, so late ingests have landed |
| `CDR_EXPORT_SKIP_EMPTY` | `true` | No rows due means no file |
| `CDR_EXPORT_INTERVAL_SECONDS` | `900` | `run-loop` period |
| `CDR_EXPORT_LOCK_TTL_SECONDS` | `900` | Lease lifetime. Keep it longer than the slowest cycle. |
| `CDR_EXPORT_FILENAME_PREFIX` | `CDR_` | |
| `CDR_EXPORT_FILENAME_EXT` | `.csv` | |
| `CDR_EXPORT_FILENAME_TS_FORMAT` | `%Y%m%d%H%M%S` | `strftime` format |
| `CDR_EXPORT_DELIMITER` | `,` | Field delimiter. Read by `config.py`, but not passed through by `docker-compose.services.yml`, so setting it in `.env` has no effect on the `cdr-exporter` service today. |
| `CDR_EXPORT_QUOTE_ALL` | `false` | Quote every field. Same caveat as the delimiter. |

Booleans accept `1`, `true`, `yes`, `on` (any case). A non-integer value for an integer variable logs a warning and uses the default.

## CLI and operation

The module path is `services.cdr_export` because the image's working directory `/app` is `docker/api/src`.

| Subcommand | Touches DB | Uploads | Needs `CDR_EXPORT_ENABLED` |
|---|---|---|---|
| `test-connection` | no | no (connects, logs in, lists the directory) | no |
| `dry-run` | read only | no | no |
| `run-once` | yes | yes, one batch | yes |
| `run-loop` | yes | yes, every interval | yes. With the flag off it logs once and exits. |

**Run the CLI in the `cdr-exporter` service, not in `api`.** Only the `cdr-exporter` service receives the `CDR_EXPORT_*` variables from `.env` (`docker-compose.services.yml`). Inside the `api` container they are unset, so `run-once` is a no-op and `test-connection` uses an empty user and password.

```bash
# On the services VM. Each is a single line.
sudo docker compose -f docker-compose.services.yml --profile cdr-export run --rm cdr-exporter python -m services.cdr_export test-connection
sudo docker compose -f docker-compose.services.yml --profile cdr-export run --rm cdr-exporter python -m services.cdr_export dry-run
sudo docker compose -f docker-compose.services.yml --profile cdr-export run --rm cdr-exporter python -m services.cdr_export run-once

# Scheduled runner (does not start with a plain `up -d`)
sudo docker compose -f docker-compose.services.yml --profile cdr-export up -d cdr-exporter
sudo docker compose -f docker-compose.services.yml logs -f cdr-exporter
```

The `run --rm` form follows from the compose file. It has not been run for this guide.

First send, in order:

1. `test-connection`: fix credentials or firewall until it lists the directory.
2. `dry-run`: read the filename, header and first lines. Nothing is sent.
3. `run-once` with `CDR_EXPORT_ENABLED=true`: sends one batch. Then check:
   ```sql
   SELECT status, filename, row_count, sent_at FROM cdr_export_log ORDER BY created_at DESC LIMIT 5;
   SELECT count(*) FROM cdrs WHERE exported_at IS NULL;
   ```
4. Start the `cdr-exporter` service.

What the operator supplies: the FTP user and password, the host and port if different from the default, the remote directory, the filename convention the consumer expects, and whether FTPS is required.

## Delivery and locking

One cycle (`exporter.send_batch`):

1. Claim the lease in `cdr_export_lock`. If another runner holds it, log and skip (`locked`).
2. Select the batch. Empty and `skip_empty` on: stop (`nothing_to_do`).
3. Build the file in memory.
4. Insert a `pending` row in `cdr_export_log`.
5. Upload. No DB transaction is open during the upload.
   - Success: set `exported_at` on the batch's rows, mark the log row `sent`.
   - Failure: mark the log row `failed`. The rows stay unexported and go out on the next cycle.
6. Release the lease, always.

**At least once.** If the process dies after the upload and before the watermark UPDATE, the same rows are sent again in a new file. The consumer must dedup on the row `uuid`. A duplicate file is preferred over a lost CDR, because this is billing data.

**Why a lease row and not an advisory lock:**

- The process reaches PostgreSQL through PgBouncer in transaction mode.
- Consecutive statements can run on different server connections.
- A session advisory lock would not be held reliably across the cycle and could be left on a pooled connection, blocking every later cycle.
- Claiming and releasing the lease are each one `UPDATE`, which is safe through transaction pooling.
- A crashed runner's lease expires after `CDR_EXPORT_LOCK_TTL_SECONDS`. Release only clears the runner's own lease (`WHERE locked_by = <host:pid>`).

## Compression and retention

`cdrs` is a TimescaleDB hypertable. Chunks compress after 1 day and are dropped after 90 days (`docker/postgres/init/05_schema_cdr.sql:95`, `:98`).

- **Export promptly.** A row still unexported after 90 days is dropped by retention and is never exported. Watch the backlog:
  ```sql
  SELECT count(*), min(start_time) FROM cdrs WHERE exported_at IS NULL;
  ```
  and `cdr_export_log` for `failed` rows.
- **The watermark UPDATE is bounded by the batch's `start_time` range** (`exporter._mark_rows_exported`). `id = ANY(...)` alone cannot exclude chunks, so it would decompress every compressed chunk. With the bounds only the batch's own chunks are touched.
- With the default lag and interval the working set stays in recent, uncompressed chunks. A large old backlog means the UPDATE writes into compressed chunks, which is slower and generates WAL. Tell the owner before clearing one.

More on hypertable cautions: `docs/agents/DATABASE.md`.

## Tests

`tests/test_cdr_export.py` covers:

| Area | Tests |
|---|---|
| Value formats and quoting | `test_formatter_*` |
| Filename and file building | `test_build_filename_*`, `test_build_file_*` |
| Cycle outcomes with a fake pool and fake FTP | `test_send_batch_*` |
| Password never logged | `test_ftp_password_never_logged_*` |
| Schema drift guard | `test_select_columns_equal_full_cdrs_schema`, `test_formatter_source_keys_match_select_columns`, `test_drift_guard_covers_every_cdrs_add_column_migration` |
| Column order | `test_header_billing_block_first_exact_order` |
| Opt-in IVR columns | `test_ivr_columns_*`, `test_build_file_header_follows_the_flag` |
| The real SELECT on PostgreSQL (A, B, legacy and unanswered rows) | `test_export_select_on_real_pg_a_b_legacy_unanswered`. Skips without PostgreSQL binaries. CI fails on skips. |

How to run tests and what skips: `docs/agents/TESTING.md`.

## History

- 2026-11-03: `traffic_grade` `enterprise` is exported as `standard` (owner decision, with migration 63). `term_premium_fallback` (migration 65) is not exported.
- 2026-10-25: Visual IVR columns (migration 60) added behind `CDR_EXPORT_IVR_COLUMNS`, default off.
- 2026-10-23: watermark UPDATE bounded by `start_time` after the WAL/disk-full incident on the primary.
- 2026-09-23 (leg split, migrations 48/49): billing block moved to the front of the file. Derived fields `answered`, `billed_seconds`, `billed_ms`, `ring_ms` added. `leg` and `call_id` are filled on every row. B-leg rows are exported.
- 2026-09 (call quality, migration 50, `docs/CALL_QUALITY_ACCURACY_PLAN.md`). For the consumer:
  - **Same column names, new meanings from the deploy onward:**
    - `mos`, `r_factor`: ITU-T G.107 E-model values (clean G.711 = 4.41). Empty unless the leg was graded.
    - `packet_loss_pct`, `packet_loss_count`: true inbound loss.
    - `jitter_avg_ms`, `jitter_max_ms`: RFC 3550 interarrival jitter. Empty on unpatched FreeSWITCH, never estimated.
  - **Now always empty:** `quality_pct`, `jitter_min_ms`.
  - **Raw FreeSWITCH values moved to** `fs_mos`, `fs_quality_pct`, `fs_jitter_max_std_ms`. The old `packet_loss_count` meaning is `rtp_audio_in_skip_packet_count`.
  - **17 columns appended after `leg_attempt`**, in this order: `quality_status`, `quality_grade`, `quality_source`, `fs_mos`, `fs_quality_pct`, `fs_jitter_max_std_ms`, `rtp_audio_in_skip_packet_count`, `packets_expected`, `loss_bursts`, `packets_reordered`, `ssrc_changes`, `burst_ratio`, `inbound_media_ratio`, `call_quality_status`, `call_quality_grade`, `call_mos`, `call_quality_leg`.
  - **`quality_source` tells old from new:** `fs_patch_v1` / `fs_legacy` = written by the new API. `backfill_v1` = history recomputed by `docker/postgres/backfill/50_cdr_quality_backfill.psql`. Empty = a row exported before the change.
  - **Already-exported rows are not re-exported.** The backfill never touches `exported_at`.
- 2026-07-24: first version. Full-column dump, flag-gated.
