# Deploying to production

How a merged change reaches the production VMs, what each kind of change interrupts, and how to check and undo it.

## Start here

**What it is**

- There is no pipeline. A change is merged to `RCF-V1` on GitHub, then the **owner** pulls it on each VM at `/opt/revup` and rebuilds or restarts what changed.
- CI only verifies pull requests. It never deploys.
- **There is no staging and no lab.** The owner validates on the real VMs in a maintenance window.
- Agents do not deploy. An agent's deliverable is the merged code plus a runbook of paste-ready commands.
- Each VM role has one compose file. A VM runs only its role's file.

**Key files**

| Path | What it is |
|---|---|
| `docker-compose.sbc.yml` | SBC VMs: `kamailio`, `carrier-monitor`, `vmagent`, `node-exporter`. |
| `docker-compose.stir-key.yml` | STIR signing-key overlay. Untracked, present on each SBC. Must be on every Kamailio recreate. |
| `docker-compose.stir-cafile.yml` | STIR verify trust-bundle overlay for Kamailio. |
| `docker-compose.media.yml` | Media VMs: `freeswitch`, `redis`, `ops-agent`, `vm-forwarder`, `vmagent`, `node-exporter`. |
| `docker-compose.services.yml` | `services` VM: `api`, `ui`, `tts`, `cdr-exporter` (profile `cdr-export`), `ops-agent`, Homer stack, metrics stack. |
| `docker-compose.x5u.yml` | STIR certificate endpoint (Caddy) on `services`. Separate file, same compose project. |
| `docker-compose.db.yml` | `west-db`, `central-db`: metrics sidecars only. PostgreSQL runs on the host. |
| `docker-compose.yml` | Local development only. Never run it on a production VM. |
| `scripts/db/check_migrations.sql` | Read-only report of which migrations (22..65) are applied. |
| `docs/runbooks/MAINTENANCE_2026-11-03.md` | The most recent full-fleet window. Use it as the template for a new runbook. |

**Commands**

