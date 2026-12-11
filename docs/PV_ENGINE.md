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
- **Same origin for the platform API base** (flows build, F5.2). A URL found
  inside a document (`action`, `<Redirect>`, `<Play>` and nested `<Play>`
  media, `waitUrl`, a `<Stream>` URL), absolute or relative, may point at the
  platform API base only when the document that contains it was itself
  fetched from the platform API base. In any other document it is refused
  exactly like a private address: a `refused` event (`url` /
  `url_not_allowed`, message `platform_address`), no request, no retry, and
  never the ingest secret. So a customer's server cannot make the engine call
  the platform's API, and once a platform document hands the call to a
  customer server (`<Redirect>` to a public URL) the call cannot return.
  "Where a document came from" is the URL that actually answered: a document
  served by the fallback URL is judged by the fallback URL.
  URLs the platform stored are not under this rule: the voice URL and the
  fallback URL (`pv_fs_number`, `pv_fs_call`) and the URL of a live command
  (`pv_call_commands`) are checked as before, so each may be the platform API
  base. The API decides what a customer may write there (`pv/urls.py`).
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
  (`NORMAL_TEMPORARY_FAILURE`, `ended_by: error`). When the call is already
  answered the engine first says, once, "We're sorry, this call can't be
  completed right now." (default voice, through the same checked path as
  `<Say>`). A call that is not answered yet hears nothing and is not answered.
  The first document of a call and the document of a live command are not
  follow-on documents: nothing is said for them.
- Follow-on documents per call, in two separate counters by the URL that is
  asked: at most 10 from customer servers, at most 60 from the platform API
  base (its documents are one step of a flow each). The next one is a `limit`
  / `too_many_redirects` refusal and the call ends. At most 1000 instructions
  per call in all.

## 4. Instructions

| Instruction | Honoured | Notes |
|---|---|---|
| `<Say>` | `voice`, `language`, `loop` (1–20) | SSML tags are stripped. Text with `$ { } \` \| [ ]` is refused (skipped) |
| `<Play>` | `loop` (1–20) | The engine downloads the file (URL rule, pin, 5 MiB, 10 s), keeps it 15 minutes in `PV_DIR/media` (at most 50 files) and plays the local copy. WAV and MP3 only, recognised by content |
| `<Pause>` | `length` (0–600) | Does not answer the call |
| `<Gather>` | `numDigits` (default unlimited), `timeout` (default 5 s), `finishOnKey` (default `#`, `""` = none), `action` (default: the current document URL), `method`, `actionOnEmptyResult` | Nested `<Say>` / `<Play>` / `<Pause>`; any key stops the prompt and is the first digit. No input: the next instruction runs. `input="speech"` is not supported. Digits are taken from RFC 2833 / SIP INFO events only: the engine runs no in-band tone detector, so a source that sends tones in the audio only is not heard |
| `<Dial>` | `timeout` (default 30 s), `timeLimit`, `callerId`, `hangupOnStar`, `answerOnBridge`, `record`, `ringAll`, `action`, `method` | Children `<Number>`, `<Client>`, `<Sip>`, `<Conference>`, `<Queue>`. See section 5. The `action` receives `DialCallStatus` (`completed`, `busy`, `no-answer`, `canceled`, `failed`), `DialCallDuration`, and `DialCallSid` when a leg was rung |
| `<Record>` | `maxLength`, `timeout` (seconds of silence that end it, default 5), `finishOnKey` (one key, default `#`), `playBeep`, `action` (default: the current document URL), `method` | See section 6. `recordingStatusCallback` is ignored (recording callbacks come from the API). An empty recording, or one refused for lack of room, posts nothing: the next instruction of the same document runs |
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

- Targets ring one after another, each in its own `bridge`, until one answers
  (all at once with `ringAll="true"`: see the end of this section).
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

### `ringAll="true"`: every number at once

`<Dial ringAll="true">` rings all its numbers together; the first to answer is
bridged and FreeSWITCH stops the others. Without the attribute (or with any
value but `true` / `1`) nothing above changes.

- **Who takes part.** Only numbers: `<Number>` children and the dial's own
  text. If the dial has a `<Sip>` or `<Client>` child, `ringAll` is ignored
  and the targets ring one after another as above.
- **At most 10 numbers.** More is one `limit` / `too_many_targets` refusal:
  nothing is looked up, nothing rings, `DialCallStatus=failed` (the `action`
  is fetched, or the document continues, as after any failed dial).
- **Before anything rings**, each number passes the destination policy and
  the balance check exactly as above; a refused number is left out with its
  own `refused` event. The same number twice rings once. Then the slots:
  `limit_usage` is read once, and only as many numbers as there are free
  slots ring, in document order; each number beyond that is a `concurrency` /
  `concurrency_limit` refusal. An unreadable counter refuses the whole dial
  (`limits_unavailable`). When no number is left the dial fails as today.
  When exactly one is left it is dialled as an ordinary single leg.
