# FreeSWITCH XML configuration

The static configuration FreeSWITCH loads at start: global variables, the two sofia profiles, the dialplan that hands calls to Lua, module loading, CDR posting and ACLs.

## Start here

**What it does**

- `freeswitch.xml` turns environment variables into `$${globals}` and includes everything else.
- Two sofia profiles: `internal` (5080) receives from Kamailio, `external` (5090) sends outbound legs.
- One dialplan file routes every call to a Lua script; the XML makes no routing decision of its own beyond fraud blocks and test numbers.
- `json_cdr.conf.xml` posts a CDR for every A-leg and every B-leg to the East API.
- `xml_curl` serves only the user directory from the API. All other config is these local files.

**Key files**

| Path | What it is |
|---|---|
| `docker/freeswitch/conf/freeswitch.xml` | Master file: globals from env, section includes. |
| `docker/freeswitch/conf/sofia/internal.xml` | Inbound profile, port 5080, context `public`. |
| `docker/freeswitch/conf/sofia/external.xml` | Outbound profile, port 5090. |
| `docker/freeswitch/conf/dialplan/public.xml` | All three contexts: `default`, `public`, `features`. |
| `docker/freeswitch/conf/autoload_configs/modules.conf.xml` | Which modules load. |
| `docker/freeswitch/conf/autoload_configs/sofia.conf.xml` | Sofia globals: the HEP capture server, profile includes. |
| `docker/freeswitch/conf/autoload_configs/json_cdr.conf.xml` | CDR POST to `/v1/cdrs/ingest`; `log-b-leg`. |
| `docker/freeswitch/conf/autoload_configs/acl.conf.xml` | ACL lists (`trusted`, `event_socket`, `loopback.auto`, …). |
| `docker/freeswitch/conf/autoload_configs/switch.conf.xml` | Core limits, RTP port range, `switchname`. |
| `docker/freeswitch/conf/autoload_configs/lua.conf.xml` | mod_lua script directory and `startup.lua`. |
| `docker/freeswitch/conf/autoload_configs/xml_curl.conf.xml` | Directory binding to the API. |
| `docker/freeswitch/conf/autoload_configs/event_socket.conf.xml` | ESL on :8021. |
| `docker/freeswitch/conf/directory/default.xml` | Static test users 1001-1003. |

**Commands**

All through the wrapper `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "<command>"'`. The conf directory is bind-mounted, so `git pull` changes the files on disk; FreeSWITCH keeps serving its in-memory copy until told.

