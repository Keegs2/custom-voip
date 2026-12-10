# Programmable Voice engine

How the call engine works after the Programmable Voice foundation build
(contract: `docs/PV_FOUNDATION_CONTRACT.md`, work order K9). Sandbox branch;
nothing here is cleared for production. The engine is the Lua script
`docker/freeswitch/scripts/handlers/api_voice.lua`; a separate engine service
is a later build.

Emergency calls are not offered: 911, 933, 988 and every N11 number are
refused on every path a call can leave.

## 1. Files

| File | Role |
|---|---|
| `scripts/handlers/api_voice.lua` | The engine. Loaded with `loadfile()`; returns `function(entry)` |
| `scripts/inbound_router.lua` | Inbound: looks the number up in `pv_fs_number`, calls the engine with `mode = "inbound"` |
| `scripts/outbound_api.lua` | API-placed leg (`&lua(outbound_api.lua)`): reads `pv_fs_call` by the channel UUID, calls the engine with `mode = "rest"` |
| `scripts/pv_reenter.lua` | Live command: run by the `pv_reenter` extension of the `pv_control` context, calls the engine with `mode = "reenter"` |
| `scripts/pv_leg.lua` | Run on a leg by `execute_on_ring` / `execute_on_answer`: emits `call.ringing` / `call.answered`, stores the answer time |
| `scripts/pv_rec_upload.lua` | Recording uploader: one recording (`luarun pv_rec_upload.lua <id>`) or, as a start-up script, the sweeper |
| `scripts/lib/pv_net.lua` | URL rule, resolve-and-pin, the curl request |
| `scripts/lib/pv_sign.lua` | `X-Revup-Signature` and `X-Crag-Signature` |
| `scripts/lib/pv_event.lua` | `pv::event` events |
| `scripts/lib/pv_rec.lua` | Recording spool and upload queue |
| `scripts/lib/outbound_policy.lua` | The one destination policy (`is_emergency`, `check_destination`) |
| `scripts/lib/sanitize.lua` | The only gate between customer text and FreeSWITCH |
| `scripts/lib/db_client.lua` | `lookup_pv_number`, `lookup_pv_call`, `pv_take_command`, `pv_signing_secrets`, `pv_max_call_seconds`, `pv_max_inbound_seconds` |
| `conf/dialplan/public.xml` | Context `pv_control`, extension `pv_reenter` |
| `conf/autoload_configs/lua.conf.xml` | Second `startup-script`: `pv_rec_upload.lua` |

Deleted: `scripts/lib/rec_notify.lua` (replaced by `lib/pv_rec.lua`), the
"simple bridge", Redis and `TEST_MODE` branches of `outbound_api.lua`,
`db_client.lookup_api_did`.

## 2. Entry

### Inbound

1. `inbound_router.lua` finds the number in `pv_fs_number` (enabled or not).
2. The engine emits `call.initiated`, then checks in this order. Each failure
   is a `refused` event and a SIP answer; nothing has been fetched or answered.

| Check | Refusal `what` / `code` | SIP |
|---|---|---|
| number enabled | `destination` / `number_disabled` | 603 |
| customer active | `destination` / `account_not_active` | 603 |
| `pv_max_inbound_seconds` readable | `limit` / `limits_unavailable` | 503 |
| `pv_max_inbound_seconds` ≥ 1 | `balance` / `insufficient_balance` | 603 |
| `max_concurrent_calls` is an integer ≥ 1 | `concurrency` / `limits_unavailable` | 503 |
| a slot is free (`limit hash pv pv_<customer_id> <max> !USER_BUSY`) | `concurrency` / `concurrency_limit` | 486 |
| the counter answers (`limit_usage hash pv pv_<id>` ≥ 1) | `concurrency` / `limits_unavailable` | 503 |
| the number has a voice URL | `url` / `no_voice_url` | 503 |

