# FreeSWITCH Configuration -- Unified (RCF foundation + UCaaS)

## freeswitch.xml -- Master Configuration

The master config file defines global variables using `X-PRE-PROCESS` directives and includes all sub-configurations. Variables defined here are available throughout all configs as `$${variable_name}`.

### Variable System: exec-set Pattern

Every configurable value follows the same pattern -- set a default, then override from environment:

```xml
<X-PRE-PROCESS cmd="set" data="pg_host=postgres"/>
<X-PRE-PROCESS cmd="exec-set" data="pg_host=echo ${DB_HOST:-postgres}"/>
```

`exec-set` runs a shell command at XML parse time. The `echo ${VAR:-default}` pattern reads the environment variable with a fallback. This happens ONCE at startup (not per-call).

### Global Variables Defined

**Network/NAT:**
- `external_rtp_ip`, `external_sip_ip` -- Public IP for SDP and SIP headers. Default `auto-nat`, overridden by `EXTERNAL_RTP_IP`/`EXTERNAL_SIP_IP` env vars. Auto-nat fails in Docker (resolves to container IP).
- `homer_ip` -- Homer HEP capture endpoint. From `HOMER_IP` env var.
- `sbc_proxy_ip` -- Primary Kamailio SBC address. From `SBC_PROXY_IP` env var.
- `sbc_proxy_ip_failover` -- Secondary SBC address for the inbound_router.lua 4-attempt failover loop (freeswitch.xml:71). From `SBC_PROXY_IP_FAILOVER` env var; falls back to `SBC_PROXY_IP` if unset.

**SIP Ports:**
- `internal_sip_port=5080` -- Receives from Kamailio
- `internal_tls_port=5081` -- TLS (disabled)
- `external_sip_port=5060` -- Standard SIP
- `external_tls_port=5061` -- TLS (disabled)

**RTP:**
- `rtp_start_port=16384`, `rtp_end_port=49151` -- 32K port range for ~10K concurrent B2BUA calls

**Database (PostgreSQL via PgBouncer):**
- `pg_host`, `pg_port` (6432), `pg_dbname` (voip), `pg_user` (freeswitch), `pg_pass` -- All overridable from `DB_*` env vars

**Redis:**
- `redis_host`, `redis_port` (6379) -- From `REDIS_HOST`/`REDIS_PORT` env vars

**API Server:**
- `api_host`, `api_port` (8000) -- From `API_HOST`/`API_PORT` env vars

**ESL:**
- `esl_password` -- exec-set from `ESL_PASSWORD`, NO fallback (entrypoint.sh refuses to start when it is unset, empty or `ClueCon`). Consumed by `event_socket.conf.xml`.
- `esl_api_ip` -- exec-set from `ESL_API_IP`, else `API_HOST`: the one non-loopback address in the `event_socket` ACL.

**Trust / secrets:**
- `sbc_acl_ip_1..3` -- exec-set from `SBC_PROXY_IP`, `SBC_PROXY_IP_FAILOVER`, `SBC_ACL_EXTRA_IP`: the nodes of the `trusted` ACL.
- `ingest_shared_secret` -- exec-set from `INGEST_SHARED_SECRET` (no default): HTTP Basic password of the xml_curl directory binding.
- `pg_pass` -- exec-set from `DB_PASS`, no default.

**WebRTC TLS (mod_verto):**
- `verto_tls_pem` / `verto_tls_chain` -- exec-set from `VERTO_TLS_PEM`/`VERTO_TLS_CHAIN`; the default paths are `conf/tls/wss.pem` / `conf/tls/wss.crt`, but NO certificate ships in the repository (git-ignored, and the conf bind mount hides the image's self-signed pair). Referenced by `verto.conf.xml` `secure-combined`/`secure-chain` for the 8083 listener only; the softphone uses nginx `/ws/verto/` -> plain ws 8082. `verto.conf.xml` also sets `detach-timeout-sec=15` (an answered call whose WebSocket dropped is hung up after 15 s; the client never resumes a call: on reconnect it answers FreeSWITCH's `verto.attach` offer with `verto.bye`, which removes the leg at once).