| You changed | Run after `git pull` | Live calls |
|---|---|---|
| `dialplan/public.xml` | `reloadxml` | Untouched. New calls use it. |
| `acl.conf.xml` | `reloadacl` | Untouched. |
| `json_cdr.conf.xml` | `reloadxml` then `reload mod_json_cdr` | Untouched, but see [the reload hazard](#activate-or-revert-on-a-running-node). |
| A sofia profile param | `reloadxml` then `sofia profile <name> rescan` for params that allow it; otherwise `sofia profile <name> restart` | **`restart` drops that profile's calls.** Do it in a window, FS-2 first. |
| `modules.conf.xml`, `switch.conf.xml`, `freeswitch.xml` globals | Container restart (`docs/agents/GOTCHAS.md` Gotcha 14) | Dropped. |
| Any environment variable | Container recreate | Dropped. `exec-set` runs once, at start. |

Reads: `sofia status`, `sofia status profile internal`, `module_exists mod_json_cdr`, `global_getvar sbc_proxy_ip`, `show calls count`.

Check XML is well-formed before pushing: `python3 -c "import sys,xml.dom.minidom;[xml.dom.minidom.parse(f) for f in sys.argv[1:]]" docker/freeswitch/conf/dialplan/public.xml`.

**Rules**

| Rule | Why |
|---|---|
| Keep both profiles. `internal` receives, `external` sends. | mod_sofia does not apply `ext-sip-ip` to outbound Via and Contact on the receiving profile; without `external` the carrier sees a private address (Gotcha 8). |
| Keep `local-network-acl=loopback.auto` on both profiles. | Otherwise private peers count as "local" and SDP gets the private IP: one-way audio (Gotcha 9). |
| Do not rename `sip-session-timeout` to `session-timeout`. | The NAT override would still give 90 s and cut calls at about 81 s. The Lua sets the real knob per call. See [Session timers](#session-timers). |
| Do not add `rtp-timer-name` to a profile. | It changes RTP pacing on every relayed leg (`docker/freeswitch/CLAUDE.md` Key Gotchas 13). |
| Keep the `channel-vars` whitelist in `json_cdr.conf.xml` commented. | Its stale list has none of the `cdr_*` or quality variables; enabling it drops every B row. |
| Never restart the container to apply a `json_cdr` change. | A restart drops every live call. `reloadxml` + `reload mod_json_cdr` does not. |
| Do not load a module that has no local config file. | `xml_curl` cannot serve config at start, and a missing config can abort startup with a CRIT (Gotcha 6). |
| Trunk-outbound extensions stay above `inbound_handler` in `public.xml`. | Otherwise a customer's outbound call to a platform number would be routed as an inbound call. |
| Per-profile `capture-server` is ignored. Set HEP only in `sofia.conf.xml` `<global_settings>`. | mod_sofia reads it only there. |

**Read next**

| Task | Read |
|---|---|
| Change what happens to a call | `docker/freeswitch/scripts/CLAUDE.md` |
| Add a CDR variable | `docker/freeswitch/scripts/CLAUDE.md` → "CDR variables and the ingest contract". No change here: every channel variable is sent. |
| Turn the A/B leg split on or off | [json_cdr.conf.xml](#json_cdrconfxml-mod_json_cdr) |
| Enable a module | [modules.conf.xml](#modulesconfxml) |
| Change codecs, NAT, timers on a profile | [Sofia profiles](#sofia-profiles) |
| Change the HEP capture id | [Homer capture](#homer-capture), `docker/homer/CLAUDE.md` |
| Image, compose, ports, env defaults | `docker/freeswitch/CLAUDE.md` |
| Why the session timers are the way they are | `docs/agents/TELEPHONY.md` |

## freeswitch.xml

### The exec-set pattern

```xml
<X-PRE-PROCESS cmd="set" data="pg_host=postgres"/>
<X-PRE-PROCESS cmd="exec-set" data="pg_host=echo ${DB_HOST:-postgres}"/>
```

`exec-set` runs a shell command when the XML is parsed, once, at start. The result is available everywhere as `$${pg_host}`. It is not re-read per call.

### Globals defined

| Global | From env | Default | Used by |
|---|---|---|---|
| `external_rtp_ip`, `external_sip_ip` | `EXTERNAL_RTP_IP`, `EXTERNAL_SIP_IP` | `auto-nat` | Both profiles' `ext-rtp-ip` / `ext-sip-ip`. `auto-nat` resolves to a private address in a container, so production must set them. |
| `homer_ip` | `HOMER_IP` | `127.0.0.1` | `sofia.conf.xml` capture server. |
| `hep_capture_id` | `HEP_CAPTURE_ID` | `200` | Same. Must be unique per zone. |
| `sbc_proxy_ip` | `SBC_PROXY_IP` | `127.0.0.1` | Dialplan bridges (`default_outbound`, `emergency_911`). The Lua reads the env var directly. |
| `sbc_proxy_ip_failover` | `SBC_PROXY_IP_FAILOVER` | `sbc_proxy_ip` | Defined; the Lua reads the env var directly. |
| `pg_host` `pg_port` `pg_dbname` `pg_user` `pg_pass` | `DB_*` | `postgres`, `6432`, `voip`, `freeswitch`, placeholder | Defined; `docker/freeswitch/scripts/lib/db_client.lua` reads the env vars directly. |
| `redis_host`, `redis_port` | `REDIS_*` | `redis`, `6379` | Defined; nothing in the XML reads them. |
| `api_host`, `api_port` | `API_HOST`, `API_PORT` | `api`, `8000` | `json_cdr.conf.xml`, `xml_curl.conf.xml`. |
| `esl_password` | `ESL_PASSWORD` | the well-known default | `event_socket.conf.xml`. |
| `internal_sip_port` | none | `5080` | `internal.xml`. (`external.xml` hardcodes 5090; the `external_sip_port=5060` global is unused.) |
| `rtp_start_port`, `rtp_end_port` | none | `16384`, `49151` | Informational. The live values are in `switch.conf.xml`; keep the two in step. |
| `global_codec_prefs`, `outbound_codec_prefs` | none | `PCMU,PCMA,G722,speex`, `PCMU,PCMA` | Not referenced by the profiles, which hardcode their lists. |
| `hold_music` | none | `silence_stream://-1` | No sound packages are installed. |
| `domain` | none | `voiceplatform.local` | Directory, challenge realm. |

What each variable means per VM: `docs/agents/ENVIRONMENT.md`.

### Sections included

`autoload_configs/*.xml` (configuration), `dialplan/*.xml`, `directory/*.xml`, `lang/en/*.xml`.

`autoload_configs/` also holds `conference.conf.xml`, `conference_layouts.conf.xml`, `verto.conf.xml` and `voicemail.conf.xml`. Their modules are not built on this branch, so the files are inert.

## Sofia profiles

### Why two profiles

| Profile | Port | Direction | What it applies |
|---|---|---|---|
| `internal` (`sofia/internal.xml`) | 5080 | Receives calls from Kamailio | `ext-rtp-ip` in the SDP of its answers. |
| `external` (`sofia/external.xml`) | 5090 | Sends outbound legs to Kamailio | `ext-sip-ip` in Via and Contact, `ext-rtp-ip` in SDP, on outbound INVITEs. |

Both use context `public`, `$${local_ip_v4}` as bind address, `auth-calls=false`, and `<domain name="all" alias="false" parse="false"/>`.

`parse="false"` on `internal` is deliberate: with `parse="true"` mod_sofia fetched the directory for every inbound INVITE, and the API answered 404 for carrier traffic, logging an ERR per call.

### Settings that matter

| Param | `internal` | `external` | Why |
|---|---|---|---|
| `ext-rtp-ip`, `ext-sip-ip` | `$${external_rtp_ip}`, `$${external_sip_ip}` | same | The VM's public IP in SDP, Via, Contact. |
| `local-network-acl` | `loopback.auto` | `loopback.auto` | Only loopback is "local", so every other peer gets the public IP. |
| `apply-nat-acl` | `rfc1918.auto` | `rfc1918.auto` | Belt and braces for the same thing. |
| `aggressive-nat-detection`, `NDLB-force-rport` | `true`, `true` | `false`, `false` | On `internal` this flags every SBC-relayed INVITE as NAT, which is what triggers the session-timer override below. |
| `apply-inbound-acl` | `trusted` | not set | Only RFC 1918 and loopback sources are accepted on 5080. |
| `inbound-codec-prefs` / `outbound-codec-prefs` | `PCMU,PCMA,G722,opus` | `PCMU,PCMA` | PSTN codecs. |
| `inbound-codec-negotiation` | `greedy` | `greedy` | Prefer our list. |
| `inbound-late-negotiation` | `false` | not set | Late negotiation delays the SDP answer and breaks early media and ringback. |
| `inbound-use-callid-as-uuid` | `true` | not set | The A-leg `uuid` **is** the inbound SIP Call-ID. CDR `cdr_call_id` and Homer correlation rely on it. |
| `dtmf-type`, `rfc2833-pt` | `rfc2833`, `101` | `rfc2833` | |
| `enable-100rel` | `false` | not set | |
| `track-calls`, `manage-presence` | `false`, `false` | `false`, `false` | B2BUA at volume; no presence. |
| `enable-compact-headers` | `false` | `false` | Kamailio's header handling needs full-form names. |
| `max-proceeding` | `5000` | `5000` | Cap on calls in setup. |
| `rtp-keepalive-sec` | `15` | `15` | GCE drops idle UDP flows after 30 s. |
| `suppress-cng` | `false` | `false` | Comfort noise during silence also keeps the flow alive. |
| `rtp-timeout-sec`, `rtp-hold-timeout-sec` | `60`, `1800` | `60`, `1800` | Hang up when RTP stops. |
| `rtcp-audio-interval-msec` | `5000` | `5000` | Drives only RTCP reports. It does not gate quality measurement: the patch tracker runs on the RTP read path. |
| `rtp-secure-media` | `false` | not set | No SRTP on carrier interconnects. |
| `rtp-timer-name` | **not set** | **not set** | See `docker/freeswitch/CLAUDE.md` Key Gotchas 13. |
| `sip-capture` | `yes` | `yes` | Enables HEP for the profile. The server and id are global. |
| `user-agent-string` | `VoicePlatform/1.0` | same | |

### Session timers

| Fact | Detail |
|---|---|
| What is in the files | `enable-timer=true`, `minimum-session-expires=90`, and `sip-session-timeout=1800` / `sip-min-session-expires=90` on both profiles. |
| What mod_sofia reads | `session-timeout` and `minimum-session-expires`. The two `sip-…` names are **not** mod_sofia params and are ignored. They are left in place on purpose. |
| Consequence | The profile session timeout is 0. On `internal`, every INVITE is NAT-flagged, so `sofia_answer_channel` uses `SOFIA_NAT_SESSION_TIMEOUT` (90, raised to sofia-sip's minimum 120). |
| What broke | FreeSWITCH answered `Session-Expires: 120`; Sinch-originated calls were cut at about 108 s. Fixed 2026-09-24. |
| The fix | The Lua routers `set` the channel variable `sofia_session_timeout=1800` on the A-leg before any answer. It is read after the NAT override. |
| Do not | Rename the param to `session-timeout`: the NAT override still wins (90 → cut at about 81 s). |
| B-leg | The `external` profile emits no Session-Expires. Kamailio adds it in `route[TO_CARRIER]` and normalizes the carrier's answer. |

Full story across both components: `docs/agents/TELEPHONY.md`.

### Homer capture

- `sofia.conf.xml` `<global_settings>`: `capture-server = udp:$${homer_ip}:9060;hep=3;capture_id=$${hep_capture_id}`.
- This is global-only in mod_sofia. A `capture-server` inside a profile is silently ignored, so both profiles of a node share one capture id.
- The id comes from `HEP_CAPTURE_ID`, default 200. It is per zone (and per FS-2 node): the table is in `docker/homer/CLAUDE.md` → "HEP Sources & Capture IDs".
- `sofia.conf.xml` also sets `tracelevel=info` (the log level SIP traces print at; it does not affect HEP) and `log-level=0`.

### Gateways

- `internal.xml` keeps `carrier_primary` and `carrier_secondary` only as commented-out reference. They are not used.
- All outbound legs are `sofia/external/<dest>@<sbc>:5060` with an `X-Carrier-IP` header (table-driven) or the legacy `X-Carrier` enum. The gateway syntax produced a corrupted Contact (`sip:gw+carrier_primary@…`).
- `test_echo` (loopback to `$${local_ip_v4}:5080`) is still defined and enabled, for testing.
- `external.xml` defines no gateways.

### Not used on this branch

`internal.xml` still carries registration-era settings (`challenge-realm`, `nonce-ttl`, `accept-blind-reg=false`, multi-tenant domain comments). SIP trunks are IP-authenticated at Kamailio and REGISTER is declined there; nothing registers to FreeSWITCH in production. TLS is off (`tls=false`, the TLS params are commented).

## modules.conf.xml

| Category | Loaded | Not loaded (commented) |
|---|---|---|
| Logging | mod_console, mod_logfile | mod_syslog |
| Codecs | mod_opus, mod_g729, mod_amr, mod_spandsp (G.711 is built in) | |
| Core applications | mod_commands, mod_dptools, mod_dialplan_xml | mod_dialplan_asterisk |
| Endpoints | mod_sofia, mod_loopback | mod_verto, mod_rtc, mod_rtmp |
| Scripting | mod_lua | mod_v8 |
| HTTP / API | mod_event_socket, mod_xml_curl, mod_curl | mod_httapi, mod_http_cache |
| CDR | mod_cdr_csv, mod_json_cdr | mod_cdr_sqlite, mod_cdr_pg_csv |
| Audio | mod_tone_stream, mod_sndfile, mod_native_file, mod_shout, mod_say_en | mod_local_stream, mod_flite, mod_tts_commandline, mod_unimrcp |
| Data | mod_db, mod_hash | mod_odbc_query |
| UCaaS | | mod_conference, mod_voicemail, mod_valet_parking, mod_av |
| Monitoring | | mod_snmp, mod_prometheus, mod_event_multicast |

| Question | Answer |
|---|---|
| Why is mod_local_stream off? | It needs `local_stream.conf.xml`, which does not exist. With `xml_curl` unable to serve it at start, the missing config caused a CRIT abort. |
| Why are mod_httapi and mod_http_cache off? | Same: no local config. They are built into the image, so enabling is uncomment + add a config file + restart. |
| What does voicemail need? | Nothing here. It is Lua plus `record` (mod_dptools) and `curl`/`openssl` from the image. mod_voicemail is not built. |
| What does the Visual IVR need? | Nothing here. `play_and_get_digits`, `playback`, `limit`, `file_string://` (mod_dptools), `limit hash` (mod_hash), WAV (mod_sndfile), `silence_stream://` / `tone_stream://` (mod_tone_stream) are all loaded. FreeSWITCH's XML `ivr` menus are not used. |
| mod_logfile | Loaded here, but `autoload_configs/` has no `logfile.conf.xml` (the lab has one). Whether it loads on a node is unverified. The console logger (`console.conf.xml`, level `info`) is what `docker logs` shows. |
| mod_cdr_csv | Loaded, A-leg only (`legs=a`), template `voiceplatform`, into `/var/log/freeswitch/cdr-csv`. Nothing reads these files. |

## acl.conf.xml

| ACL | Default | Allows | Used by |
|---|---|---|---|
| `trusted` | deny | loopback, `172.16.0.0/12`, `192.168.0.0/16`, `10.0.0.0/8` | `internal` profile `apply-inbound-acl` |
| `event_socket` | deny | loopback and the three RFC 1918 ranges | ESL (`event_socket.conf.xml`) |
| `loopback.auto` | deny | `127.0.0.0/8`, `::1/128` | `local-network-acl` on both profiles |
| `carriers` | deny | loopback, `67.231.2.12`, `216.82.238.134`, `172.28.0.0/16` | Nothing references it. |
| `sip_trunks` | deny | empty | Nothing references it. |
| `blocked` | allow | no live deny entries | Nothing references it. |
| `domains` | deny | loopback and RFC 1918 | Legacy compatibility. |

- Carriers never reach FreeSWITCH directly; Kamailio is the only SIP peer. Carrier trust lives in Kamailio and the `carrier_trunks` table, not here.
- The ranges are broad on purpose for now. Open follow-up: replace them with the specific VM addresses.

## xml_curl.conf.xml

| Setting | Value |
|---|---|
| Binding | `directory` only |
| URL | `http://$${api_host}:$${api_port}/freeswitch/directory`, POST |
| Timeout | 3 s |
| On failure | Falls back to the static `directory/default.xml`. |

- Only the directory is dynamic. Dialplan and configuration always come from these files, which is why a local file edit plus `reloadxml` is authoritative.
- With `parse="false"` on both profiles, carrier calls trigger no directory fetch.
- The directory matters only for registered users (local softphone tests on this branch).

## json_cdr.conf.xml (mod_json_cdr)

Posts a JSON CDR to the API when a session ends. Contract for the split: `docs/CDR_LEG_SPLIT_CONTRACT.md`.

| Param | Value | Meaning |
|---|---|---|
| `url` | `http://$${api_host}:$${api_port}/v1/cdrs/ingest` | The East API in every zone. |
| `log-b-leg` | `true` | **The A/B leg split is on.** Every originated B-leg posts its own CDR. `false` = A-leg only. This is the only leg filter (there is no `cdr-leg` param). |
| `prefix-a-leg` | `true` | File naming only: A-leg files on disk get an `a_` prefix. |
| `encode` | `true` | Body is `application/x-www-form-urlencoded`, `cdr=<url-encoded JSON>`. Not base64. |
| `encode-values` | `false` | Values inside the JSON are not URL-encoded. |
| `log-http-and-disk` | `true` | Every CDR is also written to `log-dir`, not only on failure. |
| `log-dir`, `err-log-dir` | `/var/log/freeswitch/json_cdr`, `…/json_cdr/errors` | Failed-after-retries posts land in `errors`. |
| `timeout`, `retries`, `delay` | `5`, `2`, `2` | Up to 3 tries per CDR. |
| `channel-vars` | commented | All channel variables are sent. Keep it commented (see Rules). |

**Which B-legs become rows.** A B-leg POST becomes a `leg='B'` row only if it carries `cdr_leg=B` and `cdr_carrier_leg=true`. The Lua puts those on carrier dial strings only. On-net B-legs (PBX delivery, local extension) post and write nothing. Detail: `docker/freeswitch/scripts/CLAUDE.md` → "CDR A/B leg split".

**Volume.** One POST and one disk file per bridge attempt. A typical answered call is 2. A fully failing sweep is 1 + the number of launched attempts; there is no attempt cap any more, so the "9 per call" figure in the file's comment is out of date. Watch the `freeswitch_logs` volume.

**Slow API exposure.** The post is synchronous. A slow or dead API holds each finished session for up to `timeout × (1 + retries) + delay × retries` = 19 s (thread and memory; RTP is already released). B-legs report on their own threads, so they never delay the A-leg's next attempt. A long API outage at high call rate pushes the session count toward `max-sessions` (10000, `switch.conf.xml`). The API endpoint always answers 200 for this reason (Gotcha 11).

**Quality variables.** The patched image's `rtp_audio_in_qpatch`, `rtp_audio_in_seq_*` and `rtp_audio_in_rfc3550_*` reach the API with no change here. Table: `docker/freeswitch/CLAUDE.md` → "Quality patch v1". The lab uses this same file with only `url` rewritten to `http://127.0.0.1:9/`, so every CDR lands on disk.

### Activate or revert on a running node

mod_json_cdr reads its config only at module load, and FreeSWITCH serves config from memory. Both steps are needed. Deploy the API first, so B-leg posts are understood.

| Step | Command (inside the `fs_cli` wrapper) |
|---|---|
| Before | `show calls count`. Run at low traffic with a healthy API. |
| Activate | `reloadxml`, then `reload mod_json_cdr` |
| Verify | `module_exists mod_json_cdr` → `true`. If `false`: `load mod_json_cdr`. **While it is unloaded no CDR is written at all.** |
| Revert (split off) | `cd /opt/revup && sudo sed -i 's|<param name="log-b-leg" value="true"/>|<param name="log-b-leg" value="false"/>|' docker/freeswitch/conf/autoload_configs/json_cdr.conf.xml`, then activate again. This leaves the file dirty in git; restore with `sudo git checkout -- docker/freeswitch/conf/autoload_configs/json_cdr.conf.xml` and activate. |

The reload hazard:

- Live calls keep their media and signaling. Their CDRs are posted at hangup by the reloaded module.
- A session that reaches its reporting state inside the unload-to-load gap (milliseconds) is neither posted nor written to disk: a lost CDR.
- Unloading while a session thread is mid-POST inside the module is a use-after-unload risk that FreeSWITCH does not guard against.
- A B-leg bridged before the Lua carried `cdr_*` posts without them; the ingest writes no row for it.

## Other autoload files

| File | What to know |
|---|---|
| `switch.conf.xml` | `max-sessions=10000`, `sessions-per-second=600`, `rtp-start-port=16384`, `rtp-end-port=49151`, `rtp-autoflush-during-bridge=true`, `max-duration=43200` (12 h), core DB sqlite with `auto-clear-sql`, `dump-cores=false`. `switchname=voiceplatform` on **every** node, which is why the CDR's node identity comes from the Lua `fs_node` variable instead. Core `loglevel=warning`. |
| `lua.conf.xml` | `script-directory=/usr/local/freeswitch/scripts/`, `startup-script=startup.lua`. The XML handler and both event hooks (`cdr_hook.lua`, `channel_release.lua`) are commented out. The bare `script-directory` is what breaks `require()`: `docker/freeswitch/scripts/CLAUDE.md` → "mod_lua Module Loading Workaround". |
| `event_socket.conf.xml` | Listens on `0.0.0.0:8021`, password `$${esl_password}`, ACL `event_socket`. |
| `console.conf.xml` | Console logger, level `info`, colour on. |
| `cdr_csv.conf.xml` | See the modules table. |

## Dialplan (`dialplan/public.xml`)

One file, three contexts. Both profiles deliver into `public`.

### Context `public`, in order

| # | Extension | Matches | Action |
|---|---|---|---|
| 1 | `block_empty_dest` | empty destination | 404 |
| 2 | `block_uri_injection` | destination contains `@` | 403 |
| 3 | `block_invalid_chars` | anything but digits, `+`, `*`, `#` | 404 |
| 4 | `block_long_dest` | 21 characters or more | 404 |
| 5 | `echo_test`, `delay_echo`, `milliwatt`, `tone_test` | 9196, 9195, 9197, 9198 | Test applications. |
| 6 | `outbound_api` | channel variable `outbound_api=true` | `api_outbound.lua`. API Calling is **retired**: the script rejects `CALL_REJECTED` unless `API_CALLING_ENABLED=true`. The extension is left in place. |
| 7 | `api_product_type` | `product_type=api` and `direction=outbound` | Same script, same gate. |
| 8 | `trunk_header_debug` (`continue="true"`) | everything | Logs the X-Trunk-ID header variants at DEBUG and falls through. |
| 9 | `trunk_outbound_from_kamailio` | header `X-Trunk-ID` is a number | Copies `X-Trunk-ID`, `X-Customer-ID`, `X-Max-Channels` to `trunk_id`, `customer_id`, `max_channels`; sets `direction=outbound`, `product_type=trunk`; runs `trunk_outbound.lua`. |
| 10 | `trunk_outbound` | channel variable `trunk_id` is a number | Legacy entry to the same script. |
| 11 | `inbound_handler` | `^(\+?1?\d{10,15})$` | Sets `direction=inbound`, `call_start_time`, `sip_source_ip`; runs `inbound_router.lua`. If the script returns with the call still up: `503`. |
| 12 | `inbound_short` | `^(\d{10})$` | Transfers to `+1<number>`. Not reachable: a 10-digit number already matches row 11. |
| 13 | `star_codes` | `*NN` to `*NNNN` | 404 (placeholder). |
| 14 | `emergency_911` | 911, 933 | Bridges to `sofia/external/911@$${sbc_proxy_ip}:5060` with `X-Carrier` primary, then secondary. |
| 15 | `unmatched` | everything else | 404 |

Things to know:

- The fallback after the Lua in row 11 is always `503`, never 404. The Lua hangs up with its own cause on every path it owns and sets `lua_routed=true`; the variable is logged by the fallback, not tested.
- A call with `X-Trunk-ID` never reaches row 14: row 9 takes it first. Emergency calls from customer trunks are therefore handled (or not) by `trunk_outbound.lua`, not by `emergency_911`.
- The comment block above row 11 still mentions Redis caching and velocity limits. Those were removed from the router; the comment is stale.

### Context `default` (registered users, local testing only)

| Extension | Matches | Action |
|---|---|---|
| `test_rcf_did` | `555NNNN` | Sets `is_local_test=true`, transfers to `public`. |
| `echo_test_default` | 9196 | Echo. |
| `default_outbound` | `^(\+?1?)(\d{10})$` | Runs `lookup_user_did.lua` for the caller ID, bridges to `sofia/external/<e164>@$${sbc_proxy_ip}:5060` with `X-Carrier=primary`, then `secondary`. |
| `default_catchall` | everything | Reorder tone, `NO_ROUTE_DESTINATION`. |

### Context `features`

Transfers every call back to `public`.

## Directory (`directory/default.xml`)

- Static users 1001, 1002, 1003 in domain `$${domain}`, context `default`, for local softphone tests. Change their password before any use outside a laptop.
- The `vm-*` and `jsonrpc-*` params on them refer to modules that are not built; they do nothing.
- Dynamic users would come from `xml_curl`. No product on this branch registers users.

## Include tree

```
freeswitch.xml
  autoload_configs/*.xml
    sofia.conf.xml -> ../sofia/internal.xml, ../sofia/external.xml
  dialplan/public.xml
  directory/default.xml
  lang/en/en.xml          (bind-mounted in production; not copied into the image)
```

## Common changes

| Change | Edit | Then |
|---|---|---|
| Codec list | `inbound-codec-prefs` / `outbound-codec-prefs` in both profile files | `reloadxml`, profile restart (drops that profile's calls) |
| RTP port range | `switch.conf.xml` **and** the globals in `freeswitch.xml`; the firewall rule; the Dockerfile `EXPOSE` comment | Container restart |
| HEP capture id | `HEP_CAPTURE_ID` in the VM's `.env` | Container recreate |
| ESL password | `ESL_PASSWORD` in `.env` here **and** `FREESWITCH_ESL_PASSWORD` on the services VM | Recreate FreeSWITCH, then `ops-agent`; restart the API |
| A new test extension in the dialplan | `dialplan/public.xml`, above `inbound_handler` if it must win | `reloadxml` |
| Enable TLS | Not supported today: certificates, a port and firewall work are all missing. Plan it first. | |

## History

- 2026-04-29/30: `local-network-acl=loopback.auto`, the second (`external`) profile and the end of gateway dial strings, all from the first multi-VM debugging.
- Undated: `parse="false"` on `internal` (per-call directory 404s).
- 2026-09-23: `log-b-leg=true`; the inert `cdr-leg=a` line removed; the misattributed param comments rewritten.
- 2026-09-24: session-timer finding (`sip-session-timeout` is not a mod_sofia param; fix is in the Lua).
- 2026-09: `rtcp-audio-interval-msec` comment corrected (it does not gate quality measurement).
- Per-zone `HEP_CAPTURE_ID` replaced the hardcoded capture id 200.
