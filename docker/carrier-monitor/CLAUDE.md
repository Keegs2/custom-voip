# carrier-monitor — the ops-agent sidecar

One small Python image that runs on every production VM: it reports carrier health, exports live metrics, and serves an allow-listed command API on `:8710` for the NOC/CRAG console (TED).

State: LIVE on all SBC, media and services VMs. It is not part of local dev (`docker-compose.yml` has no such service).

## Start here

**What it does**

- **Carrier poller** (SBC): reads Kamailio's live dispatcher state with `kamcmd dispatcher.list` and POSTs an up/down snapshot per carrier to the East API.
- **Command API** (every VM, `:8710`): `GET /healthz` and `POST /run`. `/run` executes one command from a fixed catalog. There is no free-form command path.
- **Maintenance verbs** (through the same API): SBC drain and restore, dispatcher state, IP block, a few reversible FreeSWITCH actions, a canary test call.
- **Metrics**: FreeSWITCH live-call gauges on `:9103` (media VMs), FS-dispatcher maintenance state on `:9104` (SBCs).
- **Live trunk feeder** (SBC): per-customer-trunk CPS POSTed to the East API, so customer ids never become metric labels.
- The role (`sbc`, `fs`, `services`) is decided once at start. Only that role's commands and feeders exist on that VM.

**Key files**

| Path | Purpose |
|---|---|
| `docker/carrier-monitor/ops_agent.py` | Entrypoint. Starts the API and the role's feeders on daemon threads, then runs the poller on the main thread |
| `docker/carrier-monitor/ops_commands.py` | **The security boundary.** The command catalog, param validators, role gate, and the import-time blocklist |
| `docker/carrier-monitor/ops_api.py` | The HTTP server: `/healthz`, `/run`, bearer auth |
| `docker/carrier-monitor/ops_esl.py` | Minimal synchronous FreeSWITCH ESL client (`esl_api`, `esl_bgapi`) |
| `docker/carrier-monitor/carrier_monitor.py` | The carrier poller |
| `docker/carrier-monitor/ops_metrics.py` | FreeSWITCH exporter on `:9103` (FS role) |
| `docker/carrier-monitor/fsdisp_metrics.py` | FS-dispatcher exporter on `:9104` (SBC role), fed by the poller |
| `docker/carrier-monitor/live_trunk_feeder.py` | Per-customer-trunk stats feeder (SBC role) |
| `docker/carrier-monitor/Dockerfile` | `python:3.12-slim-bookworm` + `kamcmd` (Kamailio 5.8 repo) + docker CLI + git + `journalctl` |
| `docker/carrier-monitor/test_*.py` | Offline tests, four files |
| `docker-compose.sbc.yml` (service `carrier-monitor`), `docker-compose.media.yml` and `docker-compose.services.yml` (service `ops-agent`) | How each VM runs it |

**Commands**

```bash
# Tests (offline; no Kamailio or FreeSWITCH needed). Run from this directory.
cd docker/carrier-monitor && python3 -m pytest -q
cd docker/carrier-monitor && for t in test_*.py; do python3 "$t" || echo "FAILED $t"; done   # no pytest needed

# What a VM's agent offers (no auth)
curl -s http://<vm-internal-ip>:8710/healthz
```

Deploys are run by the owner on the VM after `git pull`, one line each. The sidecar has no `depends_on`, so naming only its service never touches the call server:

```bash
# SBC: reuse the container's own compose file list (root guide, Gotcha 15)
F=$(sudo docker inspect voip-kamailio --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' | sed 's/,/ -f /g') && sudo docker compose -f $F up -d --no-deps --build carrier-monitor
# Media VM
sudo docker compose -f docker-compose.media.yml up -d --no-deps --build ops-agent
# Services VM
sudo docker compose -f docker-compose.services.yml up -d --no-deps --build ops-agent
```

**Rules**

