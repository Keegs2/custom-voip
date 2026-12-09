# Programmable Voice — live-call test matrix (sandbox)

For the owner, on the sandbox VM (all-in-one `docker-compose.yml`, repository
at `/opt/revup`), after the Programmable Voice foundation build is deployed.
Engine reference: `docs/PV_ENGINE.md`. Every command is one line.

Order: A (deploy), B (setup), the Smoke section, then C, D and F. Section G
maps the 22 questions of the telephony review to the checks.

**911 is never dialled in this matrix.** The emergency refusal is tested
through the API only (check 3), and that check must show the call refused
before any SIP leaves the platform. Do not put 911, 933, 988 or an N11 number
in a document's `<Dial>` on a phone line you care about either: check 4 uses a
log and an event, not a carrier.

## Smoke — run these seven first

Do section A (deploy) and section B (setup) first, then these, in order. Each
one is an assumption about FreeSWITCH that the Lua specs cannot prove and that
breaks the product outright when it is wrong. Stop at the first failure and
send the output of section E's log command.

| # | Assumption | Do | Pass | Fail looks like |
|---|---|---|---|---|
| S1 | curl 7.88 in the image accepts the engine's configuration | `printf 'url = "file:///etc/hostname"\nproto = "=file"\nmax-time = 3\nmax-redirs = 0\nmax-filesize = 65536\ngloboff\nnoproxy = "*"\nresolve = "example.com:443:93.184.216.34"\nheader = "X-Test: 1"\n' \| sudo docker exec -i voip-freeswitch sh -c "curl -q -s -K - -o - -w '%{stderr}%{http_code} %{time_total} %{exitcode}' 2>/tmp/pv.meta \| head -c 65537 >/tmp/pv.body; cat /tmp/pv.meta; echo; wc -c </tmp/pv.body; rm -f /tmp/pv.meta /tmp/pv.body"` | First line `000 0.00… 0` (exit code 0), second line a number above 0 | An `option … is unknown` error, a missing third field, or `0` bytes: every fetch would fail |
| S2 | An API-placed leg matches the call the API recorded (`destination_number` / `caller_id_number`) | Place a call (helper in B) and answer; then `curl -sS "$API/calls/$SID/events" -H "Authorization: Bearer $KEY" \| grep -c call_mismatch` | `0`, and you heard the sentence | `1` or more: the leg was hung up `call_mismatch`. Send a `uuid_dump` of such a leg |
| S3 | `pv::event` reaches the API | Same call: `curl -sS "$API/calls/$SID/events" -H "Authorization: Bearer $KEY" \| grep -o '"type": *"[a-z.]*"' \| sort \| uniq -c` | Lines for `fetch`, `verb`, `verb.done` and `call.completed` | Only API-derived status events: the engine's events are not consumed |
| S4 | mod_hash `limit` counts a call and releases it | While a call to `$DID` (number → `long.xml`) is up: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "limit_usage hash pv pv_<customer id>"'`; hang up; run it again | `1` during the call, `0` after | An error text or empty reply: every call is refused `limits_unavailable`. A number that never returns to 0: the limit fills up |
| S5 | `execute_on_answer_1` schedules the duration limit on an inbound leg | While that call is up and answered: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show tasks"' \| grep -ci hangup`. The full proof is check 8 (the call is cut at the limit); run it right after the smoke section | `1` or more | `0`: no hang-up is scheduled, so inbound legs have no duration limit. Do not take real traffic until check 8 passes |
| S6 | `uuid_transfer` re-enters the engine and the old script lets go | Check 27 (live redirect of an inbound call) | The new document plays; the timeline has one `fetch` with `purpose: redirect` and exactly one `call.completed` | The call drops at the redirect, or two `call.completed` |
| S7 | `force_process_cdr` posts the CDR of a `<Dial>` leg | Check 24 (a `<Dial>` you answer), then `sudo docker exec -i voip-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT uuid, direction, billsec FROM cdrs WHERE product_type = '"'"'api'"'"' AND start_time > now() - interval '"'"'10 minutes'"'"' ORDER BY start_time"'` | Two rows for that call: the inbound leg and the leg to `$OTHER`, each with its own `uuid` | One row: the `<Dial>` leg is not billed |