**TTS (Phase 7 — `<Say>` engine):**
- `tts_engine` / `tts_default_voice` -- exec-set from `TTS_ENGINE`/`TTS_DEFAULT_VOICE`; defaults `tts_commandline` (Piper) / `slt`. NOTE: `handlers/api_voice.lua` reads the **env var** `TTS_ENGINE` directly (os.getenv), not this global — entrypoint.sh exports the same default so they agree. These globals are for parity/visibility. Set `TTS_ENGINE=flite` to fall back to flite. The engine config lives in `autoload_configs/tts_commandline.conf.xml` (`command` → `scripts/bin/piper_tts.sh ${file} ${rate} ${voice} ${text}`; mod_tts_commandline shell-quotes every token, so `${text}` is injection-safe). Piper renders 22050 Hz WAVs; mod_sndfile resamples to the call rate. See docker/freeswitch/CLAUDE.md "Piper neural TTS".

**mod_lua start-up scripts (`lua.conf.xml`):** `startup.lua`, and `pv_rec_upload.lua` (the Programmable Voice recording sweeper, runs for the life of the process).

**Recording/voicemail storage (Phase 4 — shared spool; UCaaS — Programmable Voice recordings use the `PV_DIR` tmpfs instead):**
- `recordings_dir=/media/spool/recordings` (was `/var/lib/freeswitch/recordings`). `voicemail.conf.xml` `storage-dir=/media/spool/voicemail/`. entrypoint.sh symlinks the in-image `/var/lib/freeswitch/{voicemail,recordings}` onto the spool. The API uploads both to object storage.

**Codecs:**
- `global_codec_prefs=PCMU,PCMA,G722,speex`
- `outbound_codec_prefs=PCMU,PCMA`

**Audio:**
- `hold_music=silence_stream://-1` -- No sound files installed; uses silence
- `sounds_dir=/usr/share/freeswitch/sounds` -- Empty; built from source without sound packages

### Section Includes

```xml
<section name="configuration"> autoload_configs/*.xml </section>
<section name="dialplan">      dialplan/*.xml           </section>
<section name="directory">     directory/*.xml           </section>
<section name="languages">     lang/en/*.xml             </section>
```

---

## Sofia Profiles

### Why Two Profiles (Internal vs External)

FreeSWITCH's internal profile does NOT apply `ext-sip-ip` to outbound INVITE Via/Contact headers. The external profile DOES. This is by design in mod_sofia.

- **Internal** (port 5080): Receives inbound calls from Kamailio. Applies ext-rtp-ip to SDP in responses.
- **External** (port 5090): Sends outbound calls to Kamailio -> Bandwidth. Applies ext-sip-ip to Via, Contact, AND SDP in outbound INVITEs.

Without the external profile, outbound INVITEs would contain Docker internal IP (172.28.x.x) in Via/Contact, which Bandwidth cannot route back to.

### Internal Profile (`conf/sofia/internal.xml`)

```
Profile name: internal
Listen: $${local_ip_v4}:5080
Context: public (all calls enter public dialplan context)
```

**NAT Configuration (CRITICAL):**
- `ext-rtp-ip=$${external_rtp_ip}` -- Public IP in SDP c= line
- `ext-sip-ip=$${external_sip_ip}` -- Public IP in Via/Contact
- `local-network-acl=loopback.auto` -- Only 127.0.0.0/8 is "local". Everything else (including Docker 172.28.x.x) triggers ext-rtp-ip usage. Without this, Kamailio's 172.28.0.1 would be treated as "local" and SDP would get private IP.
- `apply-nat-acl=rfc1918.auto` -- Belt-and-suspenders: force ext-ip for any RFC1918 source

**Codec Negotiation:**
- `inbound-codec-prefs=PCMU,PCMA,G722,opus` -- PSTN-optimized
- `inbound-codec-negotiation=greedy` -- Prefer our list
- `inbound-late-negotiation=false` -- Disabled for B2BUA/RCF. Late negotiation delays SDP answer and prevents early media/ringback.