3. The engine sets, on this leg only and before it is answered:
   `rtp_timer_name=soft`, `jitterbuffer_msec=60:200`,
   `execute_on_answer_1=sched_hangup +<seconds> ALLOTTED_TIMEOUT` (the balance
   limit, at most 14400), `execute_on_answer_2=lua pv_leg.lua answered`.
4. It sends 180 (`ring_ready`), fetches the document, and answers only when an
   instruction needs media.

### API-placed leg

The API sends `bgapi originate {origination_uuid=…,pv_origin=rest,pv_call_sid=…,pv_customer_id=…,…}sofia/external/<to>@<sbc> &lua(outbound_api.lua)`.
The script runs when the far end has answered. It reads `pv_fs_call` by the
channel's own UUID; with no row, or when the database cannot be asked, the leg
is hung up (`CALL_REJECTED`) and nothing is fetched. The engine then checks:

| Check | Refusal `what` / `code` |
|---|---|
| `pv_origin` is `rest`; `pv_call_sid` = the row's `call_sid` = `CA` + the channel UUID; `pv_customer_id` = the row's customer | `destination` / `call_mismatch` |
| customer active | `destination` / `account_not_active` |
| `to_number` passes `outbound_policy.check_destination` | `destination` / `emergency_not_supported` or `destination_not_allowed` |
| the channel's `destination_number` is the row's `to_number`, its `origination_caller_id_number` (else `ani`) the row's `from_number`. Not `caller_id_number`: FreeSWITCH reports the dialed number there on an answered outbound leg | `destination` / `call_mismatch` |
| `max_duration_seconds` ≥ 1 | `balance` / `insufficient_balance` |
| `sched_hangup +<seconds> <uuid> ALLOTTED_TIMEOUT` answers `+OK` | `limit` / `limits_unavailable` |
| concurrency slot (as inbound) | as inbound |
| the call has a voice URL | `url` / `no_voice_url` |

These checks run after the carrier leg was placed: they stop a mismatched or
forbidden call from running a document and from lasting, but the pre-egress
refusal (including 911) is the API's (`POST /v2/calls`). The engine's check is
the second line.

The API must put `rtp_timer_name=soft,jitterbuffer_msec=60:200` in the
originate variables: a leg that is already answered cannot be given a timer.

### Live command

`uuid_transfer <uuid> pv_reenter XML pv_control` → `pv_reenter.lua` → the
engine reads its ids from the `pv_*` channel variables, requires
`pv_call_sid` to equal `CA` + the channel UUID, re-reads the limits and the
fallback URL from `pv_fs_number` / `pv_fs_call`, takes one command with
`pv_take_command(<uuid>)` and runs it. `redirect` (`args: {url, method}`) is
the only command; the URL gets the full run-time URL rule. No command, an
unknown command or an unreadable queue ends the call. The slot and the
duration limit taken at first entry stay as they are.

The script that was running when the transfer arrived sees a session that is
not ready and not hung up. It then does nothing more: no hang-up, no
`call.completed`, no action fetch.

## 3. Fetching instructions

- Budget: 3 s per attempt, 2 attempts on the URL, then the fallback URL the
  same way: at most 4 requests and about 12 s (plus at most 1 s of name
  resolution per host). A 4xx answer or an invalid document is not retried on
  the same URL. A hang-up stops the sequence.
- The request: form fields `CallSid, AccountSid, From, To, CallStatus,
  Direction, ApiVersion` plus the verb's own (`Digits`, `DialCallStatus`,
  `DialCallDuration`, `DialCallSid`, `RecordingSid`, `RecordingDuration`,
  `QueueResult`, `QueueSid`, `QueueTime`). POST body with the keys in bytewise
  order, or the same as a query string for GET. Headers: `X-Crag-Call-Sid`,
  the two signatures, and `X-Ingest-Secret` for the platform API base only.