## A. Deploy

1. Pull: `sudo git -C /opt/revup pull`
2. Apply the two database scripts (idempotent): `sudo docker exec -i voip-postgres sh -c 'for f in /docker-entrypoint-initdb.d/49_pv_core.sql /docker-entrypoint-initdb.d/50_pv_delivery.sql; do echo "== $f"; psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q -f "$f" || exit 1; done; echo ALL-APPLIED'` — expected last line: `ALL-APPLIED`.
3. Recreate the API and FreeSWITCH (FreeSWITCH gets a new tmpfs and variables; this drops calls in progress): `sudo docker compose -f /opt/revup/docker-compose.yml up -d --build api; sudo docker compose -f /opt/revup/docker-compose.yml stop freeswitch; sudo killall -9 freeswitch; sudo docker compose -f /opt/revup/docker-compose.yml up -d freeswitch`
4. The engine's directory is a tmpfs: `sudo docker exec voip-freeswitch sh -c 'stat -f -c "%T" /dev/shm/pv'` — expected: `tmpfs`.
5. Tools the engine runs exist: `sudo docker exec voip-freeswitch sh -c 'curl --version | head -1; command -v getent timeout stat find head'` — expected: curl 7.88 or newer and five paths.
6. The dialplan context is loaded: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "xml_locate dialplan context name pv_control"' | grep -c pv_reenter` — expected: `1` or more.
7. The recording sweeper started and nothing failed to load: `sudo docker logs voip-freeswitch 2>&1 | grep -E 'pv_rec_upload|api_voice.*cannot' | tail -5` — expected: no `ERR` line.
8. The views answer for the `freeswitch` role: `sudo docker exec -i voip-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SET ROLE freeswitch; SELECT count(*) FROM pv_fs_number; SELECT count(*) FROM pv_fs_call; SELECT count(*) FROM pv_fs_command; SELECT count(*) FROM pv_fs_signing_secret; SELECT pv_max_inbound_seconds(1)"'` — expected: five numbers, no error.

## B. Before the calls

You need:

- a test customer with the API product, an API key, one Programmable Voice
  number (below `$DID`, E.164) and a signing secret;
- your own mobile (`$ME`, E.164) and a second phone (`$OTHER`);
- an HTTPS server you control that serves the documents below (`$HOOK`, for
  example `https://hooks.example.com/pv`). A static file host works when the
  number's voice method is `GET` and each `action` uses `method="GET"`;
- a way to see the requests it receives (its access log with headers).

Set these once in the shell you paste from:

`export API=http://127.0.0.1:8088/v2 KEY='<api key>' DID='+1XXXXXXXXXX' ME='+1XXXXXXXXXX' OTHER='+1XXXXXXXXXX' HOOK='https://<your host>/pv'`

Three helpers used by the checks:

- Place a call: `curl -sS -X POST "$API/calls" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"from\":\"$DID\",\"to\":\"$ME\",\"url\":\"$HOOK/say.xml\",\"method\":\"GET\"}"` — prints the call resource; note `call_sid` (`export SID=CA…`).
- Timeline of a call: `curl -sS "$API/calls/$SID/events" -H "Authorization: Bearer $KEY"`
- Engine log of the last minutes: `sudo docker logs --since 5m voip-freeswitch 2>&1 | grep -E '\[api_voice\]|\[pv_' | tail -40`

Documents to serve (`<Response>` root in each):