- **Every command is a fixed argv or a fixed ESL verb.** Never build a command from request text, never use `shell=True`. A request value is validated, then placed as its own argv element.
- **Write verbs must be reversible by another catalog verb.** Nothing that restarts, shuts down, mass-hangs-up, loads modules, runs scripts or touches PostgreSQL may enter the catalog. The import-time blocklist stops the agent from starting if one does.
- **Never add `depends_on` to the sidecar.** With it, rebuilding the sidecar would recreate Kamailio or FreeSWITCH and drop live calls.
- **Nothing here may crash or block.** Every poller, feeder and exporter catches its errors, logs one line and retries. A metrics scrape never waits on Kamailio or FreeSWITCH.
- **Do not rename a metric or label.** Dashboards and alert rules are written against the exact series names.
- **Customer identifiers are never metric labels.** Per-customer detail goes to PostgreSQL through the live trunk feeder.
- **`OPS_AGENT_TOKEN` unset means every `/run` is 401.** There is no "auth off" mode. Keep it that way.
- **A new `revup-*.service` unit must be added to `KNOWN_UNITS`.** `test_ops_journalctl_units.py` fails otherwise.
- **These tests are not in CI.** Run them by hand whenever you change this directory (see [Tests](#tests)).

**Read next**

- Adding or changing a command → [Command catalog](#command-catalog) and [Adding a command](#adding-a-command)
- Draining an SBC or a FreeSWITCH → [Maintenance verbs](#maintenance-verbs), then `PRODUCTION_ARCHITECTURE.md` §4.6
- A metric looks wrong → [Metrics](#metrics)
- Wiring, ports, networks per VM → [How each VM runs it](#how-each-vm-runs-it)
- Environment variables → [Environment](#environment)
- The API endpoints that receive the reports → `docker/api/CLAUDE.md` (`/v1/carrier-status/report`, `/v1/live-trunk-stats/report`)
- Tables the reports land in (migrations 25, 26, `carrier_trunk_health`) → `docker/postgres/CLAUDE.md`
- Running tests in general → `docs/agents/TESTING.md`

## Process model

`ops_agent.py` is PID 1 in the container.

1. Start the command API on a daemon thread (`ops_api.start_in_background()`).
2. Start the role's feeders on daemon threads:
   - FS role → `ops_metrics` (`:9103`).
   - SBC role → `live_trunk_feeder` and `fsdisp_metrics` (`:9104`).
   - Services role → none.
3. Run `carrier_monitor.main()` on the **main thread**. It installs the SIGTERM/SIGINT handlers, which Python allows only on the main thread.

Consequences:

- `docker stop` ends the poller loop cleanly; the daemon threads end with the process.
- If a port cannot be bound, that listener logs an error and stops. The poller keeps running.
- `carrier_monitor.py` can still run alone as a poller-only process. Its import of `fsdisp_metrics` is guarded for that case.

## Roles

Detection runs once at import (`_detect_role()` in `ops_commands.py`):

1. `OPS_AGENT_ROLE` if it is `sbc`, `fs` or `services`. All three production compose files set it.
2. The Kamailio ctl socket exists (`/var/run/kamailio/kamailio_ctl`) → `sbc`.
3. `fs_cli` or `freeswitch` is on `PATH`, or `OPS_AGENT_FS_MARKER` is set → `fs`.
4. Otherwise → `services`.

| Role | Commands exposed | Feeders |
|---|---|---|
| `sbc` | `kamcmd.*`, `sbc.*`, `host.*` | carrier poller, live trunk feeder, `:9104` |
| `fs` | `fs.*`, `call.canary`, `host.*` | `:9103` |
| `services` | `host.*` only | none |

## Command API

| Endpoint | Auth | Behaviour |
|---|---|---|
| `GET /healthz` | None | `200 {"ok", "host", "role", "commands": [ids valid for this role]}`. Liveness and discovery; carries no secrets |
| `POST /run` | `Authorization: Bearer <OPS_AGENT_TOKEN>` | Body `{"command_id": str, "params": {...}}`. Runs one catalog command |

`/run` responses:

| Status | When |
|---|---|
| `200` | The command was dispatched. Body: `command_id`, `host`, `ok`, `exit_code`, `stdout`, `stderr`, `duration_ms`. **`ok: false` is still a 200**: a failed execution is a result, not an HTTP error |
| `400` | Unknown `command_id`, a command not valid for this role, bad params, bad JSON |
| `401` | Missing or wrong token, or `OPS_AGENT_TOKEN` unset on the agent |
| `404` | Any other path |
| `500` | A bug in a handler. The server stays up |

Facts the console relies on:

- `host` is the real OS hostname. The caller checks it to confirm it reached the VM it meant to.
- The token is compared with `hmac.compare_digest`.
- The request body is capped at 64 KB. Output is capped at 256 KB (`STDOUT_CAP`).
- Each command has a timeout (default 10 s).
- The server is stdlib `ThreadingHTTPServer`. The image's only pip dependency is `requests`.
- It binds `0.0.0.0` (`OPS_AGENT_BIND`). Reachability is limited by a VPC firewall rule, not by the bind. `PRODUCTION_ARCHITECTURE.md` names the rule `allow-ops-agent`; that is live GCP state, not checked here.

## Command catalog

`CATALOG` in `ops_commands.py` has 28 entries: 17 read, 11 write. `WRITE_COMMAND_IDS` is derived from the `mutating` flag.

### SBC role (kamcmd over the ctl socket)

| Command id | Kind | Runs | Params |
|---|---|---|---|
| `kamcmd.dispatcher_list` | read | `dispatcher.list` | |
| `kamcmd.core_uptime` | read | `core.uptime` | |
| `kamcmd.tm_stats` | read | `tm.stats` | |
| `kamcmd.dlg_stats_active` | read | `dlg.stats_active` | |
| `kamcmd.stats_fetch` | read | `stats.fetch <group>:` (without the colon Kamailio returns no counters and no error) | `group`: `sl`, `tmx`, `dialog`, `shmem`, `core` |
| `kamcmd.htable_dump` | read | `htable.dump <table>` | `table`: `blocked`, `bw_cps`, `trunk_cps`, `failedauth`, `ipreputation` |
| `sbc.drain_status` | read | `htable.get maint drain` + a real GET of this SBC's `/healthz` | |
| `kamcmd.dispatcher.reload` | write | `dispatcher.reload` | |
| `kamcmd.dispatcher.set_state` | write | `dispatcher.set_state <state> <group> <address>` | `state`: `a` `i` `t` `d`, each optionally with `p`; `group`: 1–64; `address`: `sip:host[:port]` |
| `kamcmd.htable.block` | write | `htable.seti blocked <ip> 1` | `key`: IP or CIDR |
| `kamcmd.htable.unblock` | write | `htable.delete blocked <ip>` | `key`: IP or CIDR |
| `sbc.drain` | write | `htable.seti maint drain 1` | |
| `sbc.restore` | write | `htable.delete maint drain` | |

### FS role (local ESL, `127.0.0.1:8021`)

| Command id | Kind | Runs | Params |
|---|---|---|---|
| `fs.status` | read | `status` | |
| `fs.sofia_status` | read | `sofia status` | |
| `fs.sofia_status_profile` | read | `sofia status profile <profile>` | `profile`: `internal`, `external` |
| `fs.show_channels` | read | `show channels as json` | |
| `fs.show_calls` | read | `show calls as json` | |
| `fs.uuid_dump` | read | `uuid_dump <uuid>` | `uuid`: strict UUID |
| `fs.uuid_kill` | write | `uuid_kill <uuid>` (one channel) | `uuid` |
| `fs.reloadxml` | write | `reloadxml` | |
| `fs.sofia_rescan` | write | `sofia profile <profile> rescan` (no restart) | `profile` |
| `fs.loglevel` | write | `fsctl loglevel <n>` | `level`: 0–7. Undo = run it again with 6. No auto-revert |
| `call.canary` | write | A synthetic test call (see below) | `tag`: optional, `[A-Za-z0-9_-]{1,40}` |

### Every role (host)

| Command id | Kind | Runs | Params |
|---|---|---|---|
| `host.docker_ps` | read | `docker ps --format {{json .}}` | |
| `host.docker_logs` | read | `docker logs --tail N <container>` | `container`: a name in `KNOWN_CONTAINERS`; `tail`: 1–500, default 100 |
| `host.git_head` | read | `git -C /opt/revup rev-parse HEAD` + last commit date and subject | |
| `host.journalctl` | read | `journalctl --no-pager -u <unit> -n N [--since S]` | `unit`: a name in `KNOWN_UNITS`; `lines`: 1–500, default 100; `since`: `YYYY-MM-DD[ HH:MM[:SS]]` or `N <unit> ago` |

Closed lists:

- `KNOWN_CONTAINERS`: `voip-kamailio`, `voip-freeswitch`, `voip-redis`, `voip-api`, `voip-cdr-exporter`, `voip-ui`, `voip-carrier-monitor`, `voip-ops-agent`, `voip-clickhouse`, `voip-qryn`, `voip-heplify-server`, `voip-grafana`, `voip-vmalert`. Logs of any other container (for example `voip-vm-forwarder`, `voip-tts`, `voip-vmagent`) cannot be read through the agent today.
- `KNOWN_UNITS`: `docker`, `pgbouncer`, `postgresql`, `google-guest-agent`, `systemd-journald`, and the `revup-*` guard, watchdog and backup units. Each is accepted with and without `.service`. The `revup-alert@` template is deliberately left out.

`host.journalctl` reads the host journal through read-only bind mounts of `/var/log/journal` and `/etc/machine-id`. It works only if the VM keeps a persistent journal. Otherwise every call returns `ok: false`, exit code `125` and the reason. Check on a VM: `ls /var/log/journal`.

## Hard rules of the catalog

These are enforced by the code's structure, not by convention.

| # | Rule | Where |
|---|---|---|
| 1 | Each command maps to a fixed argv list or a fixed ESL verb | `CATALOG` builders |
| 2 | Params are validated before the argv is built: enum, integer range, strict regex, `ipaddress`, UUID | `_enum`, `_int_range`, `_uuid`, `_since`, `_ip_or_cidr`, `_dispatcher_address` |
| 3 | Execution is `subprocess.run(argv, shell=False)` or the ESL client. `shell=True` appears nowhere | `_run_argv`, `_run_esl` |
| 4 | Write verbs are limited to the reversible set | `mutating=True` entries |
| 5 | An import-time scan rejects any id or rendered argv that matches a forbidden pattern. The process refuses to start | `assert_no_forbidden_commands()`, `_FORBIDDEN_PATTERNS` |
| 6 | `bgapi` is allowed for `call.canary` only | `_ALLOWED_BGAPI_COMMAND_IDS` |
| 7 | Output and time are capped per command | `STDOUT_CAP`, `timeout` |
| 8 | Commands are role-gated twice: `/healthz` advertises only this role's ids, and `/run` re-checks | `commands_for_role`, `run_command` |

Forbidden patterns cover: FreeSWITCH `shutdown`, `hupall`, `fsctl crash`, sofia profile `stop` / `start` / `restart`, module load / unload / reload, `lua` / `luarun` / `jsrun`; Kamailio `core.kill`, `cfg.reload`, `app.reload`, `corex.*`; `bash`, `/bin/sh`, `exec`, `pty`; `postgres`, `psql`, `pgdata`; `docker volume`, `docker rm`, `docker kill`, `rm -rf`.

### The kamcmd exit-code trap

`kamcmd` exits 0 even when the RPC faults. The fault is printed on stdout as `error: <code> - <message>`. Only a transport failure (socket missing, Kamailio down) exits non-zero.

So `ok` from `_run_argv` means "kamcmd delivered the RPC", not "the RPC worked". Every verb that claims success must also scan stdout with `_kamcmd_fault()`. The drain verbs and the block verbs do.

## Maintenance verbs

### SBC drain (`sbc.drain`, `sbc.restore`, `sbc.drain_status`)

- `sbc.drain` sets key `drain` in Kamailio's `maint` htable. The SBC's `/healthz` then answers `503 DRAINING`, the load-balancer health checks fail, and both traffic planes move to the peer SBC (about 10–12 s by design; see the root guide's active/standby section).
- `sbc.restore` deletes the key. A key that was already absent counts as success.
- **Dead-man switch:** the htable has `autoexpire=3600` in Kamailio itself. A forgotten drain clears after 1 hour even if this agent is dead. A Kamailio restart also clears it.
- `sbc.drain_status` returns exactly one line: `drain=<0|1|err> healthz=<http status|err>`. `err` means "could not tell", never a guessed 0 or 1.
- The healthz probe target is resolved in this order: `OPS_HEALTHZ_URL`, `SBC_INTERNAL_IP` from the environment, `SBC_INTERNAL_IP` parsed from `/opt/revup/.env` (bind-mounted read-only), then `127.0.0.1`. The agent is on the bridge network on SBCs, so loopback would be the agent itself.

### FreeSWITCH drain

There is no FS drain verb. An FS is drained by `kamcmd.dispatcher.set_state` with state `d` on dispatcher group 1, on both SBCs of the zone. Undo with state `ap` or `kamcmd.dispatcher.reload`. This has no dead-man switch. The `:9104` exporter reports the resulting state.

### IP block

`kamcmd.htable.block` / `.unblock` write the same `blocked` htable that `docker/kamailio/kamailio.cfg` checks against the source IP (`autoexpire=300`, so a block lasts 5 minutes unless re-set). Only an exact bare-IP key matches a caller; a CIDR is accepted and stored as a literal key but blocks nothing.

### Canary call (`call.canary`)

- Originates one call from FreeSWITCH to a fixed test DID (`CANARY_DEST`, default `+16174544217`) through `sofia/external/<dest>@<SBC_PROXY_IP>:5060` with `X-Carrier: primary`.
- The destination never comes from the request. The only request value is the optional `tag`.
- Sets its own `origination_uuid`, plus channel vars `canary=1` and `canary_tag`, so the CDR is identifiable as synthetic.
- Uses `bgapi originate ... &park`, polls the channel for up to `CANARY_POLL_SECONDS` (30), then kills it.
- Verdict in stdout (JSON): `ANSWERED` (`ok: true`), `NO-ANSWER` or `FAILED` (`ok: false`).
- Known gap: see [Known issues](#known-issues).

## Carrier poller (`carrier_monitor.py`)

| Item | Value |
|---|---|
| Source | `kamcmd dispatcher.list` over the shared ctl socket. It re-probes nothing; Kamailio's own OPTIONS probes are the truth |
| Heartbeat | A full snapshot every `POLL_INTERVAL` (15 s) |
| Fast path | Every `EVENT_CHECK_INTERVAL` (3 s) it reads `htable.get dsmon gen`, a counter Kamailio bumps on each dispatcher up/down event. A change triggers an immediate snapshot |
| Report | `POST CARRIER_STATUS_URL` with bearer `CARRIER_STATUS_TOKEN`. Body: `{"sbc_id", "probed_at" (UTC, `...Z`), "trunks": [...]}` |
| Up/down | From the first letter of the dispatcher FLAGS: `A` = up. The probing letter is ignored |
| Failure | Logged in one line; exponential backoff `BACKOFF_BASE` (5 s) to `BACKOFF_MAX` (120 s) on repeated POST failures. It never exits on error |

Which dispatcher groups are reported (`CARRIER_SETIDS`):

| Group | What | Reported |
|---|---|---|
| 1 | FreeSWITCH | No (goes to `:9104`) |
| 2, 3 | Bandwidth Dallas / LA | Yes |
| 4, 5 | Bandwidth TC1 / TC2 | No |
| 6, 7 | Sinch Denver / Chicago origination | Yes |
| 8, 9 | Sinch Atlanta LD / Denver TF termination | Yes |
| 10 | Peer SBC liveness | No |
| 11, 12 | Sinch redundant termination | Yes |
| 13 | Verizon (only when Verizon mode is on) | Yes |

Adding a carrier group in `docker/kamailio/dispatcher.list` means updating `CARRIER_SETIDS` and `DUID_NAMES` here. An unknown `duid` is still reported, with a derived name.

On media and services VMs `CARRIER_STATUS_URL` is left unset and there is no ctl socket. The poller idles and logs; it does not crash.

## Live trunk feeder (`live_trunk_feeder.py`)

- SBC role only, own thread, own cadence (`LIVE_TRUNK_STATS_INTERVAL`, 15 s).
- Reads `kamcmd htable.dump trunk_cps` and POSTs to `LIVE_TRUNK_STATS_URL` (the API's `/v1/live-trunk-stats/report`).
- If the URL or token is unset it does nothing.

What each field really is:

| Field | Value sent | Why |
|---|---|---|
| `cps_1m` | The trunk's call count in the current 1-second window | The only per-trunk number kamcmd gives cheaply. It is an instantaneous sample, not a one-minute rate |
| `active_channels` | Always `0` | Kamailio dialogs carry no customer-trunk id. Needs a valued dialog profile in `kamailio.cfg` (TODO in the file header) |
| `registered` | `null` | Trunks are IP-authenticated; there is no registration |
| `asr_5m` | `null` | ASR comes from CDRs, which the SBC does not have |
| `customer_id` | `0` (sentinel) | The sidecar has no database. The API resolves the customer from `trunk_id` |

## Metrics

Both exporters serve a cached text body. The HTTP handler never calls Kamailio or FreeSWITCH. On a read failure they keep the last good values and set the `*_scrape_ok` gauge to 0.

### `:9103` — FreeSWITCH (`ops_metrics.py`, FS role)

| Series | Type | Meaning |
|---|---|---|
| `freeswitch_channels_active{freeswitch_node,direction,on_net}` | gauge | Live channels by direction and on-net flag |
| `freeswitch_calls_bridged{freeswitch_node}` | gauge | Bridged calls derived from channels |
| `freeswitch_channels_total{freeswitch_node}` | gauge | All live channels |
| `freeswitch_calls_active{freeswitch_node}` | gauge | `show calls count` |
| `freeswitch_sessions_total{freeswitch_node}` | counter | "sessions since startup" from `status`. Use `rate()` for CPS |
| `freeswitch_channel_max_age_seconds{freeswitch_node}` | gauge | Age of the oldest live channel |
| `freeswitch_channels_stale{freeswitch_node}` | gauge | Channels older than `OPS_METRICS_STALE_SECONDS` (7200) |
| `freeswitch_calls_active_peak`, `freeswitch_channels_peak` | gauge | Maximum over the trailing `OPS_METRICS_PEAK_WINDOW` (30 s), sampled every `OPS_METRICS_PEAK_INTERVAL` (2 s) |
| `freeswitch_esl_scrape_ok{freeswitch_node}` | gauge | 1 = last poll worked |

- Main poll: `show channels as json` every `OPS_METRICS_INTERVAL` (10 s).
- The peak gauges exist because a 10 s sample misses short bursts. Do not set the window below about 20 s: it must cover the 15 s scrape interval.
- A fleet sum of per-node peaks is an upper bound, not the true coincident peak.
- `freeswitch_node` comes from `FREESWITCH_NODE`, which compose sets from `FS_NODE_ID`.
- These two series replace `mod_prometheus`, which failed to build on the media VMs.

### `:9104` — FS dispatcher state (`fsdisp_metrics.py`, SBC role)

| Series | Meaning |
|---|---|
| `fs_dispatcher_disabled{fs_ip}` | 1 only when the group-1 destination's state is `D` (admin-disabled = maintenance). Inactive (`I`, probe-down) is 0: that is a failure, not maintenance |
| `fsdisp_scrape_ok` | 1 when the last `dispatcher.list` parse found at least one group-1 destination |

It has no poll loop. The carrier poller pushes the group-1 rows it already parsed, so this adds no kamcmd calls. `zone` and `reporting_instance` labels are added by vmagent, not here.

Scrape configs: `docker/vmagent/scrape-media.yml` (target `127.0.0.1:9103`), `docker/vmagent/scrape-sbc.yml` (job `fsdisp`, target `127.0.0.1:9104`).

## How each VM runs it

| | SBC | Media | Services |
|---|---|---|---|
| Compose file | `docker-compose.sbc.yml` | `docker-compose.media.yml` | `docker-compose.services.yml` |
| Service / container | `carrier-monitor` / `voip-carrier-monitor` | `ops-agent` / `voip-ops-agent` | `ops-agent` / `voip-ops-agent` |
| Network | Bridge | Host (FreeSWITCH's ESL is on the host loopback) | Bridge (`services-network`) |
| `:8710` | Published on the VM | Bound directly on the VM | Published on the VM |
| Metrics port | `127.0.0.1:9104` published loopback-only | `:9103`, bound `0.0.0.0` by default (`OPS_METRICS_BIND`) | none |
| Kamailio ctl socket | Named volume `kamailio_ctl` at `/var/run/kamailio`, read-write | none | none |
| Other mounts (all read-only) | `/var/run/docker.sock`, `/opt/revup`, `/var/log/journal`, `/etc/machine-id` | same | same |
| Limits | 0.5 CPU, 128 MB | same | same |

Why it is built this way:

- **The ctl socket mount is read-write.** Connecting to a unix socket needs write access to the socket inode. A read-only mount makes `connect()` fail.
- **The container runs as root.** The ctl socket is mode 0600 owned by `kamailio`, and `docker.sock` is `root:docker`.
- **`docker.sock` is mounted `:ro`.** That does not restrict the Docker API. The real control is that the catalog holds no mutating docker verb.
- **No `depends_on`.** See the rules above.

## Environment

All have defaults; a missing variable never crashes the agent. Templates: `.env.sbc.example`, `.env.media.example`, `.env.services.example`.

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `OPS_AGENT_TOKEN` | unset (all `/run` → 401) | API | Bearer token. Must match the console's |
| `OPS_AGENT_PORT` / `OPS_AGENT_BIND` | `8710` / `0.0.0.0` | API | Listener |
| `OPS_AGENT_ROLE` | auto-detect | catalog | `sbc`, `fs` or `services` |
| `OPS_REPO_PATH` | `/opt/revup` | `host.git_head`, drain status | Repo checkout path |
| `OPS_HEALTHZ_URL`, `SBC_INTERNAL_IP` | see drain section | `sbc.drain_status` | Healthz probe target |
| `KAMCMD_SOCKET_PATH` (catalog), `KAMCMD_SOCKET` (poller, feeder), `KAMCMD_BIN` | `/var/run/kamailio/kamailio_ctl`, `unix:` + that, `kamcmd` | kamcmd callers | Note the two different variable names |
| `ESL_HOST` / `ESL_PORT` / `ESL_PASSWORD` | `127.0.0.1` / `8021` / FreeSWITCH's stock default | ESL client | Compose maps `OPS_AGENT_ESL_HOST` / `OPS_AGENT_ESL_PORT` onto the first two. The password must match FreeSWITCH's |
| `SBC_ID` | `unknown-sbc` | poller, feeder | Identity in reports. Must be unique per SBC |
| `CARRIER_STATUS_URL` / `CARRIER_STATUS_TOKEN` | unset | poller | Where and how to report |
| `POLL_INTERVAL` / `EVENT_CHECK_INTERVAL` | `15` / `3` | poller | Heartbeat and event check, seconds |
| `BACKOFF_BASE` / `BACKOFF_MAX` | `5` / `120` | poller, feeder | Backoff on POST failures |
| `HTTP_CONNECT_TIMEOUT` / `HTTP_READ_TIMEOUT` | `5` / `10` | poller, feeder | Report POST timeouts |
| `LIVE_TRUNK_STATS_URL` / `_TOKEN` / `_INTERVAL` | unset / unset / `15` | feeder | Unset URL or token = feeder off |
| `LIVE_TRUNK_MAX_ROWS` | `5000` | feeder | Cap on rows per report |
| `FREESWITCH_NODE` | OS hostname | `:9103` | The `freeswitch_node` label |
| `OPS_METRICS_PORT` / `_BIND` / `_INTERVAL` / `_ESL_TIMEOUT` | `9103` / `0.0.0.0` / `10` / `5` | `:9103` | Exporter listener and poll |
| `OPS_METRICS_STALE_SECONDS` / `_PEAK_INTERVAL` / `_PEAK_WINDOW` | `7200` / `2` / `30` | `:9103` | Stale threshold and peak sampler |
| `OPS_FSDISP_PORT` / `OPS_FSDISP_BIND` | `9104` / `0.0.0.0` | `:9104` | Exporter listener (compose publishes it on loopback only) |
| `CANARY_DEST` / `CANARY_POLL_SECONDS` / `SBC_PROXY_IP` | `+16174544217` / `30` / `127.0.0.1` | `call.canary` | Test DID, poll budget, SBC target |
| `LOG_LEVEL` | `INFO` | all | |

## Tests

Four offline files in this directory. They need no Kamailio, FreeSWITCH, journal or network: the execution primitives are monkeypatched to capture the argv they would run.

| File | Proves |
|---|---|
| `test_ops_write_commands.py` | Every write id is in the catalog and flagged; exact argv per builder; validators reject bad input; role gating; the blocklist passes for the real catalog and fires for a planted bad entry |
| `test_ops_journalctl_units.py` | `KNOWN_UNITS` matches the unit files the installers ship (`scripts/backup/systemd`, `scripts/fs-watchdog/systemd`, `scripts/vmalert-pager/systemd`); injection attempts rejected; the image and all three compose files keep the journal mounts; `KNOWN_CONTAINERS` names only containers compose uses |
| `test_ops_metrics.py` | The `:9103` metric contract: ages, stale count, peaks, fail-open behaviour, exact exposition lines |
| `test_fsdisp_metrics.py` | The `:9104` contract: `D` → 1 only, label extraction, fail-open, and that the shared parse leaves the carrier report unchanged |

How they run:

- They import the modules by bare name, so run them **from `docker/carrier-monitor/`**.
- Each works under pytest or as a plain script (`python3 test_<name>.py`, exit code 1 on failure).
- **CI does not run them.** `.github/workflows/ci.yml` runs `pytest tests`, the Lua harnesses and the pager script only. The image build does byte-compile every module (`py_compile` in the Dockerfile), and the blocklist runs on every agent start.

## Adding a command

1. Add one entry to `CATALOG` with `_sbc(...)`, `_fsr(...)` or `_host(...)`, and `mutating=True` if it changes anything.
2. Write its builder: validate every param with the existing validators, then return `_run_argv([...], t)` or `_run_esl("fixed verb", t)`.
3. If the builder needs params, add a representative set to `_AUDIT_PARAMS` so the import-time scan can render it.
4. A write verb must have an undo that is itself a catalog verb. Say what the undo is in the comment above it.
5. For a kamcmd write, scan stdout with `_kamcmd_fault()` before reporting success.
6. Add tests in `test_ops_write_commands.py` (exact argv, each rejection, role gate).
7. Update the catalog tables in this guide and the counts in `PRODUCTION_ARCHITECTURE.md` §10.3.
8. The console side must also learn the new id. That code is not in this repo.

## Known issues

Found while writing this guide (2026-12-22). None is fixed here.

- **`call.canary` has no SBC target on media VMs.** It reads `SBC_PROXY_IP` from the agent's own environment and defaults to `127.0.0.1`. The `ops-agent` service in `docker-compose.media.yml` does not pass `SBC_PROXY_IP`, so as committed the canary dials `127.0.0.1:5060`. Whether a VM's own `.env` or override changes that was not checked.
- **"Read-only" comments are out of date.** The headers of the `Dockerfile`, `ops_api.py`, `ops_agent.py` and all three compose files still describe a read-only API. The catalog has had write verbs since the maintenance tooling was added.
- **`fsdisp_metrics.py` mentions an `fs.drain` verb.** No such command exists; FS drain is `kamcmd.dispatcher.set_state`.
- **Two names for the ctl socket variable.** `ops_commands.py` reads `KAMCMD_SOCKET_PATH` (a path); the poller and feeder read `KAMCMD_SOCKET` (a `unix:` URL). Overriding one does not change the other.
- **Comment says "real groups are 1..5".** `dispatcher.list` now uses groups up to 13. The accepted range (1–64) is fine; only the comment is stale.
- **`KNOWN_CONTAINERS` is behind the compose files.** `voip-vm-forwarder`, `voip-tts`, `voip-vmagent`, `voip-victoriametrics` and the exporters cannot be tailed.

## History

- PR #8: the carrier poller (`carrier_monitor.py`), SBC only.
- Later: the same image became the ops-agent, with the command API on all three roles.
- 2026-09-03/04: maintenance drain verbs (`sbc.drain`, `sbc.restore`, `sbc.drain_status`) LIVE (date from the root guide).
- Later additions, dates not recorded in this directory: write verbs and canary, `:9103` exporter and peak gauges, `:9104` exporter, live trunk feeder, `host.journalctl` with the `revup-*` units.