- URL rule (`lib/pv_net.lua`), for the voice URL, the fallback URL, every
  `action` / `<Redirect>` / command URL and every media URL: http or https
  only, no userinfo, no IPv6 literal; https unless `WEBHOOK_ALLOW_HTTP=true`;
  the host is resolved (`timeout 1 getent ahostsv4`) and **every** address must
  be public and not one of the platform's own; the request is pinned to the
  first address (`curl --resolve`). The platform API base
  (`http://API_HOST:API_PORT`) is the one exception: fetched as it is, over
  http. IPv4 only. `WEBHOOK_ALLOW_HTTP` does not open private addresses.
- curl: configuration on standard input (`-K -`), `proto =https`,
  `max-redirs 0` (a 3xx is an error), `globoff`, `noproxy *`, only 2xx is a
  document, body capped at 64 KiB (`head -c`), status and timing read from a
  scratch file in `PV_DIR/f`.
- Signing (`lib/pv_sign.lua`): both headers of contract K5 on every fetch,
  inbound and API-placed. Secrets come from `pv_fs_signing_secret` by customer
  id, once per script run, and stay in Lua memory. No secret: the request is
  sent unsigned and the `fetch` event says `signed:false`. Secrets unreadable:
  nothing is sent (`signing_unavailable`).
- A follow-on fetch that fails (after the fallback) ends the call
  (`NORMAL_TEMPORARY_FAILURE`, `ended_by: error`). At most 10 follow-on
  documents and 1000 instructions per call.

## 4. Instructions

| Instruction | Honoured | Notes |
|---|---|---|
| `<Say>` | `voice`, `language`, `loop` (1–20) | SSML tags are stripped. Text with `$ { } \` \| [ ]` is refused (skipped) |
| `<Play>` | `loop` (1–20) | The engine downloads the file (URL rule, pin, 5 MiB, 10 s), keeps it 15 minutes in `PV_DIR/media` (at most 50 files) and plays the local copy. WAV and MP3 only, recognised by content |
| `<Pause>` | `length` (0–600) | Does not answer the call |
| `<Gather>` | `numDigits` (default unlimited), `timeout` (default 5 s), `finishOnKey` (default `#`, `""` = none), `action` (default: the current document URL), `method`, `actionOnEmptyResult` | Nested `<Say>` / `<Play>` / `<Pause>`; any key stops the prompt and is the first digit. No input: the next instruction runs. `input="speech"` is not supported. Digits are taken from RFC 2833 / SIP INFO events only: the engine runs no in-band tone detector, so a source that sends tones in the audio only is not heard |
| `<Dial>` | `timeout` (default 30 s), `timeLimit`, `callerId`, `hangupOnStar`, `answerOnBridge`, `record`, `action`, `method` | Children `<Number>`, `<Client>`, `<Sip>`, `<Conference>`, `<Queue>`. See section 5 |
| `<Record>` | `maxLength`, `timeout`, `finishOnKey`, `playBeep`, `action` (default: the current document URL), `method` | See section 6. `recordingStatusCallback` is ignored (recording callbacks come from the API) |
| `<Redirect>` | `method` | |
| `<Reject>` | `reason` | Before an answer: `busy` → 486, otherwise 603. After an answer the call just ends |
| `<Hangup>` | `reason` | |
| `<Stream>` | `url` | One-way fork, does not block |
| `<Connect><Stream>` | `url` | Ends when the peer does not connect within 5 s, disconnects or errors; the document continues. Audio flows one way (to the peer) |
| `<Conference>` | `muted`, `startConferenceOnEnter`, `endConferenceOnExit`, `beep`, `waitUrl`, `maxParticipants`, `video` | `record` is ignored in this build |
| `<Enqueue>` / `<Leave>` | `waitUrl`, `action`, `method` | mod_fifo; `waitUrl` is hold music only |

Keys do not interrupt `<Say>` or `<Play>` outside a `<Gather>`
(`playback_terminators=none` for the whole call).

## 5. `<Dial>` legs