| File | Body |
|---|---|
| `say.xml` | `<Response><Say>This is a test call. Goodbye.</Say></Response>` |
| `reject-busy.xml` | `<Response><Reject reason="busy"/></Response>` |
| `reject.xml` | `<Response><Reject/></Response>` |
| `play.xml` | `<Response><Play>$HOOK/tone.wav</Play><Play>$HOOK/tone.mp3</Play></Response>` (put a short WAV and MP3 there) |
| `gather.xml` | `<Response><Gather numDigits="4" method="GET" action="$HOOK/digits.xml"><Say>Please enter four digits. This prompt is long on purpose so that you can interrupt it by pressing a key at any time.</Say></Gather><Say>No input.</Say></Response>` |
| `digits.xml` | `<Response><Say>Thank you.</Say></Response>` |
| `dial.xml` | `<Response><Dial timeLimit="20" method="GET" action="$HOOK/after.xml">$OTHER</Dial></Response>` |
| `dial-aob.xml` | `<Response><Dial answerOnBridge="true" timeout="15">$OTHER</Dial></Response>` |
| `after.xml` | `<Response><Say>The other leg has ended.</Say></Response>` |
| `sip.xml` | `<Response><Dial><Sip>sip:test@sip.example.com</Sip></Dial><Say>S I P was refused.</Say></Response>` |
| `record.xml` | `<Response><Say>Record after the beep.</Say><Record maxLength="10" method="GET" action="$HOOK/after.xml"/></Response>` |
| `long.xml` | `<Response><Say loop="20">This call is waiting for a command.</Say></Response>` |
| `stream.xml` | `<Response><Connect><Stream url="wss://<a host with no WebSocket server>/s"/></Connect><Say>The stream ended.</Say></Response>` |
| `private.xml` | `<Response><Redirect method="GET">https://169.254.169.254/latest/meta-data/</Redirect></Response>` |
| `star.xml` | `<Response><Say>Press star now. It must not interrupt this sentence, which keeps going for a while so that you have time to press it.</Say></Response>` |

## C. Safety and money

| # | What | Do | Expected |
|---|---|---|---|
| 1 | API call reaches your phone and runs the document | Place a call (helper), answer | You hear the sentence, the call ends. `GET /calls/$SID`: `status: completed`, `price` and `billed_seconds` set. Timeline: `fetch` (`signed: true`, `status_code: 200`), `verb` Say, `call.completed` |
| 2 | The request is signed, both headers | Look at your server's log for check 1 | `X-Crag-Signature: t=…,v1=…` verifies with your secret over `"<t>." + URL as sent`; `X-Revup-Signature` present; `X-Crag-Call-Sid` = `$SID` |
| 3 | **Emergency refused by the API before any egress** | `sudo docker exec voip-kamailio sh -c 'kamcmd stats.get_statistics tmx: \| grep UAC'` (note the numbers), then `for n in +911 911 +1911 933 +411 +988; do curl -sS -o /dev/null -w "$n %{http_code}\n" -X POST "$API/calls" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"from\":\"$DID\",\"to\":\"$n\",\"url\":\"$HOOK/say.xml\"}"; done`, then the kamcmd command again and `sudo docker logs --since 2m voip-freeswitch 2>&1 \| grep -c 'sofia/external/911'` | Six lines ending `422`. The UAC counters are unchanged and the grep prints `0`: no INVITE was built. No row in `pv_calls` for these numbers |
| 4 | Emergency refused inside a document, without dialling | Do **not** serve a document that dials 911. The refusal is proven by `make test-lua` (`pv_engine_spec`: "emergency and service numbers are never dialed") | — |
| 5 | Premium and non-US/CA refused by the API | `for n in +19005550100 +18765550100 +442071234567; do curl -sS -o /dev/null -w "$n %{http_code}\n" -X POST "$API/calls" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"from\":\"$DID\",\"to\":\"$n\",\"url\":\"$HOOK/say.xml\"}"; done` | Three lines ending `422` (international enabled for the customer changes only the last two) |
| 6 | Concurrency limit, inbound | Set the customer's concurrent-call limit to 1. Call `$DID` from `$ME` with the number pointing at `long.xml`; while it talks, call `$DID` from `$OTHER` | The second caller gets busy (486). Its timeline: `refused` `concurrency_limit`, `call.completed` `busy`. After both hang up: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "limit_usage hash pv pv_<customer id>"'` prints `0` |
| 7 | Concurrency limit counts a `<Dial>` leg | Limit still 1, number → `dial.xml`. Call `$DID` | `$OTHER` does not ring. Timeline: `refused` `concurrency_limit`; you hear "The other leg has ended". Set the limit back (5 or more) |
| 8 | Balance protection on an inbound call | Give the customer a balance that buys about one minute inbound (check with `SELECT pv_max_inbound_seconds(<id>)` → about 60). Number → `long.xml`. Call and stay on the line | The call is cut at that many seconds. `call.completed`: `hangup_cause: ALLOTTED_TIMEOUT`, `ended_by: limit` |
| 9 | No balance: inbound refused, not answered | Balance to zero (`pv_max_inbound_seconds` → 0). Call `$DID` | Rejected at once (603), never answered, your server receives no request. Timeline: `refused` `insufficient_balance`. Restore the balance |
| 10 | Maximum duration of an API-placed call | Place a call with `"time_limit":20` and `"url":"$HOOK/long.xml"` | Cut at 20 s, `ended_by: limit` |
| 11 | `timeLimit` and balance on a `<Dial>` leg | Number → `dial.xml`. Call `$DID`, answer `$OTHER`, keep talking | The leg is cut at 20 s; you then hear "The other leg has ended". Two calls in `GET /calls?parent_call_sid=$SID`… the child has its own `price` and `billed_seconds` (this also proves the leg's CDR is posted: `force_process_cdr`) |
| 12 | Limits fail closed | `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "unload mod_hash"'`, call `$DID`, then `… -x "load mod_hash"` | The call is refused (503), not answered. Timeline: `refused` `limits_unavailable`. After the reload, a call works again |
| 13 | A leg the API did not record is hung up | `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "originate {pv_origin=rest}loopback/9196/public &lua(outbound_api.lua)"'` (9196 is the local echo test; nothing leaves the platform) | The leg is hung up at once; `sudo docker logs --since 1m voip-freeswitch 2>&1 \| grep outbound_api` shows `no call placed by the API has this channel's UUID`. No request reaches your server |