**Authentication:**
- `auth-calls=false` -- Kamailio authenticated the caller.
- `apply-inbound-acl=trusted` -- the `trusted` ACL holds the SBC address(es) ONLY. With `auth-calls=false`, mod_sofia answers 403 to an INVITE from any other source. The external profile has the same ACL. Never widen it.

**High Volume Optimizations:**
- `inbound-use-callid-as-uuid=true` -- Reduces lookup overhead
- `track-calls=false` -- Tracking done in Lua/Redis
- `manage-presence=false` -- No presence for B2BUA
- `enable-compact-headers=false` -- Kamailio needs full-form headers for manipulation
- `max-proceeding=5000` -- Cap incomplete calls

**Session Timers (RFC 4028):**
- `enable-timer=true`
- `sip-session-timeout=1800` (30 min)
- `sip-min-session-expires=90` (minimum per RFC 4028)

**Media:**
- `rtp-keepalive-sec=15` -- Sends comfort packets every 15s to keep GCE NAT pinholes open (30s idle timeout)
- `suppress-cng=false` -- Generates Comfort Noise (RFC 3389) during silence for NAT keepalive + user experience
- `rtp-timeout-sec=60` -- Hang up if no RTP for 60s
- `rtp-secure-media=false` -- SRTP disabled for Bandwidth carrier interconnect

**Homer SIP Capture:**
- The HEP endpoint and `capture_id=200` are set ONCE in `sofia.conf.xml`
  `<global_settings>` `capture-server`. This is a GLOBAL-ONLY setting in mod_sofia.
- Per-profile `capture-server` params are silently ignored by mod_sofia, so
  per-profile capture IDs are impossible. BOTH the internal and external profiles
  share `capture_id=200`. (Profiles may set only `sip-capture=yes/no` to
  enable/disable capture, not the ID.)
- Capture ID 200 distinguishes FreeSWITCH from Kamailio (100) in Homer ladder diagrams.

**Gateways:** none. Outbound calls use `sofia/external/dest@proxy` with the `X-Carrier` header; the SBC picks the carrier address. (The commented-out gateway definitions and the `test_echo` gateway were removed.)

**Multi-Tenant Domain Handling:**
`force-register-domain` is NOT set. Each customer registers under `customer_{id}.voiceplatform.local`. FreeSWITCH resolves users via mod_xml_curl. Overlapping extension numbers are supported (Customer A ext 100 != Customer B ext 100).

### External Profile (`conf/sofia/external.xml`)

```
Profile name: external
Listen: $${local_ip_v4}:5090
Context: public
```

**Key differences from internal:**
- `ext-sip-ip` and `ext-rtp-ip` control outbound INVITE headers (this is WHY this profile exists)
- `aggressive-nat-detection=false` and `NDLB-force-rport=false` -- Not needed; ext-ip handles addressing. The **internal** profile sets BOTH of these to `true` (for local Zoiper softphone testing where real NAT exists); the external profile leaves them `false`.
- Session timers enabled with same values as internal (minimum-session-expires=90)
- Homer capture is GLOBAL only (`capture_id=200` for both profiles, set in `sofia.conf.xml`); there is no per-profile capture_id.
- No gateways defined -- bridges use `sofia/external/dest@proxy` syntax
- `local-network-acl=loopback.auto` -- Same fix as internal. Without this, 172.28.0.1 (Kamailio) gets sip-ip in Contact instead of ext-sip-ip.

---

## modules.conf.xml

Loaded modules organized by purpose:

| Category | Loaded | Disabled |
|---|---|---|
| Logging | mod_console, mod_logfile | mod_syslog |
| Codecs | mod_opus, mod_g729, mod_amr, mod_spandsp | (G.711 built-in) |
| Dialplan | mod_dialplan_xml | mod_dialplan_asterisk |
| Endpoints | mod_sofia, mod_loopback, mod_verto, mod_rtc | -- |
| Scripting | mod_lua | mod_v8 |
| HTTP/API | mod_event_socket, mod_xml_curl, mod_curl | mod_httapi, mod_http_cache (built, not loaded) |
| CDR | mod_cdr_csv, mod_json_cdr | mod_cdr_sqlite, mod_cdr_pg_csv |
| Audio | mod_tone_stream, mod_sndfile, mod_native_file, mod_shout, mod_say_en | mod_local_stream |
| TTS (loaded) | mod_tts_commandline (Phase 7 — Piper engine for `<Say>`; needs `tts_commandline.conf.xml`), mod_flite (fallback engine, `TTS_ENGINE=flite`) | mod_unimrcp |
| Database | mod_db, mod_hash | mod_odbc_query |
| UCaaS (loaded) | mod_conference, mod_av, mod_voicemail, mod_valet_parking | -- |
| Call queues (loaded) | mod_fifo (Phase 7 — `<Enqueue>`/`<Dial><Queue>`; needs `fifo.conf.xml`) | -- |
| UCaaS (built, not loaded) | -- | mod_callcenter (superseded by mod_fifo for TwiML queues), mod_spy |

**mod_bab_audio (Build-a-Bot)** is never listed directly: `modules.conf.xml` includes
`/etc/freeswitch/bab/modules.xml` and `freeswitch.xml` includes `/etc/freeswitch/bab/vars.xml`.
The entrypoint (step 7) rewrites both on every start, empty unless `BAB_ENABLED=true` and the
gate passed. The `bab_enabled` global is set by the module itself (never in XML, so
`reloadxml` cannot reset it).

**Why mod_local_stream is disabled:** It requires `local_stream.conf.xml`. When xml_curl can't reach the API (startup or media VM), the missing config causes CRIT abort. RCF uses `silence_stream://` instead.

**Why mod_httapi and mod_http_cache are disabled:** Same missing-config issue. Their configs would need to be served by xml_curl, which is unreachable during module load on the media VM.

---

## acl.conf.xml

Seven ACL lists:

| ACL Name | Default | Purpose |
|---|---|---|
| `trusted` | deny | The Kamailio SBC address(es) ONLY: `sbc_acl_ip_1..3` (env-driven). `apply-inbound-acl` on both sofia profiles. No loopback, no subnets. |
| `carriers` | deny | Empty; not referenced (carriers never talk to FreeSWITCH directly). |
| `sip_trunks` | deny | Empty; not referenced (customer PBXs authenticate at the SBC). |
| `event_socket` | deny | Loopback (fs_cli, healthcheck) + `esl_api_ip` (the API). |
| `loopback.auto` | deny | 127.0.0.0/8 and ::1/128 only. Used as `local-network-acl` on both profiles. |
| `blocked` | allow | Known bad actors (default-allow, deny specific CIDRs). |
| `domains` | deny | Legacy compatibility. Internal ranges only. |

The addresses come from the environment through `freeswitch.xml` globals; there is no subnet in any list.

---

## xml_curl.conf.xml

Dynamic directory provisioning via HTTP POST to the API server.

```xml
gateway-url: http://$${api_host}:$${api_port}/freeswitch/directory   (bindings="directory" ATTRIBUTE)
gateway-credentials: freeswitch:$${ingest_shared_secret}             (auth-scheme basic)
method: POST
timeout: 3 seconds
```

The section mask is the `bindings` attribute of the `gateway-url` param. A separate param named `bindings` is ignored by mod_xml_curl, and a binding with no mask is consulted for EVERY section (configuration, dialplan, phrases).

**How it works:**
1. FreeSWITCH needs to authenticate a user (REGISTER, INVITE) or resolve a `user/` dial string
2. POSTs to API with SIP request details (domain, user, etc.)
3. API extracts customer_id from domain (`customer_{id}.voiceplatform.local`)
4. API returns FreeSWITCH-compatible XML with user params/variables
5. Unknown user/domain, disabled extension, suspended customer or a request without the Basic credentials: HTTP 200 with a "not found" result. There is NO static user to fall back to.

**Performance:** API caches directory lookups in Redis (30s TTL) to avoid hitting PostgreSQL on every REGISTER refresh.

