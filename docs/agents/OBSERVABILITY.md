# Observability

Metrics, logs, SIP capture and alerting for the whole fleet: what collects what, where it is stored, and what notifies a human.

## Start here

**What it does**

- **Metrics:** a `vmagent` on every VM scrapes local exporters and remote-writes to one VictoriaMetrics on the East `services` VM (12-month retention).
- **Dashboards:** Grafana on the `services` VM (7 boards) reads VictoriaMetrics, PostgreSQL (CDRs), qryn (SIP) and GCP Monitoring.
- **SIP capture:** every SBC and FreeSWITCH sends HEP to heplify-server on East (`10.142.0.103:9060`), stored in ClickHouse through qryn.
- **Alerting:** Google Cloud Monitoring (GCM) is the only thing that notifies anyone. On-VM watchdogs and vmalert rules reach it by writing one syslog line tagged `revup-alert`.
- **Call quality is dashboards-only.** Owner decision 2026-09-24: quality is measured and shown, never paged.

**Key files**

| Path | What it is |
|---|---|
| `docker/vmagent/scrape-sbc.yml`, `scrape-media.yml`, `scrape-db.yml`, `scrape-services.yml` | What each VM role scrapes |
| `docker/vmalert/rules/*.yml` | Recording rules (dashboards) and `alert:` rules (pages) |
| `docker/blackbox/blackbox.yml` | Probe modules for the services-VM up/down tiles |
| `docker/homer/grafana/dashboards/` | The Grafana boards (JSON, provisioned) |
| `docker/homer/grafana/provisioning/datasources/` | Grafana datasources |
| `infra/monitoring/main.tf`, `sbc_failover.tf` | GCM uptime checks, alert policies, notification channels (OpenTofu root, state prefix `voip-monitoring`) |
| `infra/monitoring/SLOS.md` | The alerting SLOs |
| `scripts/vmalert-pager/vmalert_pager.sh` | Turns a firing vmalert alert into a `revup-alert` line |
| `scripts/fs-watchdog/fs_watchdog.sh` | Pages when FreeSWITCH dies inside a healthy VM |
| `scripts/backup/asr_guard.sh`, `replication_guard.sh`, `slot_wal_guard.sh` | SQL watchdogs on the PG primary |
| `scripts/backup/systemd/revup-alert@.service` | Shared relay: any failed `revup-*` unit pages |
| `scripts/monitoring/install_ops_agent.sh` | Installs the Google Ops Agent (ships syslog and host metrics to GCM) |
| `docker/carrier-monitor/` | The ops-agent sidecar: FS ESL exporter (:9103), FS-dispatcher exporter (:9104), NOC command API (:8710) |

**Commands** (the owner runs them on the VM; single lines)

| Task | Where | Command |
|---|---|---|
| Check scrape targets | any VM | `curl -s http://127.0.0.1:8429/targets` |
| Count loaded rules | services | `curl -s http://127.0.0.1:8880/api/v1/rules \| grep -c record` |
| List firing/pending alerts | services | `curl -s http://127.0.0.1:8880/api/v1/alerts` |
| Query the store | services | `curl -s 'http://127.0.0.1:8428/api/v1/query?query=zone:kamailio_trunk_cps:rate1m'` |
| Load changed rule files | services | `sudo docker compose -f /opt/revup/docker-compose.services.yml up -d --force-recreate --no-deps vmalert` |
| Test the pager logic offline | local | `bash scripts/vmalert-pager/test/run_tests.sh` |
| Test the GCM log filter offline | local | `python3 infra/monitoring/test_revup_alert_extractors.py` |

**Rules**