## D. Instructions on a live call

| # | What | Do | Expected |
|---|---|---|---|
| 14 | Fetch before answer; `<Reject>` rejects | Number → `reject-busy.xml`, call `$DID`; then → `reject.xml`, call again | Busy tone / rejection. `GET /calls/…`: `busy` then `failed`, `billed_seconds` 0, never `in-progress`. A SIP trace (Homer) shows 180 then 486, then 180 then 603, no 200 |
| 15 | Ringing while the server is fetched; dead webhook is bounded | Number → `https://<your host>/does-not-answer` (a port that drops packets), no fallback. Call and time it | You hear ringing, then the call fails after about 6 s (two 3 s tries); it is never answered. With a fallback URL that also drops: about 12 s. Timeline: `fetch` attempts with `error: timeout` |
| 16 | Fallback URL | Voice URL → a URL answering 500, fallback → `say.xml` | You hear the sentence. Timeline: two `fetch` `voice` with `http_500`, one `fetch` `fallback` 200 |
| 17 | An error page is not executed | Voice URL → a URL that answers 404 with `say.xml` as body, no fallback | Not answered, 503. One `fetch` with `http_404` |
| 18 | Redirects are not followed | Voice URL → a URL answering 302 to `say.xml` | Not answered. `fetch` `error: redirect_not_followed` |
| 19 | Run-time URL check | Number → `private.xml` | The call ends after the redirect is refused. Timeline: `refused` `what: url`, `code: url_not_allowed`. `sudo docker logs --since 2m voip-freeswitch 2>&1 \| grep -c 169.254` may show the refusal line but no request was made |
| 20 | `<Play>` of an HTTPS URL, WAV and MP3 | Number → `play.xml` | You hear both files. `sudo docker exec voip-freeswitch sh -c 'ls -la /dev/shm/pv/media'` shows one `.wav` and one `.mp3`. Call again within 15 minutes: your server gets no second request for the audio |
| 21 | `<Gather>` barge-in and digits | Number → `gather.xml`. Press `1` during the prompt, then `234` | The prompt stops at the first key. Your server receives `digits.xml?…Digits=1234…`. You hear "Thank you" |
| 22 | `<Gather>` with no input | Same, press nothing | After 5 s of silence you hear "No input" |
| 23 | A key does not interrupt `<Say>` outside `<Gather>` | Number → `star.xml`, press `*` | The sentence is spoken to the end |
| 24 | `<Dial>`: ringback, child call, `action` | Number → `dial.xml`. Call, let `$OTHER` ring, answer, hang up `$OTHER` | You hear ringback while `$OTHER` rings. `$OTHER` shows `$DID` as the caller. After it hangs up you hear "The other leg has ended"; your server got `after.xml?…DialCallStatus=completed&DialCallDuration=<n>&DialCallSid=CA…`. Timeline of the child: `call.initiated`, `call.ringing`, `call.answered`, `call.completed` |
| 25 | `answerOnBridge` | Number → `dial-aob.xml`. Call, do not answer `$OTHER` | Your phone keeps ringing (not connected) for 15 s, then the call ends unanswered; `billed_seconds` 0 |
| 26 | `<Dial><Sip>` is off | Number → `sip.xml` | You hear "S I P was refused". Timeline: `refused` `sip_dial_disabled`. No INVITE to `sip.example.com` in Homer |
| 27 | Live redirect, inbound call | Number → `long.xml`, call `$DID`, note the call's SID from `GET /calls?status=in-progress`, then `curl -sS -X POST "$API/calls/$SID/actions" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"action\":\"redirect\",\"url\":\"$HOOK/say.xml\",\"method\":\"GET\"}"` | Within a second the long sentence stops and you hear the test sentence, then the call ends normally. Timeline: `fetch` `purpose: redirect`; exactly one `call.completed` |
| 28 | Live redirect, API-placed call | Place a call with `long.xml`, answer, send the same action | Same result |
| 29 | Live redirect during a `<Dial>` | Number → `dial.xml`, connect `$OTHER`, send the redirect for the parent SID | `$OTHER` is disconnected, you hear the test sentence. No request for `after.xml` |
| 30 | Hang-up from the API | Number → `long.xml`, call, `curl -sS -X POST "$API/calls/$SID/actions" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{"action":"hangup"}'` | The call drops. `call.completed`: `ended_by: api` |
| 31 | `<Connect><Stream>` with no peer | Number → `stream.xml` | After at most about 5 s of silence you hear "The stream ended". Timeline: `verb.done` `connect_timeout` or `connect_failed`. The call does not stay open |
| 32 | Recording: tmpfs, upload, deletion | Number → `record.xml`. Speak 5 s, press `#`. Then `sudo docker exec voip-freeswitch sh -c 'ls -la /dev/shm/pv/rec; ls /media/spool/recordings 2>/dev/null \| head'` a minute later | Your server gets `after.xml?…RecordingSid=<uuid>&RecordingDuration=5…` and no `RecordingUrl`, no path. The `rec` directory is empty (uploaded and deleted); nothing new under `/media/spool/recordings`. `GET /recordings` lists it; the recording callback (API) carries `RecordingUrl` |
| 33 | Recording survives an API outage | `sudo docker compose -f /opt/revup/docker-compose.yml stop api`, call `$DID` (`record.xml` is fetched from your server, so the call works), record, hang up; `sudo docker exec voip-freeswitch sh -c 'ls /dev/shm/pv/rec'`; then `sudo docker compose -f /opt/revup/docker-compose.yml start api` and list again after two minutes | With the API down: one `.wav` and one `.job`. After it is back: empty, and the recording is in `GET /recordings` once (not twice) |
| 34 | Recording length limit | Number → a document with `<Record maxLength="5"/>`, keep talking | The recording stops at 5 s and the `action` is requested |
| 35 | Caller hangs up at each stage | Call `$DID` and hang up (a) while it rings before the document, (b) during `<Say>`, (c) during `<Gather>`, (d) while `$OTHER` rings in `<Dial>`, (e) during `<Record>` | Each call ends `canceled` (a) or `completed`, with exactly one `call.completed` (`ended_by: caller`), no further fetch after the hang-up, `$OTHER` stops ringing in (d), and the recording of (e) is uploaded |
| 36 | RTP timer and jitter buffer on the leg | During check 1 or 21: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "uuid_getvar <uuid of the call> rtp_timer_name"'` (the UUID is the SID without `CA`, with dashes) | `soft`. The prompt audio has no gaps or speed-up on a mobile |
| 37 | No secret in channel variables or the CDR | During a call: `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "uuid_dump <uuid>"' \| grep -ciE 'signing_secret\|voice_url\|X-Crag\|X-Revup'` | `0` |
| 38 | No secret on a command line | During check 15 (while it fetches): `sudo docker exec voip-freeswitch sh -c 'ps -eo args \| grep "[c]url"'` | The curl line shows only `-q -s -K - -o - -w …`: no URL, no header |
| 39 | Status callbacks come from the API, to the configured URL | Give the number a status callback URL on your server, events `initiated, ringing, answered, completed`; run check 1 | Your server receives the callbacks at that URL (not at `/status`), signed, in order. `GET /webhooks/deliveries?call_sid=$SID` lists them |
| 40 | A phone that is busy or does not answer (API-placed) | Place calls to `$OTHER` while it is busy, and without answering (`"timeout":15`) | `POST /calls` returns 201 at once both times; the calls end `busy` and `no-answer` |