- Targets ring one after another, each in its own `bridge`, until one answers.
- Before anything rings, each PSTN target must pass the destination policy
  (`emergency_not_supported` / `destination_not_allowed`) and have balance
  (`pv_max_call_seconds`; unreadable → `limits_unavailable`, 0 →
  `insufficient_balance`). Each leg needs a free concurrent-call slot
  (`limit_usage` read before the leg; at the limit → `concurrency_limit`).
- `<Sip>` is refused (`sip_dial_disabled`) unless `PV_SIP_DIAL_ENABLED=true`:
  it leaves from FreeSWITCH directly, not through the SBC. With the flag it
  must be `sip:user@public-host[:port]`; `username` / `password` are refused
  (`sip_credentials_not_supported`), so no SIP password is ever a channel
  variable.
- The leg is its own call: the engine chooses its UUID (`origination_uuid`),
  so its SID is `CA` + that UUID. Leg variables: `product_type=api`,
  `customer_id`, `pv_customer_id`, `pv_call_sid`, `pv_parent_call_sid`,
  `pv_parent_uuid`, `pv_direction=outbound-dial`, `force_process_cdr=true`
  (mod_json_cdr otherwise skips B-legs: `log-b-leg` is false),
  `execute_on_originate='limit hash pv pv_<id> -1'` (counts the leg),
  `execute_on_ring='lua pv_leg.lua ringing'`,
  `execute_on_answer_1='sched_hangup +<seconds> ALLOTTED_TIMEOUT'`
  (min of `timeLimit` and the balance), `execute_on_answer_2='lua pv_leg.lua answered'`.
  It does not carry `pv_origin`.
- The caller hears ringback (`ringback` and `transfer_ringback`), or the far
  end's early media. `answerOnBridge="true"` leaves an inbound caller ringing
  until the far end answers.
- `callerId` is presented only when the customer owns the number; otherwise
  the call's own Programmable Voice number.

## 6. Recordings

- Written to `PV_DIR/rec` (the compose tmpfs). Before a recording starts the
  directory must be a tmpfs with room for the longest file the recording can
  become; otherwise the recording is refused (`limit` /
  `recording_unavailable`) and the document continues.
- Longest recording: `PV_RECORD_MAX_SECONDS` (default 3600 s). `<Record>` stops
  there; `<Dial record>` stops recording there and the call goes on.
- When the file is closed the engine writes `<id>.job`, emits `recording`
  (`recording_uuid, seconds, channels, source`) and starts
  `luarun pv_rec_upload.lua <id>` (tries at 0, 5 and 20 s). The sweeper
  (start-up script) retries everything in the queue once a minute.
- Upload: `POST http://API_HOST:API_PORT/v1/recordings/ingest`, multipart,
  `X-Ingest-Secret`, fields `recording_uuid, customer_id, call_uuid, call_sid,
  duration_ms, channels, source, kind`. The secret is on curl's standard input.
- The audio and the entry are deleted only when the API answers 2xx with
  `"status":"ok"` and a non-empty `object_key`. Otherwise they stay queued.
  After `PV_REC_MAX_AGE_HOURS` (default 24) the audio is deleted and an `ERR`
  line is logged. One uploader works on an entry at a time (rename is the
  claim); a claim older than 15 minutes returns to the queue; audio with no
  entry for 30 minutes is deleted.
- The customer receives `RecordingSid` (the recording UUID) and
  `RecordingDuration` in the `action` request. No path and no URL leaves the
  engine.
- The queue does not survive a restart of the FreeSWITCH container (tmpfs).

## 7. Events

`CUSTOM` / `pv::event`, headers `PV-Event-Id` (UUIDv4), `PV-Call-Sid`,
`PV-Customer-Id`, `PV-At`, `PV-Type`; body JSON ≤ 8 KiB.

