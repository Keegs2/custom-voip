# Critical gotchas

Mistakes that have already caused outages or lost time on this platform. Other files cite these by number ("Gotcha 15"), so the numbers never change. Add new ones at the end.

## Start here

Read the rows for the area you are about to touch.

| Area | Gotchas |
|---|---|
| FreeSWITCH container and config | 1, 2, 6, 7, 8, 9, 10, 13, 14, 17 |
| Kamailio | 5, 15 |
| API and database | 3, 11, 12, 16 |
| UI | 4 |
| Homer / ClickHouse | 18 |
| Deploying | 13, 14, 15, 16, 18, 19 |
| STIR/SHAKEN signing | 15, 19 |

## The list

| # | What breaks | The rule |
|---|---|---|
| 1 | FreeSWITCH health check fails, Docker restarts it, orphaned processes hold the ports. | `fs_cli` in a health check needs `-p $ESL_PASSWORD`. |
| 2 | After a restart with host networking, the old FreeSWITCH process still holds the ports. | Run `sudo killall -9 freeswitch` before starting it again. |
| 3 | asyncpg errors under PgBouncer. | Use `statement_cache_size=0`. PgBouncer in transaction mode cannot keep prepared statements. |
| 4 | React error #310. | Every React hook sits above every early `return null`, in every component. See `docker/ui/CLAUDE.md` §13. |
| 5 | SIP headers stay corrupted in `route[TO_CARRIER]`. | `subst()` cannot fix them there. Use `remove_hf` and `append_hf`. |
| 6 | FreeSWITCH aborts at start with a CRIT error. | When the API is unreachable `xml_curl` falls back to local XML. A module with no local config aborts. `mod_local_stream` is disabled for this reason. |
| 7 | SDP carries Docker-internal IPs. | Never start FreeSWITCH with `-nonat`. It turns off `ext-rtp-ip` and `ext-sip-ip`. |
| 8 | Outbound Via and Contact carry the wrong address. | Two sofia profiles are required: internal (5080) receives, external (5090) sends. Only the external profile applies `ext-sip-ip` to outbound requests. |
| 9 | SDP gets a private IP. | Both sofia profiles need `local-network-acl=loopback.auto`, or Kamailio's `172.28.0.1` is treated as local. |
| 10 | `require("redis")` fails in `mod_lua`. | `mod_lua` adds the script directory as a package searcher. Scripts prepend explicit luarocks paths and load local modules with `loadfile()`. |
| 11 | FreeSWITCH retries CDR posts in a storm. | `/v1/cdrs/ingest` always returns 200. Handle errors inside it. |
| 12 | CDR inserts fail under PgBouncer. | Every CDR INSERT parameter has an explicit `::type` cast. |
| 13 | A rebuilt FreeSWITCH node runs a different version from the fleet. | The build is pinned and patched: `docker/freeswitch/Dockerfile` fetches FreeSWITCH `0a54a48` and its libraries at exact SHAs, then applies `docker/freeswitch/patches/0001-rcf-rtp-quality-v1.patch`. Never clone upstream HEAD. A rebuild takes about 5 minutes per node; when only the sidecar changed, rebuild `ops-agent` only. To upgrade: bump the ARGs, rebuild one FS-2, test, roll. |
| 14 | `up -d` on a media VM recreates FreeSWITCH and drops calls. | Lua scripts and conf are bind-mounted: `git pull` alone takes effect on the next call. A full media restart is `sudo docker compose -f docker-compose.media.yml down; sudo killall -9 freeswitch; sudo docker compose -f docker-compose.media.yml up -d`. For a sidecar use `up -d --no-deps <service>`. |
| 15 | Calls leave unsigned after a Kamailio rebuild (the 2026-10-15 to 10-23 STIR outage). | Rebuild with the same compose files the container was created with, so the STIR key overlay is included: `F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' \| sed 's/,/ -f /g') && sudo docker compose -f $F up -d --build kamailio`. Then gate with `sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg`. Without the sleep the check races the entrypoint's rendering and reports a false parse error at line 380. Standby SBC first; each primary rebuild is one 10 to 12 second load-balancer flip. |
| 16 | A migration is missing, or re-applying an old one silently reverts a newer view or function. | Migrations are applied by hand after the first initdb. Before any deploy run `sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql`. Details and the re-apply hazards are below. |
| 17 | Dashboards miss a node. | FS-1 VMs report `freeswitch_node` as `<zone>-fs-1` (`FS_NODE_ID` in `.env`; `east-fs-1` on `fs-media-v2`), FS-2 as `<zone>-fs-2`. Dashboards match old and new names. Carrier B-leg CDR rows still say `<zone>-fs` (known follow-up). |
| 18 | SIP capture stops (ClickHouse insert errors, Code 60). | The Homer number index is ClickHouse DDL applied by hand. On rollback, drop the materialized view first, alone, and verify it is gone before dropping its target table. Details are below. |
| 19 | The STIR certificate endpoint, or the whole services stack, is deleted by one flag. | **Never pass `--remove-orphans` to any `docker compose` command on any VM.** Details are below. |