- **Never put a customer identifier in a metric label** (customer id, DID, trunk id). Labels are bounded sets only: `zone`, `direction`, `trunk` (carrier), `reporting_instance`, `freeswitch_node`. Per-customer detail comes from PostgreSQL.
- **Deploy metrics containers with `--no-deps`.** `vmagent`, `node-exporter` and the sidecars share a compose file with Kamailio or FreeSWITCH; a plain `up -d` can recreate the call server.
- **vmalert must keep `-notifier.blackhole`.** Without it, a rule file containing `alert:` crash-loops vmalert and every recording rule (the NOC tiles) stops. `-dryRun` does not catch this.
- **No alert on call quality.** Do not add a rule or guard that pages on MOS, loss, jitter or one-way audio.
- **Never present the alerting SLO as the design target, or the reverse.** 99.95% monthly is the alerting SLO; 99.999% is the owner's design target. See [SLOs](#slos).
- **Do not restart ClickHouse casually.** SIP capture pauses and nothing buffers it. See `docker/homer/CLAUDE.md`.
- **Agents do not run `tofu`.** Changes to `infra/monitoring` are delivered as files plus a command list; the owner applies. See `docs/agents/GCP.md`.

**Read next**

- Adding or changing a scrape job → [Metrics path](#metrics-path)
- Adding a rule → [vmalert rules](#vmalert-rules)
- "Will this page someone?" → [What pages and what does not](#what-pages-and-what-does-not)
- Making a script page → [The revup-alert path](#the-revup-alert-path)
- SIP traces, number search, ClickHouse → `docker/homer/CLAUDE.md`
- After a deploy → [Verify after a deploy](#verify-after-a-deploy)
- Deploy commands and order → `docs/agents/DEPLOY.md`

---

## Metrics path

State: LIVE (services defined in all four production compose files). Design history: `docs/OBSERVABILITY_METRICS_PLAN.md`.

```
exporters on each VM  →  vmagent (same VM, :8429)  →  VictoriaMetrics (East services, :8428)
                                                         ↑ read by Grafana, vmalert, the API
```

- Every vmagent buffers to disk (`-remoteWrite.maxDiskUsagePerURL=2GB`), so a store or WAN outage loses nothing until the buffer fills.
- Remote-write target is `METRICS_REMOTE_WRITE_HOST` (default `10.142.0.103`) on `:8428`. The services vmagent writes to `http://victoriametrics:8428` by service name.
- Every series gets `zone` (`METRICS_ZONE`) and `reporting_instance` (`SBC_ID` / `FS_NODE_ID` / `DB_NODE_ID` / `SERVICES_NODE_ID`). Variables: `docs/agents/ENVIRONMENT.md`.
- In scrape files the placeholder syntax is `%{VAR}`, not `${VAR}`. `${VAR}` stays literal and every VM then stamps the same labels.

### Who scrapes what

| VM role | Compose file | Scrape file | Job → target |
|---|---|---|---|
| SBC | `docker-compose.sbc.yml` | `docker/vmagent/scrape-sbc.yml` | `kamailio` → `127.0.0.1:8080/metrics` (xhttp_prom); `node` → `:9100`; `fsdisp` → `127.0.0.1:9104` (FS dispatcher state, from the `carrier-monitor` sidecar) |
| Media | `docker-compose.media.yml` | `docker/vmagent/scrape-media.yml` | `freeswitch_esl` → `127.0.0.1:9103` (ESL exporter in the `ops-agent` sidecar); `node` → `:9100`; `vm_forwarder` → `127.0.0.1:9105` (voicemail outage spool); `vz_gateway` → the zone's two Verizon gateways on `:9100` |
| DB replica | `docker-compose.db.yml` | `docker/vmagent/scrape-db.yml` | `node` → `:9100`; `postgres` → `:9187`; `pgbouncer` → `:9127` |
| Services | `docker-compose.services.yml` | `docker/vmagent/scrape-services.yml` | `node` → `:9100` (also carries the STIR textfile metrics); `postgres` → `:9187`; `pgbouncer` → `:9127`; `blackbox_http` and `blackbox_tcp` → `blackbox-exporter:9115` |

Notes:

- **There is no `mod_prometheus` and no `:9102`.** It did not compile into the FreeSWITCH image. `freeswitch_sessions_total` and `freeswitch_calls_active` come from the ESL exporter on `:9103`.
- **The API and heplify-server are not scraped for metrics.** They are probed for up/down by blackbox only.
- **Verizon gateways run no Docker and no vmagent.** Both media VMs of a zone scrape them, so every `vz_ipsec_*` series exists twice. Reduce with `max by (zone, node, gw)` before counting.
- **Kamailio counters have no `_total` suffix** (`kamailio_core_rcv_replies_2xx_invite`). `freeswitch_sessions_total` does.

### Blackbox probes (services VM)

Each probe writes `probe_success{service="<name>"}`; the NOC board depends on the `service` label values.

| `service` label | Target |
|---|---|
| `API` | `http://api:8000/health` |
| `ClickHouse` | `http://clickhouse-server:8123/ping` |
| `Grafana` | `http://grafana:3000/api/health` |
| `VictoriaMetrics` | `http://victoriametrics:8428/health` |
| `Homer (HEP)` | `http://heplify-server:9096/metrics` |
| `x5u (fs-cert)` | `https://fs-cert.granitevoip.com/healthz` (public URL, so DNS, certificate and firewall are in the probe) |
| `x5u trust bundle` | `https://fs-cert.granitevoip.com/stir/sti-pa-trust-bundle.pem` |
| `Homer (qryn)` | TCP connect `qryn:3100` |

### Ports

| Port | Service | Reachable from |
|---|---|---|
| 8428 | VictoriaMetrics | VPC (published on the services VM) |
| 8429 | vmagent | the VM itself |
| 8880 | vmalert UI and API | published on the services VM |
| 9100 | node_exporter | the VM (host network) |
| 9103 | FS ESL exporter | media VM loopback |
| 9104 | FS-dispatcher exporter | SBC loopback (`127.0.0.1:9104`) |
| 9105 | vm-forwarder metrics | media VM loopback |
| 9115 | blackbox-exporter | `services-network` only (not published) |
| 9127 / 9187 | pgbouncer / postgres exporter | services VM (published), DB VMs (host network) |
| 9096 | heplify-server metrics | `services-network` only (not published; see [Known gaps](#known-gaps-and-stale-statements)) |
| 8710 | ops-agent command API | VPC-internal only; needs the operator's firewall rule |
| 3000 | Grafana | services VM, served to users behind nginx at `/grafana/` |

### Consumers of the store

- Grafana datasource `voip-metrics-vm` (`docker/homer/grafana/provisioning/datasources/victoriametrics.yml`).
- vmalert (`voip-vmalert`).
- The API, through `VICTORIAMETRICS_URL` (default `http://victoriametrics:8428`), for `GET /v1/metrics/calls-active`. Contract: `docs/CALLS_ACTIVE_API.md`.

## vmalert rules

`voip-vmalert` on the services VM loads `docker/vmalert/rules/*.yml`, evaluates every 30 s against VictoriaMetrics and writes results back to it.

| File | Group (interval) | Contents |
|---|---|---|
| `traffic.yml` | `noc_traffic` (30 s), `noc_concurrency` (15 s) | Recording only: CPS per zone/SBC/trunk, FS session rate, active calls, concurrent-call peaks per node/zone/fleet |
| `sip_health.yml` | `noc_sip_health` (30 s) | Recording only: `zone:kamailio_invite_replies:rate5m{class}`. ASR and failure % are composed in the panels, never recorded |
| `stir.yml` | `noc_stir` (30 s) | Recording only: signed-attestation and inbound-verstat 5-minute counts. No panel uses them yet (by design) |
| `teardown.yml` | `noc_teardown` (30 s) | Recording `zone:kamailio_bye_replies:rate5m{class}` plus alerts `SipByeFailureShare` (10 m), `FsStaleChannels` (15 m), `SbcDialogLeak` (2 h 30 m) |
| `vz_ipsec.yml` | `vz_ipsec` (30 s) | Alerts only: `VzIpsecGatewayDown`, `VzIpsecZoneDown` (critical), `VzIpsecDrained`, `VzIpsecReplayDrops`, `VzIpsecOutNoStates`, `VzIpsecUdpEncap`, `VzIpsecHeartbeatStale` |

Rules for rule authors:

- **Every `alert:` rule pages.** The pager relays every firing alert; `severity` is only a label in the message, not a filter.
- **The `summary` annotation is the page text.** Keep it one line and specific.
- **Name recorded series `level:metric:operation`** (`zone:kamailio_trunk_cps:rate1m`).
- **Do not record ratios or `topk`.** A per-zone ratio cannot be re-aggregated; `topk` churns label sets.
- **The Verizon down rules are guarded.** They fire only for a gateway or zone that reported `vz_ipsec_healthy == 1` at least once in 30 days, so the dark gateways (no tunnel yet) do not page.
- **Known blind spot:** a 408 that Kamailio generates locally for a timed-out BYE is not a received reply and is not counted. `FsStaleChannels` and `SbcDialogLeak` cover that case.

## Alerting

There is no Alertmanager. Everything ends at the GCM alert policies in `infra/monitoring`.

```
GCM uptime checks / VM metrics / health-check logs ─────────────────────┐
on-VM watchdog ──► syslog line tagged revup-alert ──► Ops Agent ──► GCM log-match policy ──► notification channels
vmalert alert ──► scripts/vmalert-pager (60 s) ──┘
```

### Notification channels

Defined in `infra/monitoring/main.tf`; the actual values are in the owner's untracked `terraform.tfvars`.

| Channel | State in the repo |
|---|---|
| Email (`notification_email`) | Required |
| PagerDuty (`pagerduty_service_key`), SMS (`sms_number`) | Optional; created only when set. Whether they are set cannot be seen from the repo |
| Slack (`slack_channel_ids`) | Existing console-created channels attached by id |
| Pub/Sub (`pubsub_notification_channel_ids`) | A shared channel owned outside this root, attached by id. **An empty list detaches it from every policy on the next apply** (`infra/monitoring/README.md`) |

Every policy carries `user_labels` (`system = "crag"`, `component`, and `zone` / `sbc_role` where pinned), so consumers of the shared topic select these incidents by label.

### GCM policies (`infra/monitoring`)

State: LIVE per `PRODUCTION_ARCHITECTURE.md` §9.4 (last verified 2026-09-04). The file contents below are current as of this branch.

| Policy | Severity | Trigger |
|---|---|---|
| SIP NLB VIP tcp/5060 uptime, one per zone (East, West, Central) | CRITICAL | Uptime check through the zone NLB fails (60 s period) |
| API `/health` uptime (`:8088`) | CRITICAL | Uptime check fails |
| UI https uptime (`:8443`) | WARNING | Uptime check fails |
| VM down | CRITICAL | Hypervisor CPU metric absent 5 min for any name in `var.instances` (22 VMs; `west-loadtest` excluded) |
| Disk critically full | CRITICAL | Filesystem > 85% for 10 min (needs the Ops Agent) |
| Disk filling | WARNING | Filesystem > 78% for 10 min |
| Memory | WARNING | > 90% for 10 min (needs the Ops Agent) |
| CPU | WARNING | > 90% for 15 min |
| SBC primary UNHEALTHY, one per zone (`sbc_failover.tf`) | CRITICAL | NLB health-check log shows the primary SBC going UNHEALTHY: the zone is on its standby |
| SBC standby UNHEALTHY, one per zone | WARNING | Same log family: redundancy lost, no traffic impact |
| On-VM watchdog page (`revup_alert_log`) | CRITICAL | A syslog line whose logger tag is `revup-alert` |

Limits to know:

- **The SIP check is TCP :5060 only.** It proves VIP → NLB → SBC reachability. It does not prove UDP delivery or that FreeSWITCH behind the SBC is healthy.
- **SBC failover policies need health-check logging enabled** on each zone's health check (one-time `gcloud` by the owner; commands in the `sbc_failover.tf` header). Until then they never match.
- **Log-based incidents do not notify on close.** They auto-close 24 h after the last matching line. Closed does not mean recovered.
- **Uptime probers come from Google's published ranges.** The root creates firewall rules `voip-uptime-sip` and `voip-uptime-web` for exactly those IPs and ports.

### The `revup-alert` path

Any script on a VM pages by writing one line:

`logger -p user.err -t revup-alert -- "<kind> <details>"`

- The Google Ops Agent ships syslog to Cloud Logging; the `revup_alert_log` policy matches the tag.
- Incidents are split by `host` (VM name) and `kind` (first word of the line, with qualifiers for `unit-failed`, `vmalert`, `HA standby`, `replication-slot`). Each (host, kind) has its own 15-minute notification limit.
- **A new page line format must be added to `infra/monitoring/test_revup_alert_extractors.py`** and pass, or its `kind` may be empty.
- Recovery lines use a different tag (`revup-fs-watchdog`, `revup-vmalert-pager`) so they never page.
- A VM without a running Ops Agent pages nothing. Installer: `scripts/monitoring/install_ops_agent.sh`.

### On-VM watchdogs

| Timer | Runs on | Interval | Pages when | Installer |
|---|---|---|---|---|
| `revup-fs-watchdog.timer` | every media VM | 60 s | `voip-freeswitch` is not running, or `fs_cli status` gets no answer, on 2 consecutive ticks | `scripts/fs-watchdog/install_fs_watchdog.sh` |
| `revup-vmalert-pager.timer` | services VM | 60 s | A vmalert alert becomes `firing` (keyed `alertname\|zone`), or the vmalert API is unreachable for 5 polls | `scripts/vmalert-pager/install_vmalert_pager.sh` |
| `revup-asr-guard.timer` | services VM (PG primary) | 10 min | Trailing 15-minute ASR < 50% with at least 20 calls (A rows only) | `scripts/backup/install_backup_timers.sh` |
| `revup-replication-guard.timer` | services VM | 5 min | The East hot standby (`10.142.0.87`) is disconnected or lags > 256 MB | same |
| `revup-slot-wal-guard.timer` | services VM | 15 min | A replication slot retains > 8 GiB of WAL or its `wal_status` degrades | same |
| `revup-pgbackrest-full/-diff`, `revup-pgdump`, `revup-cdr-archive` | services VM | per timer | The unit fails (`OnFailure=revup-alert@%p.service`) | same |

All watchdogs are transition-based: one page when the condition starts, a non-paging log line while it lasts, a non-paging recovery line when it ends. State files live in `/run/revup/` (cleared on reboot). Live state: `revup-fs-watchdog` is described as deployed in `docs/FS_MEDIA_HA_RUNBOOK.md` §8 (2026-09-01); the others per `PRODUCTION_ARCHITECTURE.md` §2.5 (last verified 2026-09-04).

`asr_guard.sh` measures answered calls over all calls. That is call completion (availability), not audio quality, and it is the one traffic-derived page.

## What pages and what does not

"Pages" means a GCM incident is sent to the notification channels above.

| Signal | Pages? | Through |
|---|---|---|
| Zone SIP VIP unreachable | Yes | GCM uptime check |
| API or UI down | Yes | GCM uptime check |
| VM stopped or crashed | Yes | GCM `vm_down` |
| Disk, memory, CPU thresholds | Yes | GCM (Ops Agent metrics) |
| Zone flipped to its standby SBC; standby SBC unhealthy | Yes | GCM health-check log policies |
| FreeSWITCH container dead or ESL unresponsive | Yes | `revup-fs-watchdog` |
| ASR below 50% | Yes | `revup-asr-guard` |
| HA standby disconnected or lagging; slot WAL growth | Yes | replication and slot guards |
| Backup, dump or CDR-archive unit failed | Yes | `revup-alert@` relay |
| BYE failures, stale FS channels, dialog leak | Yes | vmalert `teardown.yml` → pager |
| Verizon IPsec gateway or zone down, drained, replay drops, NAT-T, stale heartbeat | Yes, once a gateway has ever been healthy (dark today, so silent) | vmalert `vz_ipsec.yml` → pager |
| Call quality: MOS, loss, jitter, one-way audio (`no_rtp`) | **No** (owner decision 2026-09-24) | Grafana `noc/call-quality.json` only |
| Post-dial delay | No (not measured as a metric yet) | Homer, spot-check |
| Voicemail outage spool (`vm_spool_*`) | No | Dashboard tile only |
| STIR signed mix, certificate and trust-bundle age | No | Grafana `noc/stir-shaken.json` |
| Carrier trunk state, CPS, active calls, concurrent-call peak | No | Grafana `noc/traffic-status.json`, `noc/noc-home.json` |
| DB replica lag in the zone replicas (`west-db`, `central-db`) | No (only the East hot standby is guarded) | Grafana `noc/db-replication.json` |
| Services-VM container up/down (`probe_success`) | No | Grafana tiles |

## SLOs

Source: `infra/monitoring/SLOS.md`. These are the targets the alerts defend.

| SLO | Objective | Alert today |
|---|---|---|
| Inbound call availability | **99.95% monthly** (about 21.9 min of full outage) | SIP VIP uptime checks (proxy), ASR guard |
| Post-dial delay | p95 ≤ 3 s, p99 ≤ 6 s monthly | None (not yet measured as a metric) |
| API availability | 99.9% monthly | API `/health` uptime check |
| Voice quality: good-or-better calls | ≥ 97% of graded calls over 30 days | None, by decision |
| Voice quality: one-way audio | ≤ 1 per 1,000 answered calls over 30 days | None, by decision |

**Two different numbers, never interchangeable:**

- **99.95%** is the alerting SLO: the error budget that paging defends.
- **99.999%** is the owner's design target for the architecture.
- Neither is a measured result. Quote the one that fits the context and name it for what it is.

Error-budget policy (same file): more than 50% of the budget burned mid-month freezes risky deploys to that tier; every page gets a short postmortem in `docs/runbooks/`.

## Dashboards

Grafana `voip-grafana` (grafana-oss 10.4.3) on the services VM, behind the UI nginx at `/grafana/`. Boards and datasources are provisioned from the repo; edit the JSON, do not edit in the UI.

| Board (`docker/homer/grafana/dashboards/`) | Shows |
|---|---|
| `noc/noc-home.json` | Default home: map, per-server UP/DOWN/MAINT, traffic, voice and STIR KPIs |
| `noc/traffic-status.json` | Live ASR and failure % by zone, reply classes, active SBC and FS per zone, CPS, concurrent calls |
| `noc/call-quality.json` | MOS, jitter, loss, grades, one-way audio |
| `noc/db-replication.json` | Lag per replica, slots, LSN |
| `noc/infra-overview.json` | Per-VM CPU, memory, disk, network, container uptime |
| `noc/stir-shaken.json` | Signing mix, certificate expiry, trust-bundle age |
| `homer/sip-search.json` | SIP search over qryn (secondary to the Troubleshooting page) |

| Datasource uid | Backend |
|---|---|
| `voip-metrics-vm` | VictoriaMetrics `http://victoriametrics:8428` |
| `voip-cdr-pg` | PostgreSQL primary on the host, read-only role `grafana_ro` (`docker/postgres/init/24_grafana_ro.sql`; password in `GRAFANA_DB_PASSWORD`) |
| `qryn` | `http://qryn:3100` (Loki API over ClickHouse) |
| `gcp-monitoring` | GCP Monitoring through the VM's attached service account (no key file) |

Panels that count calls from `cdrs` must use `leg IS DISTINCT FROM 'B'` (one row per call). Details: `docker/homer/CLAUDE.md`.

## SIP capture

State: LIVE. Detail, capture ids, number index and ClickHouse procedures: `docker/homer/CLAUDE.md`.

- Path: Kamailio and FreeSWITCH in all three zones → HEP over UDP → `voip-heplify-server` on the East services VM (`HOMER_IP`, `10.142.0.103:9060`) → qryn → ClickHouse.
- HEP is fire-and-forget. If East is unreachable, captures are lost; calls are not affected.
- Engineers read it in the portal's Troubleshooting page (API `routers/homer_correlation.py`); Grafana `homer/sip-search.json` is the fallback.
- A new VM or carrier IP needs a name in `docker/homer/scripts/ip-alias.lua`.

## Logs

There is no central application-log store. Logs stay on the VM that wrote them.

| Log | Where |
|---|---|
| Container stdout/stderr (Kamailio, API, UI, exporters, sidecars) | `sudo docker logs <container>` on that VM |
| FreeSWITCH log files | Docker volume `freeswitch_logs` (`/var/log/freeswitch` in the container) |
| Watchdogs, guards, timers | journald: `journalctl -u <unit> -n 20 --no-pager` |
| Syslog of every VM with the Ops Agent | Cloud Logging (this is what carries `revup-alert`) |
| NLB health-check transitions | Cloud Logging, once health-check logging is enabled |
| SIP messages | Homer (above), not log files |

The ops-agent sidecar mounts `/var/log/journal` read-only so the NOC console can read unit logs through `:8710`.

## Verify after a deploy

Checks the owner runs; all read-only.

| After changing | Check | Expect |
|---|---|---|
| Any VM's compose stack | `curl -s http://127.0.0.1:8429/targets` on that VM | Every job `up` |
| A scrape file | Same, after the vmagent was recreated (below) | The new job listed |
| Rule files | `curl -s http://127.0.0.1:8880/api/v1/rules \| grep -c record` on services | The expected count; `sudo docker ps` shows `voip-vmalert` not restarting |
| Kamailio or FreeSWITCH | Grafana `noc/traffic-status.json` | Zone ASR and CPS continue; the active SBC and FS rows are as intended |
| An SBC recreate | `cdrs.stir_eff_actual` mix and `noc/stir-shaken.json` | Calls still signed (root Gotcha 15) |
| FreeSWITCH | `cdrs.freeswitch_node` of a test call | The node you expect took the call |
| A watchdog script | `sudo systemctl start <unit>.service && journalctl -u <unit> -n 5 --no-pager` | A clean run, no page |
| `infra/monitoring` apply | `logger -p user.err -t revup-alert -- "test page — ignore"` on one VM | A notification within about 2–5 min titled `CRAG · Watchdog page: test on <vm>`. This sends a real notification: warn whoever receives them |

Reloading a changed scrape file: the scrape file is a single-file bind mount, so after `git pull` the container still sees the old file. Recreate the agent: `sudo docker compose -f /opt/revup/docker-compose.<role>.yml up -d --force-recreate --no-deps vmagent`. A `HUP` alone does not pick it up. This restarts only the metrics agent; calls are not touched. Full deploy table: `docs/agents/DEPLOY.md`.

## Known gaps and stale statements

Open items an agent should not "discover" again, and older text that no longer matches the code.

| Item | Detail |
|---|---|
| heplify metrics scrape by the Ops Agent cannot work as written | `scripts/monitoring/install_ops_agent.sh --with-heplify-prom` scrapes `127.0.0.1:9096`, but `docker-compose.services.yml` does not publish 9096 to the host. `infra/monitoring/README.md` says it does |
| "4 VMs" | `infra/monitoring/README.md`, `terraform.tfvars.example` and `install_ops_agent.sh` still say 4 production VMs. `var.instances` covers 22 |
| Ops Agent on the Verizon gateways | Not installed by `infra/vz-ipsec/install.sh`; without it their disk and memory policies have no data |
| `docs/OBSERVABILITY_METRICS_PLAN.md` header | Says "Designed, NOT built". The plane is built; the later sections of that file record the rollout |
| `docker-compose.media.yml` vmagent comment | Still mentions `mod_prometheus (:9102)`; `scrape-media.yml` has no such job |
| `PRODUCTION_ARCHITECTURE.md` §9 | Lists `api :8000` and `heplify :9096` as scrape jobs (they are blackbox probes), omits `teardown.yml` and the `vm_forwarder` job, and says `vm-down` covers 16 instances |
| `infra/monitoring/SLOS.md` SLO 2 | Says a call can ride "all 4 failover attempts". The table-driven attempt list has had no cap since 2026-10-30 |
| No ASR or PDD metric alert | SLO 1's planned "ASR < 50% over 15 min" metric alert is covered by `asr_guard.sh` (SQL), not by vmalert. PDD is unmeasured |
| ESL exporter depends on the sidecar | If `voip-ops-agent` on a media VM is down, that node's FS series disappear while calls continue |

## History

- 2026-07-29: metrics plane designed (`docs/OBSERVABILITY_METRICS_PLAN.md`); built and rolled out afterwards.
- 2026-08-26/27: SBC active/standby; `infra/monitoring/sbc_failover.tf` added.
- 2026-09-01: `revup-fs-watchdog` closes the container-level FS death paging gap.
- 2026-09-22: `teardown.yml` alerts and the vmalert pager.
- 2026-09-24: owner decision, no paging on call quality.
- 2026-10-30: Verizon gateways added to `var.instances`; `vz_ipsec.yml` and the `vz_gateway` scrape job.