- **One bridge, one call per leg.** The dial string is
  `{shared}[leg]sofia/external/<n1>@<sbc>:5060,[leg]sofia/external/<n2>@<sbc>:5060`.
  Per leg (`[...]`): `origination_uuid` (so the SID is `CA` + that UUID),
  `pv_call_sid`, and `execute_on_answer_1='sched_hangup +<seconds> ALLOTTED_TIMEOUT'`
  with that number's own balance bound. Shared (`{...}`): everything else in
  the list above, including `force_process_cdr=true` and
  `execute_on_originate='limit hash pv pv_<id> -1'`, which FreeSWITCH runs on
  each leg: each ringing leg holds one slot and gives it back when that leg
  hangs up.
- **`ignore_early_media=true`** on this bridge only. With several legs
  FreeSWITCH otherwise treats the first leg that sends early media (the
  carrier's 183) as the one to connect and stops the rest. The caller hears
  the engine's ringback, never a far end's early media.
- **CDRs.** One per leg, as for any `<Dial>` leg. The answered leg's CDR
  carries its answered time. A leg that was stopped because another answered
  ends with hang-up cause `LOSE_RACE`, was never answered and has zero billed
  seconds: it costs nothing. (If two phones answer in the same instant,
  FreeSWITCH keeps one and hangs the other up at once; that second leg was
  answered for a moment and its CDR says so.)
- **Events.** `call.initiated` for every leg before the bridge;
  `call.ringing` / `call.answered` from each leg; `call.completed` for every
  leg after it. Status of a leg: the answered one `completed`; a leg stopped
  by another's answer `canceled` (`hangup_cause: LOSE_RACE`); any other leg
  by its own cause (`busy`, `no-answer`, `canceled` when the caller gave up,
  `failed`). FreeSWITCH lists each leg's cause in `originate_causes`; a leg
  it does not name ended as the bridge as a whole did.
- **Which leg answered:** the peer FreeSWITCH bridged (`last_bridge_to`), else
  the leg whose answer hook reported itself (`pv_dial_answered_uuid`, written
  by `pv_leg.lua`), else the first leg.
- **What the `action` receives.** A leg answered: `DialCallStatus=completed`,
  `DialCallSid` and `DialCallDuration` of that leg. Nobody answered: one
  status, the first of these that any leg ended with: `no-answer` (a phone
  rang until the timeout), `busy`, `canceled`, `failed`; `DialCallSid` is the
  first leg in document order that ended with that status;
  `DialCallDuration=0`. So one busy and one unanswered phone is `no-answer`;
  `busy` means no phone rang out and at least one was busy.
- Recording (`record`) is on the caller's leg and is unchanged: one recording
  for the dial.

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
| `call.completed` | engine: at the end of every leg it ran, and for each `<Dial>` leg (every leg of a `ringAll` dial) | `status, hangup_cause, sip_code, duration_seconds, billsec, ended_by` |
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

Added by the flows build (`tests/lua/spec/pv_flows_spec.lua` proves the
decisions, the dial string, the events and the requests; these need a call):

14. `ringAll`: `[origination_uuid=…]` inside the leg brackets gives each leg
    that UUID (each leg's CDR `uuid` and `pv_call_sid` agree); both phones
    ring at the same moment; answering one stops the other within about a
    second.
15. `ringAll`: with `ignore_early_media=true` a carrier 183 on one leg does
    not stop the other leg, and the caller hears ringback until an answer.
16. `ringAll`: the losing leg's CDR is posted (`force_process_cdr`), has
    `hangup_cause=LOSE_RACE`, zero billed seconds and is rated at zero.
17. `ringAll`: `limit_usage hash pv pv_<id>` shows one slot per ringing leg
    and returns to the caller's own slot when the losers stop;
    `execute_on_ring` and both `execute_on_answer_*` run on each leg from the
    shared `{...}` block.
18. `ringAll`: `originate_causes` on the caller's channel has the form the
    engine reads (`<leg uuid>;<CAUSE>` per leg) and `last_bridge_to` is the
    answered leg's UUID (`uuid_dump` of the caller's channel after the dial).
    If either differs, statuses fall back to the bridge's own result and the
    answered leg to the answer hook; nothing fails.
19. The apology after a failed follow-on fetch is heard once, in the default
    voice, and the call then ends.
20. A flow document (platform API base) with 12 or more menu steps runs past
    the old limit of 10; a customer document that names the platform API base
    in an `action` is refused (`refused` event, message `platform_address`).
