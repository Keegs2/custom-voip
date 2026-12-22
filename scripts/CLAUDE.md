# scripts/ — host scripts, watchdogs and one-off tools

Shell, SQL and Python that run outside the containers: on a VM host (installed as systemd timers), on the PostgreSQL primary, or on a workstation.

## Start here

**What it does**

- Backs up the PostgreSQL primary (pg_dump, pgBackRest, CDR archive) and watches replication. `scripts/backup/`.
- Pages a human through one path: a syslog line tagged `revup-alert` → Ops Agent → Cloud Logging → the `infra/monitoring` log-match policy.
- Watches FreeSWITCH on every media VM (`scripts/fs-watchdog/`) and relays firing vmalert alerts (`scripts/vmalert-pager/`).
- Reports which hand-applied migrations are present (`scripts/db/check_migrations.sql`).
- Backfills the Homer SIP number index (`scripts/homer/`).
- Holds old bring-up and test scripts that are **obsolete** (see the table; do not run them).

**Key files**

| Path | What it is for |
|---|---|
| `scripts/db/check_migrations.sql` | Read-only report of migrations 22..65. Run before every deploy. |
| `scripts/backup/install_backup_timers.sh` | Installs every backup and guard timer on the services VM. |
| `scripts/backup/systemd/revup-alert@.service` | The shared "unit failed → page" relay. All three installers copy it. |
| `scripts/fs-watchdog/fs_watchdog.sh` | Pages when the FreeSWITCH container or its ESL dies. |
| `scripts/vmalert-pager/vmalert_pager.sh` | Pages each newly firing vmalert alert once. |
| `scripts/homer/backfill_sip_number_index.sh` | Fills `qryn.sip_number_index` for days before the view existed. |
| `scripts/services-tuning/apply_pg_32gb.sh` | Writes the PostgreSQL tuning drop-in on the `services` VM. |

**Commands**

Agents run only the local tests. Everything else is delivered to the owner as a single-line command.

```bash
# Local, safe (the first is also a CI step)
bash scripts/vmalert-pager/test/run_tests.sh
python3 -m pytest -q scripts/backup/test/test_paging_units.py

# Owner, on the VM named in the table below
sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
sudo /opt/revup/scripts/backup/install_backup_timers.sh
sudo /opt/revup/scripts/fs-watchdog/install_fs_watchdog.sh
sudo /opt/revup/scripts/vmalert-pager/install_vmalert_pager.sh
```

**Rules**

- **Never run a script against a VM, the database or GCP.** The owner runs them. Deliver the exact single-line command and the expected output.
- **Never run the scripts marked obsolete.** Several would write pre-cutover values over live config.
- A guard that pages must `exit 0` after its own `revup-alert` line. A non-zero exit trips `OnFailure` and pages a second, generic line.
- Every `revup-*.service` declares `OnFailure=revup-alert@%p.service`. `scripts/backup/test/test_paging_units.py` enforces it.
- Re-run the matching installer after a `git pull` that changes a unit file. Units are copied to `/etc/systemd/system`, not linked.
- No secrets in this directory. `backup.env.example` holds none; GCS access is the VM's service account.

**Read next**