## Gotcha 19 in detail: `--remove-orphans`

This is the one Docker flag that is never used on this platform.

| Where | Command shape | What it destroys |
|---|---|---|
| Services VM | `docker compose -f docker-compose.services.yml up -d --remove-orphans` | The `x5u` Caddy container. That container serves our public STIR/SHAKEN certificate. Without it other carriers cannot fetch the certificate, and every call we sign fails verification on their side. |
| Services VM | `docker compose -f docker-compose.x5u.yml up -d --remove-orphans` | The entire services stack: API, portal, Homer, metrics. |
| Any VM | any `up --remove-orphans` that names only some of the compose files running there | Every container of the project that is not defined in the files you named. On an SBC that can be the sidecars (`vmagent`, `node-exporter`, `carrier-monitor`). |

Why it happens:

- `docker-compose.x5u.yml` and `docker-compose.services.yml` are separate files that share one Compose project (the directory name). Each sees the other's containers as "orphans".
- Compose prints an orphan warning on every `up`. The warning is harmless. Ignore it.
- `--remove-orphans` turns that warning into a deletion.
- Reproduced on 2026-12-22 with throwaway containers: each file's `up --remove-orphans` removed the other file's containers, in both directions.

Related: never run `docker compose down -v` or `docker volume rm` against the x5u volumes. They hold the Let's Encrypt certificate, and re-issuing it repeatedly hits rate limits.

The second way to stop signing is Gotcha 15: recreating Kamailio without its key overlay. Exact safe commands are in `docs/agents/DEPLOY.md`.

## Gotcha 16 in detail: migrations

- Files are in `docker/postgres/init/`. Init scripts only run on the first `initdb`; everything after is applied on the East primary by the owner and replicates to all zones.
- `scripts/db/check_migrations.sql` reports migrations 22, 23 and 37 to 66. It has no check for 24 to 36.
- 63, 64 and 65 touch no view and can be re-run in any order after 62. Apply them 63, 64, 65 at low traffic. They use short `lock_timeout`s: re-run on a timeout.
- 66 (customer account numbers) must be applied before the API build that selects its columns. It touches no view and can be re-run at any time; same short `lock_timeout`.
- Never re-run 43. It is a one-shot data backfill.
- 40, 44, 45, 52, 53 and 62 each replace the `carrier_trunk_health` view. Since 45, every older file's view statement fails with "cannot drop columns from view" and the newer view stays. The trap is 53: its view has exactly 62's columns, so re-applying 53 succeeds and silently drops 62's Verizon arms. After re-applying any of 40 to 53, re-apply 53 and then 62 last. `check_migrations` reports `62_verizon_trunks` as missing until 62 is re-run.
- Re-applying 50 reverts `cdr_refresh_call_quality()` to the body that caused the 2026-10-23 disk-full outage. Re-apply 55 after it. `check_migrations` flags this.

More in `docs/agents/DATABASE.md` and `docker/postgres/CLAUDE.md`.

## Gotcha 18 in detail: the Homer number index

- Files are `docker/homer/clickhouse/*.sql`, applied by hand with `clickhouse-client --multiquery`. There is no migrator.
- Order to apply:
  1. Write `docker/homer/clickhouse-users.xml` in place inside the container: `docker exec -i voip-clickhouse sh -c 'cat > /etc/clickhouse-server/users.d/custom-users.xml'`. The single-file bind mount keeps the old inode after `git pull`, and ClickHouse hot-reloads the file.
  2. Verify `materialized_views_ignore_errors` reads 1. Never restart ClickHouse for it: SIP capture pauses 10 to 60 seconds and nothing buffers it.
  3. Apply the DDL file: tables, then the materialized view.
  4. Run `scripts/homer/backfill_sip_number_index.sh`. Never during SBC flips.
- Rollback: drop the view `sip_number_index_mv` first, alone, and verify it is gone. Dropping `qryn.sip_number_index` while the view exists makes every qryn insert fail and stops SIP capture. The ignore-errors setting does not cover a missing target table.
- The same failure follows a qryn upgrade that renames `samples_v3.string`. Check the columns before any qryn image change.
- Edits to the view must stay total and bounded: no throwing functions, no RE2 `{m,n}`.

More in `docker/homer/CLAUDE.md`, section "Number index".