**Failure mode:** If the API is unreachable (3s timeout) the lookup fails and the softphone login / extension dial is refused. The static directory has no users.

---

## json_cdr.conf.xml

Posts JSON CDR data to FastAPI after every completed call.

```
URL: http://$${api_host}:$${api_port}/v1/cdrs/ingest
Auth: HTTP Basic, user "freeswitch", password = the ingest shared secret
      (cred + auth-scheme=basic; mod_json_cdr cannot send X-Ingest-Secret)
Timeout: 5 seconds
Retries: 2 (with 2s delay)
```

**Key settings:**
- `log-b-leg=false` -- B-legs are not posted, except a leg that sets `force_process_cdr=true` (the `<Dial>` legs of the Programmable Voice engine, which are billed calls of their own)
- `log-http-and-disk=true` -- Fallback to disk when HTTP POST fails
- `log-dir=/var/log/freeswitch/json_cdr` -- Disk fallback path
- All channel variables included (no filtering) -- API picks what it needs
- `encode-values=false` -- Plain JSON, no URL encoding

---

## Dialplan Structure (`conf/dialplan/public.xml`)

Single file containing five contexts:

### Context: `default` (registered users + UCaaS local features)

Calls from signed-in softphones (mod_verto). Every extension that reaches another party is gated on the channel variables the DIRECTORY sets (`customer_id`, `customer_domain`); a channel without them falls to the catch-all. FreeSWITCH has no default operator for channel variables: a fallback is a condition, never a colon-dash form. Contains, in order:
- **emergency_911** -- 911 / 933 -> `emergency.lua` (first; no gate)
- **local_extension** -- 2-6 digits -> `verto.rtc/$1@${customer_domain}` (no `user/` leg: there are no SIP-registered extensions), voicemail on no-answer
- **voicemail_check** -- `*97` -> the caller's own mailbox (`effective_caller_id_number` from the directory)
- **conference_room** -- `*88<room>` or `*88<room>*<pin>` -> `conference_join.lua` (room looked up per customer, PIN checked against the API-stored value, joins `room_<cid>_<room>@video+flags{...}`)
- **valet_park / valet_unpark** -- `*58XX` / `*59XX`, one lot per customer (`valet_<customer_id>`)
- **echo_test_default** -- `9196`
- **bab_test** -- `*268<bot_id>` (needs the directory's `customer_id`) -> `bab_test.lua` (Build-a-Bot draft test; `docs/BUILD_A_BOT_ENGINE.md`)
- **api_test_loopback** -- the loopback B-leg of an API TEST_MODE originate: answered with a tone, never bridged
- **default_outbound** -- NANP numbers only -> `default_outbound.lua` (the toll-fraud gate + carrier bridge)
- **default_catchall** -- reorder tone, NO_ROUTE_DESTINATION

### Context: `public` (carrier/external traffic)

Primary context. Processing order:

1. **Anti-fraud blocks** (continue=false, fast reject):
   - Empty destinations -> 404
   - URI injection (contains @) -> 403
   - Invalid characters (non-digit except +*#) -> 404
   - Excessive length (>20 digits) -> 404

2. **Special numbers**: 9196 (echo), 9195 (delay echo), 9198 (tone), 9197 (milliwatt)

   **NOTE — no outbound-API extensions here:** an API-placed call does not
   enter the dialplan: the API originates
   `sofia/external/<to>@<sbc> &lua(outbound_api.lua)` and the script runs on the
   answered leg (`docs/PV_ENGINE.md` §2).

3. **Trunk outbound from Kamailio**: first condition `${acl(${network_addr} trusted)}` must be `true` (the request came from the SBC), then `sip_h_X-Trunk-ID` regex `^\s*\d+\s*$`. Copies X-Trunk-ID, X-Customer-ID, X-Max-Channels to channel variables. Runs `trunk_outbound.lua`. (The header-debug extension, the legacy `trunk_id`-variable extension and `local_extension_public` were removed.)

6. **Inbound handler** (main routing): Matches `^(\+?1?\d{10,15})$`. Sets direction=inbound, runs `inbound_router.lua`. If Lua returns without completing, responds 503 (not 404 -- DID may exist but service unavailable).

7. **Inbound short format**: Matches `^(\d{10})$`. Normalizes to +1 prefix, transfers to public context.

8. **Star codes**: `*XX` to `*XXXX` -> 404 (placeholder)

9. **Catchall**: Everything unmatched -> 404

(Emergency 911/933 is the FIRST extension of this context, see `emergency.lua`.)

### Context: `pv_control` (Programmable Voice live commands)

One extension, `pv_reenter` -> `pv_reenter.lua`, and a catch-all that hangs up.
Entered only by `uuid_transfer <uuid> pv_reenter XML pv_control` from the API
over the Event Socket; no SIP profile and no other context routes here. The
engine also refuses a channel whose `pv_call_sid` is not its own.

### Context: `softphone_conf` (softphone "add a person")

One extension: destination `call_<customer_id>_<16 hex>` (a room name the API
generates) -> `conference $1@softphone_call+flags{mintwo}`, then hang up; a
catch-all rejects anything else. Entered only over the Event Socket by the API
(`routers/softphone_calls.py`): `originate … <room> XML softphone_conf` for the
person being added, then `uuid_transfer <leg> -both <room> XML softphone_conf`
for the two legs that were talking. The `softphone_call` profile
(`conference.conf.xml`) is audio-only and silent (no enter/exit/alone sounds,
no music, `caller-controls=none`, `max-members=8`, `livearray-sync` so each
Verto member's own softphone is told its call joined a room). `mintwo`: the
room ends when one member is left. CDR rules: `docker/api/CLAUDE.md` ->
"Softphone: add a person to a call".

### Context: `features`

Transfers all calls back to public context. Used for attended transfer parking.

**Important extension ordering note:** Trunk outbound extensions fire BEFORE the inbound handler to prevent outbound trunk calls from accidentally matching as inbound DIDs.

---

## Directory Structure (`conf/directory/default.xml`)

Intentionally EMPTY of users: it only keeps the directory section well formed and defines the dial-string for the base domain. Every extension is served by mod_xml_curl from the API (domain `customer_<id>.voiceplatform.local`, user id = extension, password = `extensions.sip_password`). The static test users 1001-1003 and their shared password were deleted. Do not add users here.

---

## Configuration Dependencies

```
freeswitch.xml
  |-- autoload_configs/modules.conf.xml     (what modules load)
  |-- autoload_configs/event_socket.conf.xml (ESL config)
  |-- autoload_configs/acl.conf.xml          (network ACLs)
  |-- autoload_configs/xml_curl.conf.xml     (dynamic directory)
  |-- autoload_configs/json_cdr.conf.xml     (CDR posting)
  |-- autoload_configs/sofia.conf.xml        (auto-includes sofia/*.xml)
  |     |-- sofia/internal.xml               (inbound profile :5080)
  |     |-- sofia/external.xml               (outbound profile :5090)
  |-- dialplan/public.xml                    (all dialplan contexts)
  |-- directory/default.xml                  (static test users)
  |-- lang/en/*.xml                          (minimal language defs)
```

## Common Modification Scenarios

**Adding a new carrier IP to ACL:** Edit `acl.conf.xml`, add node to `carriers` list. Reload: `fs_cli -x 'reloadacl'`.

**Changing codec preferences:** Edit `internal.xml` and `external.xml` `inbound-codec-prefs`/`outbound-codec-prefs`. Requires sofia profile restart: `fs_cli -x 'sofia profile internal restart'`.

**Changing RTP port range:** Must update BOTH `freeswitch.xml` (global vars) AND `switch.conf.xml` (if it exists). Values must match.

**Enabling TLS:** Uncomment TLS params in `internal.xml`, mount CA certs at `/usr/local/freeswitch/conf/tls/`, set `tls=true`.

**Changing ESL password:** Set `ESL_PASSWORD` environment variable. Restart container.