The four everyday ones. All run on the VM named, as one line. The full table is [What changed → what to run](#what-changed--what-to-run).

- Pull (any VM): `cd /opt/revup && sudo git pull`
- API (on `services`): `cd /opt/revup && sudo docker compose -f docker-compose.services.yml up -d --build --no-deps api`
- Kamailio (on an SBC): `cd /opt/revup && F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' | sed 's/,/ -f /g') && sudo docker compose -f $F up -d --build kamailio`
- Kamailio config gate (after the rebuild): `sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg`

**Rules**

- **Do not push or merge until the owner has confirmed.** Tests first ([TESTING.md](TESTING.md)).
- **Never copy files to a VM** (`gcloud scp` or any other transfer). Code reaches a VM only through `git pull`.
- **Every command is one line.** Backslash continuations break when pasted.
- **Every VM command needs `sudo`.** Docker runs as root.
- **Guard anything that changes state with the hostname**: `hostname | grep -q '^west-fs-2$' && ...`. A paste on the wrong VM then does nothing.
- **Never recreate Kamailio with `-f docker-compose.sbc.yml` alone.** It drops the STIR key and calls go out unsigned (Gotcha 15).
- **Never run `docker compose up -d` on a media VM without `--no-deps <service>`** unless you mean to recreate FreeSWITCH. That drops the node's calls (Gotcha 14).
- **Never add `--remove-orphans`** to any command. On `services` it deletes the whole stack; on an SBC it removes the sidecars.
- **Standby first:** SBC-2 before SBC-1, FS-2 before FS-1, one zone at a time.
- **Flag anything that drops live calls.** Restarts are fine in a window. During the day they need the owner's explicit decision.
- **Secrets go into `.env` or `/opt/revup/secrets/` by the owner's hand**, never into a command an agent writes with the value in it.

**Read next**

- Which VMs exist → [GCP.md](GCP.md)
- What a variable does before changing `.env` → [ENVIRONMENT.md](ENVIRONMENT.md)
- The numbered deploy gotchas (1, 2, 13, 14, 15, 16, 18) → [GOTCHAS.md](GOTCHAS.md)
- Migrations in detail → [DATABASE.md](DATABASE.md)
- Checking dashboards and alerts after a deploy → [OBSERVABILITY.md](OBSERVABILITY.md)
- Writing a window runbook → [Writing a runbook](#writing-a-runbook)

---

## The deploy model

1. The change is merged into `RCF-V1` (merge commit, CI green).
2. The owner connects to a VM (SSH through IAP).
3. `cd /opt/revup && sudo git pull`.
4. The owner runs the rebuild or restart for what changed (table below).
5. The owner runs the gate for that component, then moves to the next VM.

For a window, pin the commit so every VM ends on the same one even if the branch moves:

`cd /opt/revup && sudo git fetch -q origin && sudo git merge --ff-only <TARGET_SHA> && test "$(sudo git rev-parse HEAD)" = <TARGET_SHA> && git log --oneline -1`

Record each VM's commit before the pull (`sudo git -C /opt/revup rev-parse HEAD`). That is its rollback target.

What `git pull` alone changes:

| Mounted from the repo (pull is enough, or pull plus a reload) | Baked into an image (needs a rebuild) |
|---|---|
| `docker/freeswitch/scripts/` (Lua) | `docker/kamailio/entrypoint.sh` and the Kamailio modules |
| `docker/freeswitch/conf/` (XML) | FreeSWITCH itself and `docker/freeswitch/patches/` |
| `docker/kamailio/kamailio.cfg`, `dispatcher.list` (templates, rendered at container start) | `docker/api/` |
| `docker/vmagent/scrape-*.yml`, `docker/vmalert/rules/`, `docker/blackbox/blackbox.yml` | `docker/ui/` |
| `docker/homer/scripts/`, `docker/homer/grafana/`, `docker/homer/clickhouse-users.xml` | `docker/carrier-monitor/`, `docker/vm-forwarder/`, `docker/tts/`, `docker/redis/` |
| `infra/stir/Caddyfile` and the public certificate chain | |

## What changed → what to run

`<F>` means the compose file list read from the running Kamailio container (the Kamailio row shows how).

| What changed | VMs | Command (after the pull, in `/opt/revup`) | What it interrupts |
|---|---|---|---|
| Lua in `docker/freeswitch/scripts/` | all 6 media | none | Nothing. The next call uses the new script. |
| FreeSWITCH XML in `docker/freeswitch/conf/` | all 6 media | `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "reloadxml"'` and, for a module's config, `reload <module>` | Nothing for `reloadxml`. A sofia profile restart (profile or codec params) drops that profile's calls. See `docker/freeswitch/conf/CLAUDE.md`. |
| FreeSWITCH image (`docker/freeswitch/Dockerfile`, `patches/`) or the `freeswitch` service in `docker-compose.media.yml` (env, mounts) | each media VM, FS-2 first | Build: `sudo docker compose -f docker-compose.media.yml build freeswitch` (about 5 min). Then recreate: `sudo docker compose -f docker-compose.media.yml up -d freeswitch`. If ports stay held: `sudo killall -9 freeswitch`, then repeat. | **Drops every call on that node.** Drain the node first ([Drain](#maintenance-drain)). |
| Full media restart | one media VM | `sudo docker compose -f docker-compose.media.yml down; sudo killall -9 freeswitch; sudo docker compose -f docker-compose.media.yml up -d` | **Drops every call on that node**, and restarts Redis and the sidecars. |
| A media-VM variable in `.env` read by FreeSWITCH | that media VM | same as the image row (recreate `freeswitch`) | **Drops every call on that node.** |
| `docker/carrier-monitor/` on a media VM | all 6 media | `sudo docker compose -f docker-compose.media.yml up -d --build --no-deps ops-agent` | Nothing on the call path. |
| `docker/vm-forwarder/` | all 6 media | `sudo docker compose -f docker-compose.media.yml up -d --build --no-deps vm-forwarder` | Nothing on the call path. |
| `docker/kamailio/` (cfg, `dispatcher.list`, `entrypoint.sh`, Dockerfile) or an SBC `.env` variable | each SBC, standby first | `F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' \| sed 's/,/ -f /g') && echo "$F" \| grep -q 'docker-compose.stir-key.yml' && sudo docker compose -f $F up -d --build kamailio` then the gate `sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg` | Standby: nothing. Primary: one flip of about 10 to 12 s per restart. Call setups in flight during a flip are lost; established calls are designed to survive. |
| `docker/carrier-monitor/` on an SBC | all 6 SBCs | `F=$(...same as above...) && sudo docker compose -f $F up -d --build --no-deps carrier-monitor` | Nothing on the call path. |
| `docker/api/` | `services` | `sudo docker compose -f docker-compose.services.yml up -d --build --no-deps api` | API down a few seconds. FreeSWITCH CDR posts retry. Portal and provisioning calls fail briefly. |
| CDR exporter (same image as the API) | `services` | `sudo docker compose -f docker-compose.services.yml --profile cdr-export up -d --no-deps --force-recreate cdr-exporter` | Export pauses. Unexported CDRs go out on the next run. |
| `docker/ui/` | `services` | `sudo docker compose -f docker-compose.services.yml up -d --build --no-deps ui` | Portal down a few seconds. |
| `docker/tts/` | `services` | `sudo docker compose -f docker-compose.services.yml up -d --build --no-deps tts` | IVR prompt rendering only. Not on the call path. |
| A services variable in `.env` read by the API | `services` | `sudo docker compose -f docker-compose.services.yml up -d --no-deps api` | Same as the API row. |
| Migration `docker/postgres/init/NN_*.sql` | `services` (the primary) | Check: `sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql`. Apply: `sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/NN_name.sql` | Depends on the locks the file takes. Apply at low traffic and never during an SBC flip. It replicates to every zone. |
| ClickHouse DDL `docker/homer/clickhouse/*.sql` | `services` | `sudo docker exec -i voip-clickhouse clickhouse-client --multiquery < /opt/revup/docker/homer/clickhouse/<file>.sql` | Nothing if the order in Gotcha 18 is followed. A wrong rollback order stops SIP capture. |
| `docker/homer/clickhouse-users.xml` | `services` | Write it in place: `sudo docker exec -i voip-clickhouse sh -c 'cat > /etc/clickhouse-server/users.d/custom-users.xml' < /opt/revup/docker/homer/clickhouse-users.xml` | Nothing. **Never restart ClickHouse for it**: SIP capture pauses 10 to 60 s and nothing buffers it. |
| `docker/homer/scripts/ip-alias.lua` | `services` | `sudo docker compose -f docker-compose.services.yml restart heplify-server` | SIP capture pauses for the restart. Calls are not affected. |
| `docker/vmalert/rules/` | `services` | `sudo docker compose -f docker-compose.services.yml restart vmalert` | Rule evaluation pauses a few seconds. |
| `docker/vmagent/scrape-*.yml` | every VM of that role | `sudo docker compose -f <role file> up -d --no-deps --force-recreate vmagent` (on an SBC use `-f $F`) | A short metrics gap. The agent buffers to disk. |
| `infra/stir/Caddyfile` or a new certificate chain | `services` | `sudo docker compose -f docker-compose.x5u.yml up -d` | The certificate endpoint, briefly. |
| Metrics sidecars on a replica VM | `west-db`, `central-db` | `sudo docker compose -f docker-compose.db.yml up -d --no-deps` | Nothing. PostgreSQL is not in Docker. |
| Verizon gateway stack `infra/vz-ipsec/` | the 6 gateways | `sudo infra/vz-ipsec/install.sh` (no Docker on these VMs) | Dark today. See `docs/runbooks/VERIZON_GATEWAY_RUNBOOK.md`. |
| Anything in GCP, or `infra/*.tf` | none | The owner runs `tofu` or `gcloud` from a workstation. | See [GCP.md](GCP.md). |

Notes on the table:

- **Kamailio pull and rebuild go in one line.** `entrypoint.sh` is baked into the image while the config template is mounted. A restart between the pull and the rebuild renders the new template with the old entrypoint. The window runbooks chain `git merge --ff-only` and `up -d --build kamailio` with `&&`.
- **The `sleep 20` in the Kamailio gate is required.** Without it the check races the entrypoint's rendering and reports a false parse error at `line 380` (Gotcha 15).
- **Why vmagent is recreated, not signalled.** The scrape file is a single-file bind mount. `git pull` replaces the file, and the container keeps the old one, so a `HUP` can re-read the old copy. The 2026-11-03 runbook tried `sudo docker kill -s HUP voip-vmagent` first and fell back to the recreate.
- **`cdr-exporter` is behind a compose profile.** A plain `up -d` never starts or updates it. It shares the `voip-api:latest` image, so rebuild `api` first, then recreate the exporter.
- **`ui` depends on `api`** in the compose file. Without `--no-deps`, `up -d ui` can recreate the API too.

## The x5u compose trap

- `docker-compose.x5u.yml` and `docker-compose.services.yml` share one compose project (the directory name).
- Running the x5u file prints a warning that the services containers are "orphans". The warning is harmless.
- **`--remove-orphans` on that command deletes the API, UI, Homer and metrics containers.**
- The same trap exists on SBCs: an `up --remove-orphans` scoped to the overlays removes `vmagent`, `node-exporter` and `carrier-monitor` (`docker-compose.stir-cafile.yml` header).

## Rollout order

1. **Database first.** Apply additive migrations on the primary, then confirm all replicas are streaming before any zone gets code that needs the new schema.
2. **API next**, when it depends on the migration.
3. **SBCs, one zone at a time, standby first.** In the 2026-09-23 and 2026-11-03 windows the order was West, Central, East. East is last because it holds the primary.
4. **Media VMs after the SBCs** when the Lua depends on SBC behaviour. FS-2 before FS-1 in each zone.
5. **Never work on two zones at once.** Carriers spread calls over all three VIPs; the other two zones must be serving.
6. **Never rebuild an SBC while its zone has a FreeSWITCH drained or down.**

Per-zone SBC sequence:

1. Rebuild the standby (SBC-2). It carries no traffic. Run the gates.
2. Drain the primary. Traffic moves to the rebuilt standby in about 10 to 12 s.
3. Place test calls through the standby.
4. Rebuild the primary while it is drained. It fails back automatically when its health check passes.
5. Verify the zone before starting the next one.

## Maintenance drain

| Action | Command (on the SBC) | Effect |
|---|---|---|
| Drain an SBC | `sudo docker exec voip-kamailio kamcmd htable.seti maint drain 1` | `/healthz` answers `503 DRAINING maint=1`. Both load balancers move to the peer in about 10 to 12 s. |
| Restore an SBC | `sudo docker exec voip-kamailio kamcmd htable.delete maint drain` | Traffic returns in about 10 to 12 s. |
| Check | `curl -s -m2 http://127.0.0.1:8080/healthz` | `OK fs_up=1` or `DRAINING maint=1`. |
| Drain a FreeSWITCH | `sudo docker exec voip-kamailio kamcmd dispatcher.set_state d 1 sip:<fs-ip>:5080` on **both** SBCs of the zone | New calls go to the other FS. Calls already on the node continue. |
| Restore a FreeSWITCH | same with state `a` | |

- The SBC drain flag expires by itself after 1 hour and is cleared by a Kamailio restart (`docker/kamailio/kamailio.cfg`, `maint` htable, `autoexpire=3600`).
- **A FreeSWITCH drain has no timeout.** It stays until restored.
- "Zone dark" means both SBCs of a zone drained. It is done from the CRAG Maintenance tool, which asks for a typed zone name.
- A drain pages "SBC primary UNHEALTHY (zone on standby)". Acknowledge it.
- Design and failure modes: `docker/kamailio/CLAUDE.md` §8.11, `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md`, `docs/FS_MEDIA_HA_RUNBOOK.md`.

## Verify after a deploy

| Check | Where | Command or place | Expect |
|---|---|---|---|
| Commit | each VM | `sudo git -C /opt/revup rev-parse HEAD` | the target commit |
| Kamailio config | SBC | `sleep 20; sudo docker exec voip-kamailio kamailio -c -f /etc/kamailio/kamailio.cfg` | `config file ok, exiting...` |
| STIR overlay still attached | SBC | `sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'` | the list includes `docker-compose.stir-key.yml` |
| SBC health | SBC | `curl -s -m2 http://127.0.0.1:8080/healthz` | `OK fs_up=1` |
| Dispatcher | SBC | `sudo docker exec voip-kamailio kamcmd dispatcher.list \| grep -E 'SETID\|URI\|FLAGS'` | group 1 (both FS) and group 10 (peer) `AP` |
| FreeSWITCH not restarted (Lua-only deploy) | media | `sudo docker ps --filter name=voip-freeswitch --format '{{.Status}}'` | uptime not reset |
| FreeSWITCH profiles | media | `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "sofia status"'` | `internal` and `external` `RUNNING` |
| Lua errors | media | `sudo docker logs --since 10m voip-freeswitch 2>&1 \| grep -iE "lua.*(error\|fail)\|term_trunks failed\|db_client" \| tail -20` | nothing new |
| API | `services` | `curl -s http://127.0.0.1:8088/health` | contains `"database":"ok"` |
| Migrations | `services` | `sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql` | every row `applied` |
| Replication | `services` | `sudo -u postgres psql -d voip -Atc "SELECT application_name, state, replay_lag FROM pg_stat_replication ORDER BY 1"` | 3 rows, `streaming` |

Then place a test call per zone (numbers are in [TESTING.md](TESTING.md)) and read the CDR. All on `services`:

| What it proves | Query on `cdrs` (add `WHERE start_time > now() - interval '15 minutes' AND leg IS DISTINCT FROM 'B'`) | Expect |
|---|---|---|
| Which zone and node took the call | `freeswitch_node` | the zone under test. Carriers pick the zone, so repeat the call until one lands there. |
| Calls still complete | `count(*)`, `count(answer_time)` per `freeswitch_node` | the same rate as before the deploy |
| STIR signing survived an SBC recreate | `stir_eff_actual`, grouped | the same shares as before. A rise in `unsigned` or `base-only` means the key overlay was dropped. |
| Normal teardown | `hangup_cause` | `NORMAL_CLEARING` on the test call |
| Carrier path | `carrier_used` | the expected carrier |

- Whether the table-driven carrier list ran is `term_trunks_source=db` (not `fallback`). It is in FreeSWITCH's on-disk JSON CDRs under `/var/log/freeswitch/json_cdr`, not in the `cdrs` table.
- Carrier trunk state: `SELECT duid, status, trunk_enabled FROM carrier_trunk_health ORDER BY 1`.
- Dashboards: Grafana NOC Home and Traffic Status (active SBC and FS per zone, answer rate). See [OBSERVABILITY.md](OBSERVABILITY.md).
- Homer: no burst of 481 or 408 on BYE after an SBC change.
- On a former-active SBC, `kamcmd dlg.stats_active` stays high for up to 2 hours after a flip. **Never clear those dialogs** with `dlg.end_dlg`: it sends BYEs to live calls.

## Rollback

Roll back per component, to the commit recorded before the pull.

| Component | How | Notes |
|---|---|---|
| Lua, FreeSWITCH conf | `cd /opt/revup && sudo git checkout <PRE_SHA>` on the media VM | Takes effect on the next call. |
| Kamailio | `cd /opt/revup && sudo git checkout <PRE_SHA> && F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' \| sed 's/,/ -f /g') && echo "$F" \| grep -q 'docker-compose.stir-key.yml' && sudo docker compose -f $F up -d --build kamailio` | Then the config gate. A primary rebuild is one flip; do it drained. |
| API, UI | `cd /opt/revup && sudo git checkout <PRE_SHA> && sudo docker compose -f docker-compose.services.yml up -d --build --no-deps api` (and `ui`) | Recreate `cdr-exporter` afterwards if it runs. |
| Migration | Usually none. Write migrations additive so old code ignores them. | A migration that rewrites data needs its own saved copy and restore line in the runbook. Never re-run 43. Re-apply order: Gotcha 16. |
| ClickHouse number index | Drop the view first, alone, and verify it is gone. Then the tables. | Gotcha 18. |
| SBC active/standby itself | `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` §5 | Owner runs `gcloud`. |
| Database | `docs/runbooks/DB_FAILOVER_RUNBOOK.md`, `docs/runbooks/DB_RESTORE_RUNBOOK.md` | |

- A VM left on `git checkout <sha>` is in detached HEAD. Return with `sudo git checkout RCF-V1` and the same rebuild.
- Revert the pull request on GitHub as well, or the next pull brings the change back.
- **Do not use the "Rollback" block at the end of `GCP_DEPLOYMENT_PLAN.md`.** It is a 2026-04 record that would replace the production stack.

## Writing a runbook

Every deploy an agent prepares ends as a runbook in `docs/runbooks/`. Follow `docs/runbooks/MAINTENANCE_2026-11-03.md`.

1. State the target commit and what each pull request changes on which role.
2. State what does **not** change (for example "FreeSWITCH is not restarted") and how that was checked.
3. List the expected customer impact: number of flips, seconds of API downtime.
4. Prechecks that change nothing: commit, clean tree, compose file list, baseline CDR counts.
5. Steps per VM, in order. Each is one hostname-guarded line with its expected output.
6. A stop condition after each phase.
7. A rollback per phase.
8. Mark every claim as checked in the repo or inferred. Nothing in a runbook has been run on production until the owner runs it.

## History

- 2026-08-27: SBC active/standby. A primary SBC restart became a flip instead of an outage.
- 2026-09-03/04: maintenance drain plane live.
- 2026-10-15 → 10-23: STIR signing outage. A deploy recreated Kamailio without the key overlay. Source of the compose-file-reuse rule.
- 2026-10-23: PostgreSQL primary disk-full incident during a window (`docs/runbooks/MAINTENANCE_2026-10_ALL_OPEN_PRS.md`).
- 2026-11-03: runbook for #168 to #174 written, with the pinned-pull form and hostname guards used above.
