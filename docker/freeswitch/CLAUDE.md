# FreeSWITCH image and runtime

The media server: a pinned, patched FreeSWITCH build that runs as a B2BUA on every media VM and executes the Lua call logic.

## Start here

**What it does**

- Receives calls from the zone's active Kamailio SBC on the `internal` sofia profile (port 5080).
- Runs Lua (`docker/freeswitch/scripts/`) to look the number up in the zone-local PostgreSQL replica and route the call.
- Sends the outbound leg from the `external` profile (port 5090) to the zone's signaling ILB VIP, which leads to the active SBC and on to a carrier.
- Relays RTP for bridged calls. Terminates media itself only for voicemail deposits and the Visual IVR.
- Posts one JSON CDR per call leg to the East API (`/v1/cdrs/ingest`).
- Runs on 6 nodes: FS-1 (active) and FS-2 (hot standby) in East, West and Central. LIVE since 2026-08-31.

**Key files**

| Path | What it is |
|---|---|
| `docker/freeswitch/Dockerfile` | Two-stage build. Pins FreeSWITCH and four libraries to exact commits, applies `docker/freeswitch/patches/`. |
| `docker/freeswitch/patches/0001-rcf-rtp-quality-v1.patch` | RFC 3550 loss and jitter measurement. Valid only for FreeSWITCH `0a54a48`. |
| `docker/freeswitch/entrypoint.sh` | Loopback-IP helper. Copied into the image but **never executed** (see [Entrypoint and startup](#entrypoint-and-startup)). |
| `docker-compose.media.yml` | The media VM stack: `freeswitch`, `ops-agent`, `vm-forwarder`, `vmagent`, `node-exporter`, `redis`. |
| `.env.media.example` | Template for `/opt/revup/.env` on a media VM. |
| `docker/freeswitch/conf/` | XML configuration, bind-mounted. Guide: `docker/freeswitch/conf/CLAUDE.md`. |
| `docker/freeswitch/scripts/` | Lua call logic and prompts, bind-mounted. Guide: `docker/freeswitch/scripts/CLAUDE.md`. |
| `docker/freeswitch/lab/` | Acceptance lab for the quality patch. Guide: `docker/freeswitch/lab/README.md`. |

**Commands** (single lines; on a VM the repo is `/opt/revup`; the owner runs anything that touches production)

| Task | Command |
|---|---|
| Run a `fs_cli` command | `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "sofia status"'` |
| Live calls | same wrapper with `-x "show calls count"` |
| Running build | same wrapper with `-x "version"` (fleet: 1.11.2-dev, git `0a54a48`) |
| Is the patch in the image | `sudo docker exec voip-freeswitch sh -c 'grep -ac in_seq_expected /usr/local/freeswitch/lib/libfreeswitch.so*'` (1 or more) |
| Voicemail mounts present | `sudo docker exec voip-freeswitch sh -c 'grep " /dev/shm/vm " /proc/self/mounts; ulimit -c; test -r /run/revup/vm_ingest.header && echo header-ok'` |
| Deploy a Lua or prompt change | `cd /opt/revup && sudo git pull` (next call uses it; no restart) |
| Deploy an XML change | `git pull`, then `reloadxml`, then the module reload it needs: `docker/freeswitch/conf/CLAUDE.md` |
| Rebuild the image (about 5 min, drops this node's calls) | `sudo docker compose -f docker-compose.media.yml build freeswitch`, then the full restart in `docs/agents/GOTCHAS.md` Gotcha 14 |
| Rebuild a sidecar only | `sudo docker compose -f docker-compose.media.yml up -d --no-deps --build ops-agent` |
| Patch unit test (any machine) | `sh docker/freeswitch/lab/unit/run_unit.sh` |

**Rules**

| Rule | Why |
|---|---|
| Never start FreeSWITCH with `-nonat`. | It turns off `ext-rtp-ip` / `ext-sip-ip`; SDP then carries private IPs and the carrier sends RTP nowhere (Gotcha 7). |
| Never unpin the build or delete the patch step. | An unpinned rebuild of `east-fs-2` on 2026-09-23 produced 1.11.4-dev against a 1.11.2-dev fleet. Without the patch the API silently falls back to wrong loss numbers (Gotcha 13). |
| Never run `up -d` on a media VM after the `freeswitch` service definition changed, unless you mean to drop calls. | It recreates the container. Use `up -d --no-deps <sidecar>` for sidecars (Gotcha 14). |
| No sidecar may have `depends_on: freeswitch`. | Compose would pull FreeSWITCH into the sidecar's up-set and recreate it. |
| After a container stop, run `sudo killall -9 freeswitch` before starting again. | With host networking the old process can keep the ports (Gotcha 2). |
| Keep `ulimits.core: 0`. | Plaintext voicemail audio is in process memory; a core dump would write it to disk. |
| Never add `rtp-timer-name` to a sofia profile. | It would change RTP pacing on every relayed RCF and trunk leg. Legs that need a timer set it per call ([Key Gotchas](#key-gotchas) 13). |
| Upgrade order: bump the ARGs, regenerate the patch, rebuild one FS-2, test, then roll. | FS-2 carries no calls while FS-1 is healthy. |

**Read next**

| Task | Read |
|---|---|
| Change routing, a product handler, a CDR variable | `docker/freeswitch/scripts/CLAUDE.md` |
| Change a sofia profile, the dialplan, a module, CDR posting, an ACL | `docker/freeswitch/conf/CLAUDE.md` |
| Set or look up an environment variable | `docs/agents/ENVIRONMENT.md` → "Media VMs" |
| Deploy, restart, roll back | `docs/agents/DEPLOY.md`, `docs/agents/GOTCHAS.md` (Gotchas 1, 2, 13, 14, 17) |
| SIP lessons that span Kamailio and FreeSWITCH | `docs/agents/TELEPHONY.md` |
| Bump the FreeSWITCH commit or touch the patch | [Quality patch v1](#quality-patch-v1), `docker/freeswitch/lab/README.md` |
| FS-1 / FS-2 failover | [High availability](#high-availability), `docs/FS_MEDIA_HA_RUNBOOK.md` |
| Voicemail or IVR set-up on a node | [Operator steps](#operator-steps-per-fs-node) |

## Where it sits

```
carrier -> zone NLB VIP -> ACTIVE Kamailio SBC -> FS-1 internal profile :5080   (FS-2 only while FS-1 is down)
                                                    |  Lua: lookup on the zone-local PG replica
FS external profile :5090 -> zone signaling ILB VIP :5060 -> ACTIVE SBC -> carrier trunk -> PSTN
```

- Each zone is self-contained: 2 SBCs, 2 media VMs running this image, 1 PG replica (East reads the primary).
- The API, UI, Homer and the PG primary are East-only. FreeSWITCH writes nothing to the database: CDRs and voicemail deposits go to the East API over HTTP.
- Full inventory: `PRODUCTION_ARCHITECTURE.md` §2 and `docs/agents/GCP.md`.
- This branch (`RCF-V1`) builds no UCaaS modules (conferencing, WebRTC, mod_voicemail). The UCaaS stack lives on the `unified` branch.

## Image build

Source of truth: `docker/freeswitch/Dockerfile`.

**Stage 1, builder (`debian:bookworm`)**

| Step | Detail |
|---|---|
| Pinned sources | `FREESWITCH_REF=0a54a48f3762ddb7ac9c263b7800f6da09fda3dd`, `LIBKS_REF=b756a6d…`, `SOFIA_SIP_REF=7333682…`, `SPANDSP_REF=0c7bceb…`, `SIGNALWIRE_C_REF=d1d524c…`. Fetched by SHA. libks is a full clone because cmake reads its version from git tags. |
| Library builds | libks, sofia-sip (`--disable-stun`), spandsp, signalwire-c, each installed to `/usr`. |
| Patch | `COPY patches/` then `git apply --check && git apply` per file, `|| exit 1`. Placed after the library builds so a patch edit recompiles only FreeSWITCH. |
| Module selection | `sed` on `build/modules.conf.in`: see the table below. |
| Configure | `--prefix=/usr/local/freeswitch --with-lua=lua5.3`. |
| Lua rocks | `luasocket`, `redis-lua`, `luasql-postgres`. (`lua-hiredis` is not used: Lua 5.1/5.3 API mismatch.) |

| Built | Explicitly not built |
|---|---|
| mod_commands, mod_dptools, mod_db, mod_hash, mod_httapi, mod_curl, mod_http_cache, mod_opus, mod_g729, mod_amr, mod_spandsp, mod_dialplan_xml, mod_sofia, mod_loopback, mod_event_socket, mod_cdr_csv, mod_json_cdr, mod_sndfile, mod_native_file, mod_shout, mod_local_stream, mod_tone_stream, mod_lua, mod_console, mod_logfile, mod_say_en, mod_xml_curl | mod_conference, mod_av, mod_png, mod_verto, mod_rtc, mod_voicemail, mod_callcenter, mod_valet_parking, mod_spy. mod_prometheus was removed (it failed to build); its two series come from the `ops-agent` exporter on :9103. |

Built is not loaded. What loads at start is decided by `docker/freeswitch/conf/autoload_configs/modules.conf.xml`: mod_httapi, mod_http_cache and mod_local_stream are built but not loaded (see `docker/freeswitch/conf/CLAUDE.md` → "modules.conf.xml").

**Stage 2, runtime (`debian:bookworm-slim`)**

- Copies `/usr/local/freeswitch`, the four shared libraries (from `/usr/lib` and the arch directory, so AMD64 and ARM64 both work) and the luarocks trees.
- Adds runtime packages. `curl`, `openssl` and `iproute2` matter to the Lua: voicemail deposits use `curl`, the outage spool uses `openssl cms`.
- Copies `docker/freeswitch/conf/` (not `docker/freeswitch/conf/lang/`) and `scripts/` into the image. In production both are replaced by bind mounts.
- Sets `LUA_PATH` / `LUA_CPATH` for Lua 5.3.
- No `USER`: FreeSWITCH runs as root in the container.

## Entrypoint and startup

| Fact | Detail |
|---|---|
| Image `ENTRYPOINT` | `/usr/local/freeswitch/bin/freeswitch` directly (`docker/freeswitch/Dockerfile:382`). |
| `CMD` | `-nf -conf /usr/local/freeswitch/conf -log /var/log/freeswitch -db /var/lib/freeswitch/db -scripts /usr/local/freeswitch/scripts`. `-nf` = foreground, required for Docker. |
| `entrypoint.sh` | Adds `EXTERNAL_SIP_IP/32` to `lo`, then `exec`s FreeSWITCH. It is the "hairpin" fix: GCE will not deliver a packet a VM sends to its own public IP. Copied to `/usr/local/freeswitch/entrypoint.sh` (`Dockerfile:373`). |
| Is it active | **No.** The image entrypoint is the binary, and no compose file sets `entrypoint:` or `command:` for the `freeswitch` service. The script is never executed, so the image does not put the public IP on `lo`. |
| Unverified | Whether the media VMs carry the public IP on `lo` by some other means (a host-level `ip addr`). Nothing in the repo does it. Check on a node with `ip addr show lo`. |
| Does anything need it | Not in the multi-VM topology as coded: FreeSWITCH sends SIP to the SBC's VPC addresses, never to its own public IP. It mattered when Kamailio and FreeSWITCH shared one VM. |
| To activate it | Add `entrypoint: ["/usr/local/freeswitch/entrypoint.sh"]` to the `freeswitch` service (CMD flags pass through via `"$@"`). `NET_ADMIN` is already granted. That is a service-definition change: it recreates FreeSWITCH. |
| Per-start housekeeping | Lives in `docker/freeswitch/scripts/startup.lua` (mod_lua startup script), because that deploys with `git pull`. Example: the `/dev/shm/vm` sweep. |
| Verizon MTU route | Not on FreeSWITCH. The `mtu lock 1400` route lives on the SBCs only; FS sends SIP to the SBC and only small RTP toward Verizon (`docs/VERIZON_IPSEC_TRUNKS_PLAN.md` §3.4). |

The Dockerfile comment "Start FreeSWITCH via entrypoint" above the `ENTRYPOINT` line is wrong; the line below it is what runs.

## Compose service

Source of truth: `docker-compose.media.yml`, service `freeswitch` (container `voip-freeswitch`).

| Setting | Value | Why |
|---|---|---|
| `network_mode` | `host` | The RTP range is 16384-49151 (32K ports), which Docker port mapping cannot handle; no NAT layer on SIP or RTP. |
| `cap_add` | `NET_ADMIN`, `SYS_NICE` | Loopback IP (if the entrypoint is ever enabled); real-time scheduling. |
| Limits | 8 CPU / 16G, reservations 4 CPU / 8G | |
| `ulimits` | `nofile` 65536, `core` 0 | `core 0` is deliberate, see Rules. Re-enable only temporarily, in a window, for crash triage. |
| Health check | `fs_cli -p $ESL_PASSWORD -x 'sofia status' \| grep -q RUNNING`, every 30 s, timeout 10 s, start period 45 s, 3 retries | Defined in compose, not the Dockerfile, so the password can be injected (Gotcha 1). |
| `restart` | `unless-stopped` | |

**Volumes and mounts**

| Mount | Target | Purpose |
|---|---|---|
| `./docker/freeswitch/conf` | `/usr/local/freeswitch/conf` | XML config from the checkout. |
| `./docker/freeswitch/scripts` | `/usr/local/freeswitch/scripts` | Lua and prompts from the checkout. A `git pull` is live on the next call. |
| `freeswitch_logs` (volume) | `/var/log/freeswitch` | Logs and on-disk CDRs (`json_cdr/`). |
| `./secrets/fs-voicemail` (read-only) | `/run/revup` | Holds `vm_ingest.header` (one line `X-Ingest-Secret: <value>`, root 0600) and `vm_spool_recipients.pem` (public certificates). The directory is mounted, not the file, so a node without the secret still starts and a file added later is seen without a recreate. Git-ignored. |
| `ivr_prompts` (volume) | `/var/lib/crag/ivr-prompts` | Visual IVR prompt cache, `<sha256>.wav`. Safe to delete; refilled per call. |
| `vm_spool` (volume) | `/var/lib/crag/vm-spool` | Voicemail sealed during an East outage. Ciphertext and routing metadata only. Shared with `vm-forwarder`. |
| tmpfs | `/dev/shm/vm` (`size=512m,mode=0700,noexec,nosuid,nodev`) | The only place plaintext voicemail audio is written. The Lua refuses to record unless this is a real tmpfs mount. 512m is about 100 concurrent 300 s recordings and counts against the 16G limit. |

Adding or changing a mount needs a container recreate, not an image rebuild.

**Other services in the same file**

| Service | Role | Notes |
|---|---|---|
| `ops-agent` | Read-only NOC command API (:8710) and the ESL metrics exporter (:9103) | Host network. Guide: `PRODUCTION_ARCHITECTURE.md` §10.3. |
| `vm-forwarder` | Replays sealed voicemail from `vm_spool` to the East API | Host network, read-only root, no capabilities. Guide: `docker/vm-forwarder/CLAUDE.md`. |
| `vmagent`, `node-exporter` | Metrics | `docs/agents/OBSERVABILITY.md`. |
| `redis` | Bridge network, port 6379 published to the host | FreeSWITCH reaches it at `127.0.0.1:6379`. The inbound router does not use it. |

## Variables the code reads

Per-VM values, required flags and "what breaks if wrong" are in `docs/agents/ENVIRONMENT.md` → "Media VMs". This table is only how the code parses each one.

| Variable | Read by | Default in code | Parse rule |
|---|---|---|---|
| `EXTERNAL_SIP_IP`, `EXTERNAL_RTP_IP` | `docker/freeswitch/conf/freeswitch.xml` `exec-set` | `auto-nat` | Must be set in production: `auto-nat` resolves to a private address. |
| `SBC_PROXY_IP` | `freeswitch.xml` and Lua `os.getenv` | `127.0.0.1` | |
| `SBC_PROXY_IP_FAILOVER` | same | value of `SBC_PROXY_IP` | |
| `HOMER_IP`, `HEP_CAPTURE_ID` | `freeswitch.xml` | `127.0.0.1`, `200` | Capture id is per zone: `docker/homer/CLAUDE.md`. |
| `DB_HOST` `DB_PORT` `DB_NAME` `DB_USER` `DB_PASS` | `docker/freeswitch/scripts/lib/db_client.lua`, `freeswitch.xml` | `postgres`, `6432`, `voip`, `freeswitch`, a placeholder | The compose file passes no default for `DB_HOST` or `DB_PASS`. |
| `API_HOST`, `API_PORT` | `freeswitch.xml` (json_cdr, xml_curl), `docker/freeswitch/scripts/lib/vm_deposit.lua` | `api`, `8000` | |
| `ESL_PASSWORD` | `freeswitch.xml` | the well-known FreeSWITCH default | Always set it. |
| `FS_ZONE` | Lua | `east` | Must be `east`, `west` or `central`; anything else logs a WARNING and uses `east`. |
| `FS_NODE_ID` | Lua | empty → `<FS_ZONE>-fs` | Becomes the `fs_node` channel variable (Gotcha 17). |
| `BRIDGE_PROGRESS_TIMEOUT` | Lua | `10` | Not a number or below 1 → 10; floored to an integer. |
| `RCF_FROM_PASSTHROUGH` | `docker/freeswitch/scripts/inbound_router.lua` | off | On only for `on`, `true` or `1` (trimmed, any case). |
| `API_CALLING_ENABLED` | `inbound_router.lua`, `api_outbound.lua`, `outbound_api.lua` | off | On only for exactly `true` (trimmed, any case). |
| `IVR_ENABLED` | `inbound_router.lua` | off | Same rule as `API_CALLING_ENABLED`. |
| `TEST_MODE` | Lua | off | Exactly `true` plays a tone instead of bridging to a carrier. Keep off. |
| `REDIS_HOST`, `REDIS_PORT` | `docker/freeswitch/scripts/lib/redis_client.lua`, `redis_cps.lua` | `127.0.0.1`, `6379` | `freeswitch.xml` defaults `redis_host` to `redis`; nothing reads that global. |

Every variable is read from the container environment, so a change needs a container recreate. The flags that default to off need no recreate to stay off: an unset variable reads as off.

## Network ports

| Port | Protocol | Purpose |
|---|---|---|
| 5080 | UDP/TCP | `internal` profile. Receives from Kamailio. |
| 5090 | UDP/TCP | `external` profile. Sends outbound legs to Kamailio. |
| 8021 | TCP | Event Socket. ACL `event_socket` (loopback and RFC 1918). |
| 16384-49151 | UDP | RTP. |
| 9103 | TCP | ESL metrics exporter (`ops-agent`, not FreeSWITCH itself). |
| 8710 | TCP | `ops-agent` command API. VPC-internal only. |
| 9105 | TCP (loopback) | `vm-forwarder` metrics. |

The Dockerfile also `EXPOSE`s 5060 and 5081. Nothing listens on them: no profile binds 5060 and TLS is off.

## High availability

LIVE in all 3 zones since 2026-08-31. The mechanism lives in Kamailio; this section is what it means for a FreeSWITCH node.

| Fact | Detail |
|---|---|
| Selection | Kamailio dispatcher group 1, algorithm 8 (priority): FS-1 = 10, FS-2 = 5. FS-2 gets no new calls while FS-1 answers OPTIONS. |
| Detection | 3 failed OPTIONS probes at 5 s intervals mark FS-1 down. Failback is automatic. |
| FS-2 state | Fully hot: same image, same config, sofia up, DB connected. It is a machine-image clone of its FS-1; only `.env` differs (`FS_NODE_ID`, public IP). |
| In-dialog requests | A `;fsn=1/2` Record-Route marker sends them to the FS that owns the call, even across an SBC flip. |
| A node dies | Its calls drop: the media is on that node. New calls go to the other node. |
| Watchdog | `revup-fs-watchdog.timer` on every media VM (`scripts/fs-watchdog/`) pages on container death or an unresponsive ESL. |
| Known gap | The API's ESL client is pinned to East FS-1 (`FREESWITCH_ESL_HOST`). ESL tools fail while East FS-1 is down (`PRODUCTION_ARCHITECTURE.md` §12 #3). |
| Drill log | `docs/FS_MEDIA_HA_RUNBOOK.md` is the runbook. Its drill log is empty: treat timings as design behaviour. |

Design detail: `docker/kamailio/CLAUDE.md` and `docs/agents/TELEPHONY.md`.

## Key Gotchas

Numbers are stable; other files cite them ("`docker/freeswitch/CLAUDE.md` gotcha 13"). The platform-wide numbered list is `docs/agents/GOTCHAS.md`; where a row is the same lesson, it says so.

| # | What breaks | The rule | Detail lives in |
|---|---|---|---|
| 1 | Anyone who can reach :8021 controls the switch. | Set `ESL_PASSWORD`. The built-in default is publicly known. | `docs/agents/ENVIRONMENT.md` |
| 2 | FreeSWITCH aborts at start with a CRIT error. | mod_local_stream stays unloaded: it has no local config, and `xml_curl` cannot serve one at start. Hold music is `silence_stream://-1`. | Gotcha 6; `docker/freeswitch/conf/CLAUDE.md` |
| 3 | A module is "missing" although the Dockerfile enables it. | mod_httapi and mod_http_cache are built but their `<load>` lines are commented. To enable: uncomment and provide a local config. | `docker/freeswitch/conf/CLAUDE.md` → "modules.conf.xml" |
| 4 | One-way audio; private IPs in SDP. | Both profiles keep `local-network-acl=loopback.auto` and `apply-nat-acl=rfc1918.auto`. | Gotcha 9; `docker/freeswitch/conf/CLAUDE.md` |
| 5 | Outbound Via and Contact carry a private address. | Two profiles: `internal` receives, `external` sends. | Gotcha 8; `docker/freeswitch/conf/CLAUDE.md` |
| 6 | `require()` of a library fails inside mod_lua. | Scripts prepend luarocks paths and load local modules with `loadfile()`. | Gotcha 10; `scripts/CLAUDE.md` → "mod_lua Module Loading Workaround" |
| 7 | Intermittent call failures from Redis inside mod_lua. | No Redis in `inbound_router.lua`. Calls route on PostgreSQL only. | `scripts/CLAUDE.md` |
| 8 | Calls cut at about 81 s or 108 s. | The only per-call session-timer knob mod_sofia reads is the channel variable `sofia_session_timeout`; the routers `set` it to 1800 on the A-leg before any answer. The `sip-session-timeout` profile params and the `sip_session_timeout` dial-string variables are inert. | `docker/freeswitch/conf/CLAUDE.md` → "Session timers"; `docs/agents/TELEPHONY.md` |
| 9 | Double-counted or missing billing rows. | `log-b-leg=true`: every B-leg posts a CDR, and only carrier dial strings carry the per-leg `[cdr_*]` block. Never `export` or `set` those on the A-leg. | `scripts/CLAUDE.md` → "CDR A/B leg split"; `docker/freeswitch/conf/CLAUDE.md` → "json_cdr.conf.xml" |
| 10 | Corrupted Contact (`sip:gw+carrier_primary@…`). | Bridge with `sofia/external/<dest>@<sbc>:5060`, never `sofia/gateway/…`. | `scripts/CLAUDE.md` |
| 11 | A toll-free call leaves on a long-distance trunk, or is stranded. | 8YY destinations use only `tollfree` rows of `carrier_trunks` and fail closed. There is no attempt cap. | `scripts/CLAUDE.md` → "lib/term_trunks.lua" |
| 12 | Trunk and API 8YY calls behave differently from RCF. | All three share `docker/freeswitch/scripts/lib/term_trunks.lua`. Trunk and API fail closed on every miss; RCF's legacy fallback fails open. | same |
| 13 | A jitter buffer that grows without bound, or a silence detector that stops counting. | Neither profile sets `rtp-timer-name`, so RTP reads are paced by packet arrival. That is right for relayed legs. Legs that terminate media set `rtp_timer_name=soft` and `jitterbuffer_msec=60:200` per call, before the answer: `docker/freeswitch/scripts/lib/vm_box.lua` (voicemail) and `docker/freeswitch/scripts/lib/media_leg.lua` (IVR). Never set the profile param. | below |

**Gotcha 13, how to check on a node:** an RCF CDR in `/var/log/freeswitch/json_cdr` has no `rtp_use_timer_name`; a voicemail or IVR CDR has `rtp_use_timer_name=soft`. Source basis (pinned ref): mod_sofia has no default for the timer name; `switch_rtp.c` logs "Not using a timer" for such sessions.

## Quality patch v1

`docker/freeswitch/patches/0001-rcf-rtp-quality-v1.patch`. LIVE in the fleet image. Contract: `docs/CALL_QUALITY_ACCURACY_PLAN.md` section A (variables), B (how the API scores them), G.3 (lab).

**Why it exists.** FreeSWITCH's own `rtp_audio_in_mos`, `_quality_percentage` and `_flaw_total` are not a usable loss or quality measure: `do_mos()` scores zero inbound RTP as 4.50 and counts CNG, autoflush and DTMF as flaws. The patch adds a correct measurement beside them and changes none of them.

**What it changes** (3 files, 178 added lines, none removed)

| File | Change |
|---|---|
| `src/include/switch_types.h` | 10 fields appended to `switch_rtp_numbers_t`. Safe because every module is compiled from the same tree in this Dockerfile. |
| `src/switch_rtp.c` | `qt_track()`: RFC 3550 A.1 sequence accounting and RFC 3550 6.4.1 interarrival jitter. Called after `stats.inbound.packet_count++` on the normal read path (after SRTP unprotect, outside the `PROXY_MEDIA` guard, so trunk calls are measured) and in the autoflush loop. |
| `src/switch_core_media.c` `set_stats()` | Exports the new variables, audio only. |

Tracker rules worth knowing:

- An SSRC change or a sequence jump of 3000 or more starts a new epoch. It is not loss.
- A packet up to 99 behind is late or reordered. A duplicate of the highest sequence counts as reordered, not received.
- Jitter uses the 8 kHz RTP clock only, excludes RFC 2833, and skips the first 50 samples of each epoch.
- Arrival time is the kernel receive timestamp (`ioctl(SIOCGSTAMP)`), with `switch_micro_time_now()` as fallback. A clock change between two packets resets the jitter reference.
- `seq_lost` = packets that never reached FreeSWITCH's socket read. Autoflush discards count as received.

**Channel variables added** (strings, set at hangup, audio media only)

| Variable | Type | Present when |
|---|---|---|
| `rtp_audio_in_qpatch` | `"1"` | patched image |
| `rtp_audio_in_seq_expected` / `_seq_received` / `_seq_lost` | packets | patched |
| `rtp_audio_in_seq_loss_events` | forward gaps (loss bursts) | patched |
| `rtp_audio_in_seq_reordered` | late and duplicate packets | patched |
| `rtp_audio_in_seq_epochs` | 0 = no RTP ever; 1 + SSRC changes | patched |
| `rtp_audio_in_rfc3550_jitter_avg_ms` / `_jitter_max_ms` | `%0.2f` ms | patched and at least 51 in-order samples at 8 kHz |
| `rtp_audio_in_rfc3550_clock` | `kernel` or `read` | patched |

No `rtp_audio_in_qpatch` means an unpatched image: the API (`docker/api/src/services/call_quality.py`) falls back to `rtp_audio_in_jitter_loss_rate` and writes jitter NULL. The variables reach the API because `json_cdr` sends every channel variable (`docker/freeswitch/conf/CLAUDE.md` → "json_cdr.conf.xml").

**Rebuild rule**

1. The patch applies only to `FREESWITCH_REF` `0a54a48`. `git apply --check` fails the build if the ref moves.
2. On a ref bump: full clone of the new commit, re-apply the same hunks, `git diff > patches/0001-…`.
3. Re-run the unit test and the full lab on `west-loadtest`.
4. Roll, standby FS first.
5. Never fix a failing apply by deleting the patch step.

**Tests**

| Test | Command | Where |
|---|---|---|
| Tracker unit test | `sh docker/freeswitch/lab/unit/run_unit.sh` | any machine |
| Evaluator self-test | `python3 docker/freeswitch/lab/unit/eval_selftest.py` | any machine |
| Acceptance lab (about 1 h and 2 image builds) | `docker/freeswitch/lab/README.md` | `west-loadtest` only |

**Verify a rebuilt node:** the build log shows `applied /usr/src/fs-patches/0001-rcf-rtp-quality-v1.patch`; the `grep -ac in_seq_expected` command in Start here prints 1 or more; a test call's on-disk CDR carries `"rtp_audio_in_qpatch":"1"`. Rollback is re-tagging the `revup-fs:pre-qpatch` image (plan section H).

## Verizon IPsec termination, FS side

Built 2026-10-30, **dark**: inert until a `carrier='verizon'` row in `carrier_trunks` is enabled (migration 62 seeds them disabled with placeholder IPs). Plan: `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` §7, §8.2, §3.4.

| FS-side change | Why |
|---|---|
| The attempt cap is gone. Every eligible row is tried in priority order; the only bound is 16 rows per zone (`M.CACHE_MAX`). | A cap of four hid every row below the first four, so Verizon at priority 50 would never be reached. |
| Verizon rows get one attempt, to `SBC_PROXY_IP` only (`M.VIP_ONLY_CARRIERS`). | Verizon's replies always land on the active SBC through the zone's `.251` ILB rule. An INVITE sent to SBC-1's direct IP while SBC-1 is standby can never see its reply; Kamailio answers it 503. |

- No sofia profile change, no MTU route, no dial-string change on FreeSWITCH.
- `VERIZON_TRANSPORT=tcp` is SBC-only. The FS-to-SBC leg stays UDP.
- Enable order per zone: migration 62 on the East primary → Verizon Kamailio build on both SBCs → tunnels up → `UPDATE carrier_trunks SET source_ip=<real>, enabled=true WHERE carrier='verizon' …`. FreeSWITCH picks the row up within 60 s, no restart.
- Code and tests: `docker/freeswitch/scripts/CLAUDE.md` → "lib/term_trunks.lua".

## Operator steps per FS node

All 6 nodes, FS-2 first. The owner runs these.

### Encrypted voicemail

No image rebuild: Lua, prompts and compose are bind-mounted or compose-level.

1. `sudo install -d -m 0700 -o root -g root /opt/revup/secrets/fs-voicemail`
2. `sudo sh -c 'umask 077; read -r S; printf "X-Ingest-Secret: %s\n" "$S" > /opt/revup/secrets/fs-voicemail/vm_ingest.header'` then paste the services VM's `INGEST_SHARED_SECRET` and press Enter. This keeps it out of shell history and argv.
3. `sudo stat -c '%a %U:%G' /opt/revup/secrets/fs-voicemail/vm_ingest.header` → `600 root:root`.
4. In the window: `cd /opt/revup && sudo git pull && sudo docker compose -f docker-compose.media.yml up -d freeswitch`. The recreate drops this node's calls. If ports stay held: `sudo killall -9 freeswitch`.
5. Verify with the "Voicemail mounts present" command in Start here: a `tmpfs … mode=700` line, `0`, `header-ok`. The log shows `Voicemail:  tmpfs /dev/shm/vm mounted, swept`.

Outage spool (certificate file, forwarder): `docs/runbooks/VOICEMAIL_OUTAGE_RESILIENCE_DEPLOY.md`.

### Visual IVR

- No image rebuild and no Kamailio change. Every application the IVR uses is already built and loaded.
- With `IVR_ENABLED` unset the IVR code is inert for every existing call, so scripts land with a plain `git pull`.
- Order: migration 59 (`ivr_fs_number`) must be on the replicas **before** the scripts are pulled. The lookup queries that view for every number no other product owns; without it each such call logs an ERR line (the call still gets its 404).
- The `ivr_prompts` volume needs one container recreate.
- Turning it on: `IVR_ENABLED=true` in that zone's media-VM `.env`, then recreate. Runbook: `docs/runbooks/IVR_DEPLOY_RUNBOOK.md`.

## Known gaps

| Gap | State | Source |
|---|---|---|
| `luasocket` does not load inside mod_lua on production nodes, so the SBC TCP pre-check fails open (it is skipped). | Open. Found in the 2026-11-06 maintenance window; not checked again since. | `docker/freeswitch/scripts/CLAUDE.md` → "TCP pre-check: what really happens" |
| The loopback hairpin fix (`entrypoint.sh`) is not active in the image. | By code. Whether a VM has the address on `lo` another way is unverified. | [Entrypoint and startup](#entrypoint-and-startup) |
| mod_logfile is in `modules.conf.xml` but `docker/freeswitch/conf/autoload_configs/` has no `logfile.conf.xml`. | Not verified on a node whether the module loads. Read logs with `sudo docker logs voip-freeswitch` (console logger, level `info`). | `docker/freeswitch/conf/autoload_configs/` |
| `.env.media.example` still shows `FS_NODE_ID=fs-media-v2`. | Production uses `<zone>-fs-1` / `<zone>-fs-2` (Gotcha 17). | `.env.media.example` |
| Dockerfile header comments mention lua-hiredis and "no voicemail". | Stale comments; the build steps are right. | `docker/freeswitch/Dockerfile` |
| ESL originate is pinned to East FS-1. | Open. | `PRODUCTION_ARCHITECTURE.md` §12 #3 |

## History

- 2026-07-17: fleet build 1.11.2-dev (`0a54a48`).
- 2026-08-27: `SBC_PROXY_IP` becomes the zone signaling ILB VIP (was SBC-1's direct IP); `SBC_PROXY_IP_FAILOVER` becomes SBC-1 direct.
- 2026-08-31: FS-2 hot standby live in all 3 zones.
- 2026-09-23: unpinned rebuild of `east-fs-2` produced 1.11.4-dev. CDR A/B leg split (`log-b-leg=true`). API Calling retired.
- 2026-09-24: every source pinned to a commit. Session-timer fix (`sofia_session_timeout`).
- 2026-09: quality patch v1 added.
- 2026-10-23: encrypted voicemail (tmpfs, secret mount, `core 0`); finding that no profile sets an RTP timer.
- 2026-10-25: Visual IVR and voicemail outage spool (`ivr_prompts`, `vm_spool`, `vm-forwarder`).
- 2026-10-30: attempt cap removed; Verizon VIP-only attempts (dark).
- 2026-11-06: luasocket gap found on production nodes.