## F. Carrier, media and load (the rest of the telephony review)

Homer is the sandbox's SIP capture (Grafana / qryn). "Trace" below means the
SIP ladder of the call there.

| # | What | Do | Expected |
|---|---|---|---|
| 41 | The carrier accepts the request URI and From as sent (10 digits) | Trace of check 1 (API-placed) and of check 24 (the `<Dial>` leg) | INVITE to the carrier with R-URI user = 10 digits and From user = the 10 digits of `$DID`; answered 180 / 200, not 403 / 404 / 484 |
| 42 | Carrier reject and unallocated number (API-placed) | Place a call to a number you know is not in service; time the `POST` with `curl -sS -o /dev/null -w '%{time_total}\n' …` | The `POST` returns 201 in well under a second. `GET /calls/$SID`: `status: failed`, `failure_reason` and `sip_code` set (404 / 480 / 503 as the carrier answered) |
| 43 | The signature on the wire | Capture one fetch on your server with its raw body and headers; verify with the recipe in the developer docs | Both headers verify. `t` is within a few seconds of the request |
| 44 | No secret in the stored CDR or in ESL events | After check 1: `sudo docker exec -i voip-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM cdrs WHERE product_type = '"'"'api'"'"' AND start_time > now() - interval '"'"'1 hour'"'"' AND (to_jsonb(cdrs)::text ILIKE '"'"'%signing_secret%'"'"' OR to_jsonb(cdrs)::text ILIKE '"'"'%X-Crag-Signature%'"'"')"'` and `sudo docker exec voip-freeswitch sh -c 'grep -rlE "signing_secret\|X-Crag-Signature\|X-Revup-Signature" /var/log/freeswitch/json_cdr 2>/dev/null \| wc -l'`; and check 37 during a call | `0` and `0` |
| 45 | CallStatus after a caller hang-up | With a status callback configured (check 39), call `$DID` and hang up during `<Say>` | The `completed` callback arrives at the configured URL with `CallStatus=completed` and `CallDuration`; hang up while it still rings (check 35a): `CallStatus=canceled` |
| 46 | Piper: time to first audio and CPU | Number → `say.xml`. Time from answer to the first word on three calls. During a call: `sudo docker stats --no-stream voip-freeswitch` | First audio within about a second for a short sentence (note the figure). Note CPU per `<Say>` |
| 47 | 20 concurrent `<Say>` | Raise the customer's concurrent-call limit to 25 and its API rate limit if needed; `for i in $(seq 20); do curl -sS -o /dev/null -X POST "$API/calls" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"from\":\"$DID\",\"to\":\"$ME\",\"url\":\"$HOOK/long.xml\",\"method\":\"GET\"}" & done; wait` toward numbers that answer automatically (a test line or the SIPp container; your mobile takes one). Watch `sudo docker stats --no-stream voip-freeswitch` | All legs speak without gaps; note the CPU. If speech starts seconds late or breaks up, Piper is the limit: note at how many calls |
| 48 | Audio quality with the per-leg timer and jitter buffer, per originating carrier | Call `$DID` once through each originating carrier the sandbox has (a number on each), documents `say.xml`, `play.xml`, `record.xml`; listen to the recording afterwards | Speech and files at normal speed, no gaps, no clipping at the start; the recording is clean. `uuid_getvar <uuid> rtp_timer_name` = `soft` (check 36) |
| 49 | DTMF as RFC 2833 from each carrier | Check 21 once per originating carrier; trace the call | Digits arrive as telephone-event (payload 101 in the SDP); the four digits are collected once each, none doubled |
| 50 | In-band-only DTMF | Call from a source that sends tones in the audio only (some PBX trunks) | **Not supported in this build:** the engine does not run an in-band tone detector, so `<Gather>` collects nothing. Record it as a known limit, not a failure |
| 51 | `<Dial>` results | Number → `dial.xml`; make `$OTHER` (a) busy, (b) not answer for the timeout, (c) reject the call | `after.xml` is requested with `DialCallStatus=busy`, `no-answer`, and `busy` or `failed` as the carrier signals the reject; `DialCallDuration=0`. You hear ringback in (b), then "The other leg has ended" each time |
| 52 | Session timers: a `<Dial>` past 15 and 30 minutes | Number → a document with `<Dial>$OTHER</Dial>` (no `timeLimit`), balance for an hour. Stay connected 35 minutes | The call is still up at 16 and at 31 minutes with audio both ways; the trace shows the refresh (re-INVITE or UPDATE) answered 200 on both legs |
| 53 | mod_audio_stream: frames, a closing peer, memory | Number → a document with `<Connect><Stream url="wss://<your WebSocket server>/s"/></Connect><Say>The stream ended.</Say>`. Log what the server receives; after 30 s close the socket from the server. Then repeat and leave it open 30 minutes, reading `sudo docker stats --no-stream voip-freeswitch` at the start and the end | Binary frames of 16-bit linear PCM, mono, 8000 Hz (20 ms = 320 bytes). On close you hear "The stream ended" within a second (`verb.done` `stream_ended`). Memory at 30 minutes is within a few MB of the start |
| 54 | A slow WebSocket peer | Same, with a server that stops reading for 20 s | The call's own audio path is unaffected (no effect on the caller); either frames resume or the verb ends. The call is never left silent and open; note which |
| 55 | A 60-minute `<Dial record>`, stereo | Number → `<Response><Dial record="record-from-answer-dual">$OTHER</Dial></Response>`, balance for more than an hour. Talk for 61 minutes. Then `sudo docker exec voip-freeswitch sh -c 'ls -la /dev/shm/pv/rec; df -h /dev/shm/pv'` twice, two minutes apart | Recording stops at 60 minutes (`PV_RECORD_MAX_SECONDS`), the call goes on. One `recording` event, `channels: 2`, `seconds: 3600`. The file (about 115 MB) is uploaded and the directory is empty at the second listing. Played back, the caller is on one channel and `$OTHER` on the other |
| 56 | Conference | Number → `<Response><Dial><Conference endConferenceOnExit="true">room1</Conference></Dial></Response>` for `$ME`'s call; a second number or a second document without `endConferenceOnExit` for `$OTHER`. Both call in; `$ME` hangs up | Both hear each other; a tone when the second joins and when one leaves; when `$ME` leaves, `$OTHER` is put out of the room and its document continues or ends. During the call `sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "conference list"'` shows one room `conf_<customer id>_room1` with two members |
| 57 | Queue | Number A → `<Response><Enqueue method="GET" action="$HOOK/after.xml">support</Enqueue></Response>`; number B (or a redirect) → `<Response><Dial><Queue>support</Queue></Dial></Response>`. `$ME` calls A, waits 20 s, `$OTHER` calls B | The two are connected. After the call `after.xml` is requested with `QueueResult=bridged` and `QueueTime` near 20. With nobody waiting, a call to B falls through at once (`verb.done` `no-answer`) |
| 58 | STIR on an API-placed call (only when signing is enabled on the SBC) | Trace of check 1 | The INVITE to the carrier has an `Identity` header; attestation A (the From is a number the platform owns). Note what `$ME` displays (verified badge or not) |
| 59 | CDR, billing and attribution of an inbound call with a `<Dial>` | After check 24: the query of S7, then `curl -sS "$API/calls/$SID" -H "Authorization: Bearer $KEY"` and the same for the child SID in its `legs` | Two CDR rows and two calls. The inbound leg: `billed_seconds` for its whole length at the inbound rate. The `<Dial>` leg: its own `billed_seconds` at the outbound rate to `$OTHER`. Both under the same customer. No per-call fee on either (that fee is for API-placed legs: compare with check 1) |
| 60 | Redis stopped: limits fail closed | `sudo docker compose -f /opt/revup/docker-compose.yml stop redis`; place a call (helper); call `$DID` from `$ME`; then `sudo docker compose -f /opt/revup/docker-compose.yml start redis` | `POST /calls` answers 503 `limits_unavailable` and nothing is dialled. The inbound call still works and is still limited: the engine's limits are mod_hash and the database, not Redis |
| 61 | Fork cost: calls per second | Each fetch starts one `sh` + `curl` (+ `getent` once a minute per host). With the SIPp container or a script, send inbound calls to `$DID` (`say.xml`) at 2, 5, 10 a second for a minute each; watch `sudo docker stats --no-stream voip-freeswitch` and the `latency_ms` of the `fetch` events | Note the rate at which `fetch` latency or time-to-ringback starts to grow. That is the ceiling of this engine until the engine service replaces the fork |
| 62 | Homer: both legs in one ladder | Search Homer for the call of check 24 by `$DID` | The inbound leg and the `<Dial>` leg appear in one ladder (the `<Dial>` INVITE carries `X-CID` = the inbound leg's Call-ID) |

## G. The 22 questions of the telephony review

| Q | Question | Checks |
|---|---|---|
| 1 | `<Play>` of an https URL | 20 (WAV and MP3, cache) |
| 2 | REST redirect and transfer on a live call | S6, 27, 28, 29, 30. "Transfer" as a separate REST action does not exist in `/v2`: redirect to a document with `<Dial>` is the transfer |
| 3 | How fast `POST /v2/calls` returns; busy / no-answer / carrier reject | 40, 42 |
| 4 | Carrier accepts the request URI and From (10 digits) | 41 |
| 5 | Signed on the wire; secret absent from the CDR JSON and ESL events | 2, 43, 44, 37 |
| 6 | Where the status callback goes; CallStatus after a caller hang-up | 39, 45 |
| 7 | Piper time-to-first-audio and CPU; 20 concurrent `<Say>` | 46, 47 |
| 8 | Quality with the per-leg RTP timer and jitter buffer, per carrier | 36, 48 |
| 9 | DTMF: RFC 2833 per carrier; in-band only; barge-in | 49, 50 (not supported), 21 |
| 10 | `<Dial>`: ringing audio; DialCallStatus; session timers past 15 and 30 minutes | 24, 51, 52 |
| 11 | `<Dial><Sip>` refused | 26 |
| 12 | mod_audio_stream: frame format, slow or closed peer, memory | 31, 53, 54 |
| 13 | Recording: 60-minute `<Dial record>`, spool cleaned, stereo | 32, 33, 34, 55 |
| 14 | Conference: two callers, tones, `endConferenceOnExit` | 56 |
| 15 | Queue: pairing, status and wait time | 57 |
| 16 | STIR on an API call | 58 |
| 17 | CDR of an inbound call with a `<Dial>`: rows, billed seconds, attribution, rating | S7, 11, 59 |
| 18 | Webhook failure as the caller hears it | 15, 16, 17 |
| 19 | Redis stopped: limits fail closed | 60 (and 12 for mod_hash) |
| 20 | Fork cost: sustained calls per second | 61 |
| 21 | Homer: A-leg and `<Dial>` B-leg in one ladder | 62 |
| 22 | `+911` through the API refused before any egress | 3 (API only; never dialled). Inside a document: check 4, proven by the Lua spec, not by a call |

## E. If a check fails

- Engine log: `sudo docker logs --since 10m voip-freeswitch 2>&1 | grep -E '\[api_voice\]|\[pv_|\[outbound_api\]' | tail -80`
- Every API-placed call ends `call_mismatch`: the originated leg's
  `destination_number` / `caller_id_number` are not what the engine expects
  (PV_ENGINE.md section 10, point 3). Send the output of
  `sudo docker logs --since 5m voip-freeswitch 2>&1 | grep -E 'call_mismatch' | tail -5` and a `uuid_dump` of such a leg.
- A redirect ends the call instead of running the new document: send the
  engine log of that call (point 4 or 13 of the same list).
- Roll back the engine: `sudo git -C /opt/revup checkout <previous commit>` and repeat step A.3.