| Type | Emitted by | Detail |
|---|---|---|
| `call.initiated` | engine: inbound entry; each `<Dial>` leg | `direction, from, to, number_did, voice_url` (inbound) or `parent_call_sid` (leg), `node` |
| `call.ringing` | `pv_leg.lua` on a `<Dial>` leg | `{}` |
| `call.answered` | `pv_leg.lua` on an inbound leg and on a `<Dial>` leg | `{}` |
| `call.completed` | engine: at the end of every leg it ran, and for each `<Dial>` leg | `status, hangup_cause, sip_code, duration_seconds, billsec, ended_by` |
| `fetch` | engine, every attempt | `purpose, method, url, attempt, signed, status_code, latency_ms, bytes, error` |
| `verb` / `verb.done` | engine | `index, name, attrs` / `index, result` |
| `recording` | engine | `recording_uuid, seconds, channels, source` |
| `refused` | engine | `what, code, message` |

`ended_by`: `limit` (duration, balance or concurrency), `api` (hang-up cause
`MANAGER_REQUEST`, what `uuid_kill` gives by default), `error` (the engine
could not go on), `caller` / `callee` (the far end hung up). It is **absent**
when the document simply ended (`<Hangup>`, `<Reject>`, last instruction).

`verb` attributes are a fixed list; spoken text, `<Sip>` credentials and
stream URLs are never reported. URLs have their query cut at 256 characters.

Status callbacks to the customer are sent by the API, never by the engine.

## 8. Environment (FreeSWITCH container)

| Variable | Default | Meaning |
|---|---|---|
| `PV_DIR` | `/dev/shm/pv` | Working directory: `rec/`, `media/`, `f/`. Must be the compose tmpfs (`size=1g`) |
| `PV_SIP_DIAL_ENABLED` | `false` | Only exactly `true` allows `<Dial><Sip>` |
| `PV_RECORD_MAX_SECONDS` | `3600` | Longest recording (1–14400) |
| `PV_REC_UPLOAD_TIMEOUT` | `60` | One upload, seconds (5–600) |
| `PV_REC_MAX_AGE_HOURS` | `24` | Give-up age of a queued recording (1–168) |
| `FS_NODE_ID` | `freeswitch` | `node` in `call.initiated` |
| `WEBHOOK_ALLOW_HTTP` | `false` | Development: allow `http://` customer URLs (still public addresses only) |
| `API_HOST`, `API_PORT` | — | The platform API base (internal URL rule, recording upload) |
| `INGEST_SHARED_SECRET` | required | `X-Ingest-Secret` for the API base |
| `SBC_PROXY_IP` | `127.0.0.1` | Where `<Dial>` PSTN legs are sent |
| `TTS_ENGINE`, `TTS_DEFAULT_VOICE` | `tts_commandline`, `slt` | `<Say>` |
| `STREAM_SAMPLE_RATE` | `8000` | `<Stream>` |
| `CONF_AUDIO_PROFILE`, `CONF_VIDEO_PROFILE` | `default`, `video` | `<Conference>` |

Removed (no longer read): `WEBHOOK_HTTP_TIMEOUT`, `WEBHOOK_MAX_ATTEMPTS`,
`WEBHOOK_BACKOFF_MS`, `RECORD_DEFAULT_MAXLEN`, `REC_NOTIFY_TIMEOUT`.
`RECORDINGS_DIR` is no longer used by this engine.

API service: `PV_PUBLIC_BASE_URL` (public origin of the API, for
`RecordingUrl` in recording callbacks).

No image rebuild is needed: the engine uses `curl`, `getent`, `timeout`,
`stat`, `find` and `head`, all in the image. The FreeSWITCH container must be
recreated once for the new tmpfs and variables.

## 9. What changed