- Which script does what, where, and whether it is safe → [Script inventory](#script-inventory).
- Why a script is marked obsolete → [Obsolete and dangerous scripts](#obsolete-and-dangerous-scripts).
- Timer schedules → [Systemd units](#systemd-units).
- Backup design and activation order → `scripts/backup/README.md`. Restore → `docs/runbooks/DB_RESTORE_RUNBOOK.md`.
- What pages and what does not → `docs/agents/OBSERVABILITY.md`.
- Migration rules → `docker/postgres/CLAUDE.md`. Number index deploy and rollback → `docker/homer/CLAUDE.md`.

## Script inventory

Columns:

- **Runs on**: `local` = a workstation with the repo; otherwise the VM role.
- **Effect**: `read-only`, `writes` (changes state, can be repeated) or `destructive` (deletes data or overwrites live config).
- **Status**: `used` = referenced by a current runbook, guide, unit or CI; `one-off` = did its job, kept for the record; `obsolete` = do not run.

### Top level

| Path | What it does | Runs on | Effect | Status |
|---|---|---|---|---|
| `scripts/apply-zone-env.sh` | Upserts West zone keys into `/opt/revup/.env` (roles `west-sbc-1`, `west-sbc-2`, `west-fs`). | West SBC / media VM | destructive (overwrites live `.env` keys) | obsolete |
| `scripts/create-west-nlb.sh` | Creates the West external NLB with `gcloud` (TCP 5060 health check, group, backend, two forwarding rules). | workstation with `gcloud` | writes (GCP resources) | one-off, obsolete |
| `scripts/cleanup_test_data.sql` | Sets Granite Telephony to `hybrid` and deletes every customer named `Test %` with its trunks, DIDs, credentials, rates and users. | PG primary (`services`) | destructive | one-off, obsolete |
| `scripts/kernel_tune.sh` | Writes `/etc/sysctl.d/99-voip.conf`, `/etc/security/limits.d/99-voip.conf` and a `disable-thp` unit, then applies them. | any VM host | writes (kernel and limits) | provisioning; applied state not verified |
| `scripts/homer_aliases.sh` | Adds IP aliases to the Homer 7 web app on `localhost:9080`. | local dev stack | writes (Homer 7 aliases) | obsolete for production |
| `scripts/load_fraud_prefixes.sh` | Sets `hrp:<prefix>` keys in the `voip-redis` container. | local dev or media VM | writes (Redis keys) | not referenced anywhere; likely obsolete |
| `scripts/run_all_tests.sh` | Runs `test_rcf.sh` then `test_rating.sh` against a running local stack. | local | writes (local DB) | stale |
| `scripts/test_rcf.sh` | `curl` create/update/delete of an RCF number, plus optional `sipp`. | local | writes (local DB) | stale |
| `scripts/test_rating.sh` | Inserts a test CDR with `docker exec voip-postgres psql`, rates it, reads the balance. | local | writes (local DB) | stale |
| `scripts/test_api_calling.sh` | `curl` against `/v1/calls`. | local | writes (local DB) | obsolete (API Calling retired 2026-09-23) |

### `scripts/backup/` (services VM, the PG primary)

| Path | What it does | Effect | Status |
|---|---|---|---|
| `scripts/backup/preflight.sh` | Checks PG settings, VM scopes, bucket write access, disk room, timers. | read-only, except one GCS probe object it removes | used |
| `scripts/backup/setup_pgbackrest.sh` | Installs `/etc/pgbackrest/pgbackrest.conf`, runs `ALTER SYSTEM` (archive settings, `max_slot_wal_keep_size=16GB`), creates the stanza. | writes; first run needs a PostgreSQL restart, which it prints and never performs | used (one-time setup) |
| `scripts/backup/pgbackrest.conf` | pgBackRest template; `__BACKUP_BUCKET__` is filled by the setup script. | config | used |
| `scripts/backup/backup.env.example` | Template for `/etc/revup/backup.env`. No secrets. | config | used |
| `scripts/backup/install_backup_timers.sh` | Copies the units, creates `/var/backups/revup`, enables the timers. | writes (systemd) | used |
| `scripts/backup/pg_dump_nightly.sh` | `pg_dump -Fc` + globals → `gs://<bucket>/pgdump/`; prunes local copies. | writes (GCS, local files) | used (timer) |
| `scripts/backup/cdr_archive_monthly.sh` | Exports the last two full months of `cdrs` to `gs://<bucket>/cdr-archive/`; skips months with a `_COMPLETE` marker. | writes (GCS) | used (timer) |
| `scripts/backup/slot_wal_guard.sh` | Pages when a replication slot retains more than 8 GiB or is invalidated. | read-only on the DB; pages | used (timer) |
| `scripts/backup/replication_guard.sh` | Pages when `east-db-standby` (10.142.0.87) is disconnected or lags more than 256 MB. | read-only on the DB; pages | used (timer) |
| `scripts/backup/asr_guard.sh` | Pages when 15-minute ASR is below 50% with at least 20 calls. Counts A legs only (`leg IS DISTINCT FROM 'B'`). | read-only on the DB; pages | used (timer) |
| `scripts/backup/test/test_paging_units.py` | Offline test of the `OnFailure` rule and the slot guard's exit codes. | read-only | used; **not in CI** (CI runs `pytest tests` only) |
| `scripts/backup/README.md` | Backup layers and the activation order. | doc | current, with stale "sandbox standby" wording |

### `scripts/db/`

| Path | What it does | Runs on | Effect | Status |
|---|---|---|---|---|
| `scripts/db/check_migrations.sql` | One row per migration 22..65: `applied` or `*** MISSING ***`. | PG primary | read-only | used (Gotcha 16) |
| `scripts/db/explain_cdr_activity_90d.sql` | `EXPLAIN ANALYZE` of the 90-day RCF activity query. It executes the SELECT. | PG primary | read-only, adds query load | one-off (`docs/runbooks/PR_COMPLETION_RUNBOOK_2026-10.md`) |
| `scripts/db/repro_cq_refresh_compressed.sh` | Reproduces the 2026-10-23 WAL storm in a throwaway TimescaleDB container and proves migration 55. | local Docker only | writes only inside its own container, which it removes | used as a manual test (not CI) |

### `scripts/fs-watchdog/` (every media VM, FS-1 and FS-2)

| Path | What it does | Effect | Status |
|---|---|---|---|
| `scripts/fs-watchdog/fs_watchdog.sh` | Checks the `voip-freeswitch` container is running and `fs_cli -x status` answers. Pages once after 2 failed ticks. | read-only; state in `/run/revup/fs-watchdog.state` | used (timer) |
| `scripts/fs-watchdog/install_fs_watchdog.sh` | Copies the units and the shared relay, enables the 60 s timer. | writes (systemd) | used |

### `scripts/homer/`

| Path | What it does | Runs on | Effect | Status |
|---|---|---|---|---|
| `scripts/homer/backfill_sip_number_index.sh` | Inserts the index rows for past days, newest first, in capped hourly statements. `--dry-run` prints the plan. | services VM | writes (ClickHouse); adds load | used (Gotcha 18) |
| `scripts/homer/test_sip_number_index_clickhouse.py` | Proves the index against a real ClickHouse 23.3. | local Docker only | destructive: drops and recreates `qryn` and `bench`; refuses a non-loopback URL | used as a manual test (not CI) |

### `scripts/monitoring/`

| Path | What it does | Runs on | Effect | Status |
|---|---|---|---|---|
| `scripts/monitoring/install_ops_agent.sh` | Installs the Google Cloud Ops Agent and restarts it. `--with-heplify-prom` also installs the config below. | any VM | writes (package, agent config) | used |
| `scripts/monitoring/ops-agent-config.services.yaml` | Adds a scrape of heplify-server on `127.0.0.1:9096`. | services VM | config | used |

### `scripts/services-tuning/` (the `services` VM only)

| Path | What it does | Effect | Status |
|---|---|---|---|
| `scripts/services-tuning/apply_pg_32gb.sh` | Writes `conf.d/90-revup-32gb.conf`. Refuses on any host not named `services`. Never restarts PostgreSQL; prints the command. | writes (PG config, takes effect at the next restart) | used (`docs/SERVICES_VM_32GB_TUNING.md`) |
| `scripts/services-tuning/show_pg_tuning.sh` | Prints the live value and source of each tuned setting. | read-only | used |

### `scripts/vmalert-pager/` (services VM)

| Path | What it does | Effect | Status |
|---|---|---|---|
| `scripts/vmalert-pager/vmalert_pager.sh` | Polls `http://127.0.0.1:8880/api/v1/alerts`. Pages each new `firing` alert once; never pages `pending`. | read-only; state in `/run/revup/vmalert-pager.state` | used (timer) |
| `scripts/vmalert-pager/install_vmalert_pager.sh` | Copies the units and the shared relay, enables the 60 s timer. | writes (systemd) | used |
| `scripts/vmalert-pager/test/run_tests.sh` | Unit tests in `--dry-run` mode against the three `fixture_*.json` files. | read-only, local | used (**CI step**, `.github/workflows/ci.yml`) |

## Systemd units

The unit files in the repo are the source of the schedule. Installers copy them to `/etc/systemd/system`.

| Timer | Schedule | Runs | VM |
|---|---|---|---|
| `revup-pgdump.timer` | daily 07:17 UTC | `pg_dump_nightly.sh` | services |
| `revup-pgbackrest-full.timer` | Sunday 05:45 UTC | `pgbackrest --type=full backup` | services |
| `revup-pgbackrest-diff.timer` | Monday–Saturday 05:45 UTC | `pgbackrest --type=diff backup` | services |
| `revup-cdr-archive.timer` | 1st of the month 06:30 UTC | `cdr_archive_monthly.sh` | services |
| `revup-slot-wal-guard.timer` | every 15 min | `slot_wal_guard.sh` | services |
| `revup-replication-guard.timer` | every 5 min | `replication_guard.sh` | services |
| `revup-asr-guard.timer` | every 10 min | `asr_guard.sh` | services |
| `revup-fs-watchdog.timer` | every 60 s, 90 s after boot | `fs_watchdog.sh` | every media VM |
| `revup-vmalert-pager.timer` | every 60 s, 120 s after boot | `vmalert_pager.sh` | services |

- The pgBackRest timers are enabled only once the `main` stanza exists.
- `revup-alert@.service` is a template, not a timer. A failed unit starts it, and it writes `unit-failed unit=<name>` with the `revup-alert` tag.
- Optional per-host settings: `/etc/revup/backup.env`, `/etc/revup/fs-watchdog.env`, `/etc/revup/vmalert-pager.env`.
- Whether each timer is enabled on each VM is live state. Check with `systemctl list-timers 'revup-*'`.

## Obsolete and dangerous scripts

Each entry says what breaks, why, and the rule.

Since 2026-12-22 each of the ten scripts below opens with a comment block (`OBSOLETE ... DO NOT RUN`, or `NOT VERIFIED FOR THE GCP FLEET` for `kernel_tune.sh`) that gives the reason and what to use instead. The blocks are comments only; no script logic changed. Keep the block and this section in step.

### `scripts/apply-zone-env.sh`: never run on a live VM

- **What breaks:** it overwrites live `.env` keys with values from the 2026-07 West bring-up.
  - `SBC_PROXY_IP=10.138.0.100` and `SBC_PROXY_IP_FAILOVER=10.138.0.101`. Production now uses the signaling VIP `10.138.0.250` with SBC-1 `10.138.0.100` as failover.
  - `DB_HOST=10.142.0.103` (East primary). West now reads its local replica `west-db` `10.138.0.2`.
  - Its comment names the West replica as `10.138.0.103`, which matches no VM.
  - It sets none of `SBC_SIGNALING_VIP`, `SBC_PEER_INTERNAL_IP`, `FREESWITCH_IP_2`, `FS_ZONE`, `FS_NODE_ID`.
  - Its header tells you to recreate Kamailio with `docker-compose.sbc.yml` alone, which drops the STIR key overlay (Gotcha 15).
- **Why it exists:** `infra/WEST_ZONE_BUILDOUT.md` used it for the first West deploy.
- **Rule:** treat it as a historical record. For current values use `docs/agents/ENVIRONMENT.md` and `docs/agents/GCP.md`.

### `scripts/create-west-nlb.sh`: one-off, superseded

- **What breaks:** it creates GCP resources in a project shared with other teams. Its TCP 5060 health check is not what West uses now (HTTP 8080 `/healthz`, `west-sbc-healthz-hc`), and it knows nothing about failover backends.
- **Rule:** agents never run `gcloud`. Do not use it as a template for a new zone; use `infra/OPENTOFU_PLAN.md`.

### `scripts/cleanup_test_data.sql`: destructive, one-shot

- **What breaks:** it deletes every customer whose name starts with `Test ` and all their numbers, trunks, credentials and users, in one transaction on the production primary.
- **Why it exists:** a single clean-up before go-live. Nothing in the repo refers to it.
- **Rule:** do not run it. A customer legitimately named "Test ..." would be deleted.

### `scripts/homer_aliases.sh`: wrong system for production

- **What breaks:** nothing in production, because it has nothing to talk to. It targets the Homer 7 web app (`voip-homer-webapp`, port 9080), which exists only in the local `docker-compose.yml`. Production capture is heplify-server + qryn + ClickHouse.
- It also hard-codes the Homer 7 default login and one East IP.
- **Rule:** production node names come from `docker/homer/scripts/ip-alias.lua`. Edit that file instead.

### `scripts/load_fraud_prefixes.sh`: unreferenced

- **What breaks:** nothing known. It writes `hrp:*` keys that only `docker/freeswitch/scripts/lib/redis_client.lua` and `docker/redis/scripts/prefix_check.lua` read.
- **Why it is doubtful:** the RCF router no longer uses Redis, and no runbook, compose file or guide calls this script.
- **Rule:** do not rely on these prefixes being loaded anywhere. Ask the owner before reviving it.

### `scripts/test_rcf.sh`, `scripts/test_rating.sh`, `scripts/run_all_tests.sh`, `scripts/test_api_calling.sh`: stale

- **What breaks:** they send no `Authorization` header, and the endpoints they call now require a signed-in admin or writer (`docker/api/src/routers/rcf.py`, `docker/api/src/routers/customers.py`). Per the code they would get 401. Not run to confirm.
- `test_api_calling.sh` also targets `/v1/calls`, which is unmounted unless `API_CALLING_ENABLED=true`.
- **Rule:** the real test suite is `tests/` and `tests/lua/` (see `docs/agents/TESTING.md`). Do not add to these scripts.

### `scripts/kernel_tune.sh`: provisioning, effect unverified

- **What it changes:** sysctl, file and process limits, and transparent huge pages, on the VM host. It recommends a reboot.
- **Doubts:** its header says "VCenter VM host", which predates GCP. Whether each production VM has it applied cannot be read from the repo.
- **Rule:** do not hand it to the owner as part of a routine deploy. Re-applying it on a live media or SBC VM changes network buffers under live calls.

### Stale wording inside current scripts

These scripts are in use; only their comments are out of date.

| File | Stale text | Current fact |
|---|---|---|
| `scripts/monitoring/install_ops_agent.sh:3` | "all 4 production VMs" | 16 production VMs (`docs/agents/GCP.md`) |
| `scripts/backup/slot_wal_guard.sh` page text (the two `logger -p user.err` lines) | "Check the sandbox standby, or drop the slot" and "see infra/replica/README.md" | The header comment and `scripts/backup/README.md` were corrected 2026-12-22 to today's slots (`east_standby`, `west_standby`, `central_standby`). The page text is program output and still has the old wording; changing it is a code change (the alert extractors in `infra/monitoring/test_revup_alert_extractors.py` must keep matching). |
| same page text | suggests `pg_drop_replication_slot(...)` | Dropping `west_standby` or `central_standby` leaves that zone routing from a replica that gets no more changes until it is re-cloned; dropping `east_standby` removes the failover target. Never drop a slot from the alert text alone; the owner decides. |
| `scripts/backup/systemd/revup-asr-guard.*`, `install_backup_timers.sh:15` | "inbound ASR watchdog" | It counts every A-leg call, not only inbound (`scripts/backup/asr_guard.sh` header). |