| Before | Now |
|---|---|
| API-placed calls skipped the destination policy; `+911` accepted | Policy on every leg; emergency and N11 refused |
| No concurrency limit; limits failed open | mod_hash limit per customer; every limit fails closed |
| No in-call balance protection | `sched_hangup` from `pv_max_inbound_seconds` / `max_duration_seconds` / `pv_max_call_seconds` |
| Inbound answered before the fetch; `<Reject>` could not reject; up to 31 s of dead air | Ring, fetch (≤ about 12 s), answer on first media instruction |
| Any HTTP answer was executed; no size cap; private addresses reachable | 2xx only, 64 KiB, resolve + pin, no redirects |
| Unsigned on API-placed calls; secret in `webhook_signing_secret` channel variable; signature on the command line | Signed everywhere; secrets only in Lua memory; curl config on standard input |
| Status callback to an invented `/status` URL | None from the engine (API outbox) |
| `<Play>` of a URL did not play | Downloaded and played from a tmpfs cache |
| `<Gather>`: no barge-in, hard-coded `flite\|kal`, digits kept in a variable when no `action` | Barge-in, engine voice, posts to the document URL, `actionOnEmptyResult` |
| `<Dial>`: silent while ringing; one bridge string; no child call; ran on after a failed `action` | Ringback, a bridge per target, child call with events and CDR, call ends on a failed `action` |
| `<Dial><Sip>` always on, passwords in channel variables | Off by default; credentials refused |
| Live redirect transferred to an extension that did not exist | `pv_control` / `pv_reenter`, for inbound and API-placed calls |
| `<Connect><Stream>` held a silent call until hang-up | Ends on connect timeout, disconnect or error |
| Recordings in plaintext on `/media/spool`, one upload attempt, spool path sent to the customer | tmpfs, queued upload with retries, deleted after acknowledgement, only the id leaves |
| No RTP timer or jitter buffer | Per leg, on legs the engine answers |
| `outbound_api.lua` could bridge by itself ("simple bridge") | Removed |

## 10. What the tests prove, and what only a live call can

Proven by `make test-lua` (the real scripts against a fake session; curl,
getent and files are simulated): every decision listed above, the exact
application arguments, dial strings, curl configuration, event bodies and
queue behaviour; the signatures against `tests/fixtures/pv_signature_vectors.json`.

Not provable without FreeSWITCH and a carrier; each has a check in
`docs/runbooks/PV_LIVE_TEST_MATRIX.md`:

1. `limit` / `limit_usage` behave as coded (486 at the limit; the counter is
   released at hang-up; `execute_on_originate` counts a `<Dial>` leg).
2. `execute_on_answer_1` / `_2` both run, on an engine answer and on a bridge
   answer; `sched_hangup` ends the call at the limit.
3. Settled on the sandbox, 2026-12-10: on an answered originated leg
   `destination_number` is the dialed number, `caller_id_number` is ALSO the
   dialed number (flipped), and the presented number is in
   `origination_caller_id_number` and `ani`. The engine compares those.
4. A transfer makes the running script see "not ready, not hung up"
   (`session:getState()`), so a redirect is not hung up by the old script.
5. `playback_terminators` stops `speak`, `playback` and `sleep` and reports the
   key (barge-in); `none` keeps `*` from stopping a `<Say>`.
6. `rtp_timer_name` and `jitterbuffer_msec` take effect on the leg.
7. curl 7.88 in the image accepts the configuration (`%{stderr}`,
   `%{exitcode}`, `--resolve`, `globoff`); `getent ahostsv4` and `timeout`
   exist; TLS verification against real certificates.
8. mod_shout plays a downloaded MP3; mod_sndfile a WAV.
9. `mod_audio_stream::connect` / `disconnect` / `error` events carry
   `Unique-ID` and reach `freeswitch.EventConsumer`.
10. `force_process_cdr=true` makes mod_json_cdr post the `<Dial>` leg's CDR,
    with `product_type=api`, `customer_id` and the leg's own `uuid`.
11. The second `startup-script` runs; `luarun pv_rec_upload.lua <id>` uploads;
    `PV_DIR` is a tmpfs inside the container.
12. 180 before the fetch and ringback during `<Dial>` as the caller hears them.
13. `pv_take_command` works through the database the media node reads (it
    writes: on a read replica it would fail and every redirect would end the
    call).
