# x402 demo: telephony

How a paid call becomes a phone call, what protects it, what the owner sets and
checks on the sandbox VM, and what only a real call can prove.

Code: `service/x402demo/calls/`. Tests: `tests/calls/` (offline; the real-call
driver is tested against a scripted fake Event Socket server on a loopback
socket). **Nothing under `docker/` is changed or needed.**

## 1. Two drivers

`X402_CALL_DRIVER` picks one. Both implement `CallDriver` in `contracts.py`.

| | `simulated` (default) | `esl` |
|---|---|---|
| What happens | The call exists only in the service process, in real elapsed time | A real call on the sandbox FreeSWITCH, through the SBC and the carrier |
| Numbers | Any valid United States / Canada number | Only numbers in `X402_ALLOWED_DESTINATIONS` |
| `sim` options | Honoured | Refused (`sim_not_supported`) |
| Costs real money | No | **Yes, to Granite**: the carrier bills the minutes (section 7) |

### Simulated outcomes

`sim.ring_seconds` is how long the call rings before its outcome, capped at the
ring timeout.

| `sim.outcome` | Result |
|---|---|
| `answer` | Answers after `ring_seconds`. If that is longer than the ring timeout: `no_answer` at the ring timeout |
| `no_answer` / `busy` / `failed` | Ends unanswered after `ring_seconds` with that cause; `billsec` 0 |

`sim.remote_hangup_after` (seconds after the answer) ends the call as
`callee_hangup` and bills exactly that time, rounded up. Otherwise the call
lasts until the service hangs it up, and `billsec` is the measured answered
time rounded up. A timer never fires exactly on time, so the simulated clock
forgives the first 50 ms past a whole second (a hang-up armed for 120 s bills
120, not 121). A real switch gets no such allowance: see section 3.

A capped call (`CallRequest.max_seconds`) ends itself at the maximum with
`max_duration`, billed at exactly the maximum, whether or not the service's
own timer hangs up as well. A far-end hang-up scripted before the maximum
comes first.

## 2. How a real call maps to the switch

The demo service holds one Event Socket connection to FreeSWITCH (its own
small asyncio client, `calls/esl_client.py`). For each paid call it sends one
command:

```
bgapi originate {origination_uuid=<uuid>,origination_caller_id_number=<X402_ESL_CALLER_ID>,origination_caller_id_name=<same>,originate_timeout=<ring timeout>,ignore_early_media=true,execute_on_answer=sched_hangup:+<lease>,customer_id=<X402_ESL_CUSTOMER_ID>,product_type=api,direction=outbound,x402_demo=true,x402_call_id=<call id>,sip_h_X-Carrier=primary}sofia/external/<11 digits>@<X402_ESL_SBC_PROXY> &echo()
```

| Part | Why |
|---|---|
| `sofia/external/<digits>@<SBC>` + `sip_h_X-Carrier=primary` | The same route the platform's own outbound calls take (`docker/api/src/services/esl_client.py`, `outbound_api.lua`): external profile, Kamailio `route[TO_CARRIER]`, the zone's first Bandwidth PoP. The digits go without `+`, as the platform's Lua bridges send them |
| `origination_uuid` | Derived from the call id (UUID v5). It is `switch_uuid` in the demo's call record and `cdrs.uuid` on the platform. Because it is derived, a call can still be ended by id after the demo service has restarted |
| `originate_timeout` | The switch itself stops ringing at the ring timeout |
| `ignore_early_media=true` | Ringback or an announcement is not an answer |
| `execute_on_answer=sched_hangup:+<lease>` | The lease, armed by the switch itself at the instant of answer (section 4) |
| `customer_id`, `product_type`, `direction` | Attribute the platform's call record (section 7) |
| `x402_demo`, `x402_call_id` | Mark the channel as the demo's (`uuid_dump`, the JSON call record on disk) |
| `&echo()` | What the answered leg is connected to (below) |

**What the person who answers hears.** A three-note chime
(`uuid_broadcast … tone_stream://…`, generated, no file), then their own voice
(`echo`). Why `echo`:

- It is a core application with no file behind it. The prompt set is optional
  in the image (`INSTALL_SOUNDS=false` skips it); a missing file would end the
  call at answer.
- It does nothing else. No dialplan, no Lua, no bridge and so no second leg,
  no transfer, no recording, no reaction to key presses. Nothing the far end
  does can make the switch place another call.
- It sends audio only while it receives audio. If the far end sends no audio
  at all for 60 s the profile's `rtp-timeout-sec` ends the call; the demo
  reports that as `failed`.

Every value in that command is checked immediately before it is used:
the call id against `call_` + 20 hex characters, the destination against
`+1NXXNXXXXXX` **and** the allow-list again, the ring timeout as a whole number
1–120, the SBC address as `host:port`, the caller ID as E.164, the customer id
as a number. Nothing from a request body is ever put in a command as it came.
The client also refuses to send any command containing a line break.

Other commands the driver sends: `uuid_kill <uuid> NORMAL_CLEARING` (hang up),
`sched_del <uuid>` + `sched_hangup +<lease> <uuid> ALLOTTED_TIMEOUT` (move
the lease), `sched_api <time> x402max-<uuid> uuid_kill <uuid> ALLOTTED_TIMEOUT`
(the paid maximum of a capped call, once), `uuid_broadcast` (the chime). It subscribes to three events:
`CHANNEL_ANSWER`, `CHANNEL_HANGUP_COMPLETE`, `BACKGROUND_JOB`.

## 3. Answer, answered time, hang-up cause

- **Answer** = the switch's `CHANNEL_ANSWER` for the call's channel.
  `answered_at` is the switch's own answer time.
- **`billsec`** comes from the switch's hang-up record
  (`CHANNEL_HANGUP_COMPLETE`): `billmsec` rounded **up** to whole seconds
  (12.001 s is 13). If `billmsec` is absent, the switch's answer and hang-up
  timestamps are used. `detail.billsec_source` in the call record says which:
  `switch_billmsec`, `switch_times`, or `driver_clock`.
- `driver_clock` appears only when the switch gave no hang-up record: the
  Event Socket connection was lost, the switch no longer had the channel, or it
  never confirmed a hang-up within 5 s. The answered time is then the service's
  own measurement up to that moment.
- The platform's own call record floors the same call (`billsec` 12). The two
  can differ by one second; the demo's bill is its own.
- A service hang-up at exactly N seconds is measured by the switch at N plus
  the few tens of milliseconds the hang-up takes, so it rounds up to N+1. The
  service caps a capped call's billable time at what was paid for.

| What happened | `hangup_cause` | `hangup_by` |
|---|---|---|
| Service called `hangup(…, "caller_hangup")` | `caller_hangup` | `caller` |
| Service called `hangup` with `max_duration` / `payment_lapsed` / `service_restart` / `failed` | that cause | `service` |
| Capped call: the fixed hang-up in the switch came due (switch cause `ALLOTTED_TIMEOUT`, answered time at or past the maximum) | `max_duration` | `service` |
| Far end hung up (`recv_bye`), also when it beat a service hang-up | `callee_hangup` | `callee` |
| Unanswered, switch cause `USER_BUSY` | `busy` | `callee` |
| Unanswered, `NO_ANSWER`, `NO_USER_RESPONSE`, `PROGRESS_TIMEOUT`, `ALLOTTED_TIMEOUT`, `ORIGINATOR_CANCEL`, `RECOVERY_ON_TIMER_EXPIRE` | `no_answer` | `switch` |
| Unanswered, anything else (rejected, unallocated, carrier failure) | `failed` | `switch` |
| Answered, ended by the switch or network (media timeout, the lease, a lost Event Socket connection) | `failed` | `switch` |
| The driver stopped | `service_restart` | `service` |

The raw switch cause is kept in `detail.switch_hangup_cause`.

`on_end` is delivered exactly once for every originate that returned normally.
If the switch reports an answered call whose answer event was missed,
`on_answer` is delivered first.

## 4. The safety net

In the order a call meets it:

1. **Destination.** United States and Canada only. Refused: emergency and
   every three-digit service code, 900 / 976 / directory assistance,
   toll-free, non-geographic codes (5XX, 600, 700, 710 …), the other countries
   that share `+1` (the Caribbean call-back fraud destinations), everything
   international. Then the allow-list, which never lifts those rules.
2. **Capacity.** `X402_MAX_CONCURRENT_CALLS` (the service).
3. **Ringing.** `originate_timeout` in the switch. If the switch still has not
   ended the attempt 2 s after the ring timeout, the driver ends it.
4. **Talking: two hang-ups scheduled inside the switch.** Both live in
   FreeSWITCH's own scheduler, so neither needs the demo service to be alive
   when it comes due.

**The lease (every call).** A hang-up a short time ahead, which the driver
keeps moving forward while the service process is alive.

- Size: `max(20, min(X402_OPEN_INITIAL_SECONDS, X402_OPEN_EXTEND_SECONDS) + X402_OPEN_GRACE_SECONDS)`,
  33 s with the defaults: one paid block plus the grace the service allows.
- Armed by the switch itself at answer (`execute_on_answer`), then re-armed
  by the driver to "now + lease" every third of it: `sched_del <uuid>` and
  `sched_hangup` in one write, so the switch has both or neither.
- If the process dies, hangs, or loses the switch, nothing moves it and the
  switch ends the call within the lease (cause `ALLOTTED_TIMEOUT`, reported
  `failed`). This is what bounds an open-ended call: the service ends it with
  `hangup(…, "payment_lapsed")`, and the lease is the net under that.

**The paid maximum (capped calls only).** A second hang-up, fixed at
`max_seconds` after the answer, that nothing moves.

- Armed once, by the driver, in the same write as the first lease refresh:
  `sched_api <answer second, rounded up, + max_seconds> x402max-<uuid> uuid_kill <uuid> ALLOTTED_TIMEOUT`.
- It sits in its own scheduler group (`x402max-<uuid>`). The lease refresh
  deletes only the channel's own group (`sched_del <uuid>`), so it can neither
  remove nor postpone the maximum. The driver has no command that touches the
  `x402max-` group after arming it.
- It is counted from the switch's own answer time and rounded **up** to the
  scheduler's one-second step: the payer gets at least what was paid for, and
  the call ends within about a second after it. `billsec` is still what the
  switch measured (so `max_seconds` or one or two more); the service caps the
  billable time at `max_seconds`.
- The service usually hangs up at the same moment with `max_duration`.
  Whichever lands first ends the call; it is reported once, as `max_duration`.
- It is armed at answer, not at originate, because it is counted from the
  answer. If the service dies between originate and answer, the maximum is
  never armed, and the lease (armed by the switch) ends the call instead,
  sooner.
- If the call ends early, the scheduled task remains until its time and then
  kills a channel that no longer exists: harmless.

A call whose lease or maximum the switch refuses to arm is hung up at once.

**Lost Event Socket connection.** The driver can then neither see nor end a
call, so it reports every call ended at once (`failed`, answered time by its
own clock), reconnects with back-off, and on reconnect sends `uuid_kill` for
each of them. Meanwhile the lease is what ends them.

**Service restart.** On stop the driver hangs up every call and waits up to
2 s for the switch's records. After a crash the lease ends the calls; when
the restarted service calls `hangup` for the calls it finds in its store, the
driver sends `uuid_kill` for the derived channel id even though it no longer
knows the call.

## 5. What the owner sets on the sandbox VM

In `demos/x402/.env` (never committed):

| Variable | Value |
|---|---|
| `X402_CALL_DRIVER` | `esl` |
| `X402_ESL_HOST` | `127.0.0.1` (see "Access" below) |
| `X402_ESL_PORT` | `8021` |
| `X402_ESL_PASSWORD` | The platform's `ESL_PASSWORD` |
| `X402_ESL_SBC_PROXY` | `<SBC_PROXY_IP>:5060`, the address FreeSWITCH itself bridges to (on the all-in-one sandbox this is `SBC_INTERNAL_IP`) |
| `X402_ESL_CALLER_ID` | A number the sandbox owns, E.164. The SBC signs STIR attestation A on the From number, and the carrier authenticates on it; it must not be a number we do not own |
| `X402_ESL_CUSTOMER_ID` | A sandbox customer created for the demo, not a real tenant |
| `X402_ALLOWED_DESTINATIONS` | The phones that will be called, E.164, comma separated. Keep it to phones you hold |
| `X402_MAX_CONCURRENT_CALLS` | `1` or `2` |

Copy the password without showing it:

```
sudo sh -c 'printf "X402_ESL_PASSWORD=%s\n" "$(grep -E "^ESL_PASSWORD=" /opt/revup/.env | cut -d= -f2-)" >> /opt/revup/demos/x402/.env'
```

Find the SBC address:

```
sudo grep -E "^(SBC_PROXY_IP|SBC_INTERNAL_IP)=" /opt/revup/.env
```

**Access to the Event Socket (needs a decision).** FreeSWITCH admits Event
Socket clients from loopback and from one other address, the platform API
(`event_socket` list in `acl.conf.xml`, `ESL_API_IP`). A container on a Docker
bridge network is neither, and is refused. Without touching the platform, the
demo service must therefore reach port 8021 **as loopback**: run the `service`
container with host networking on the FreeSWITCH host (`network_mode: host`,
and then no published port mapping), or run the service directly on the host.
Do not relay the port onto a bridge address and do not widen the access list.
Port 8021 stays closed in the firewall.

## 6. Checks on the sandbox VM

Each is one line, run on the VM.

Before the first call:

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show api" | grep -E "^(originate|uuid_kill|uuid_broadcast|sched_hangup|sched_del|sched_api),"'
```
Expect six lines. A missing `sched_del`, `sched_hangup` or `sched_api` means the in-switch hang-ups cannot work: stop.

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show application" | grep -E "^(echo|sched_hangup),"'
```
Expect two lines.

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "sofia status" | grep external'
```
Expect the `external` profile `RUNNING`.

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "acl 127.0.0.1 event_socket"'
```
Expect `true`. Repeat with the address the demo service connects from if it is not loopback; `false` means it will be refused.

```
curl -s http://127.0.0.1:8402/health
```
Expect `"driver": {"ok": true, "driver": "esl", "detail": "connected to the switch at …"}`. `rejected the password` or `refused this address` name the problem.

During an answered test call (take `<uuid>` from `switch_uuid` in the call record):

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show channels"'
```
One channel, application `echo`, towards the SBC.

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "uuid_dump <uuid>" | grep -E "x402|customer_id|product_type|execute_on_answer"'
```
The demo's markers, the customer id, `product_type: api`.

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show tasks" | grep <uuid>'
```
Open-ended call: **exactly one** line, in group `<uuid>`, and its time moves forward about every 11 s. Capped call: that line **plus one** in group `x402max-<uuid>` whose time never changes and equals the answer time plus `max_seconds`. Two lines in group `<uuid>`, or a lease time that does not move, means the lease is not being replaced: the call will be cut at 33 s. A missing or moving `x402max-` line means the fixed maximum is not working: stop.

The maximum test. Place a capped call of 30 s, answer it, and do not hang up. It must end within 30 to 32 s, recorded as `max_duration`.

The crash test (the one that matters). With an answered open-ended call up:

```
sudo docker compose -p x402-demo kill service
```
The phone must go dead within the lease (33 s by default), with no demo service running. Then:

```
sudo docker exec voip-freeswitch sh -c '/usr/local/freeswitch/bin/fs_cli -p "$ESL_PASSWORD" -x "show channels"'
```
Expect `0 total`.

After any call, the platform's record:

```
sudo docker exec voip-postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT uuid, customer_id, product_type, direction, destination, billable_ms, hangup_cause, rated_at, total_cost FROM cdrs WHERE product_type = '"'"'api'"'"' ORDER BY start_time DESC LIMIT 5"'
```
`uuid` equals the demo's `switch_uuid`, `customer_id` is the demo customer, `rated_at` and `total_cost` are empty.

## 7. What the platform does with the call record

- FreeSWITCH posts its usual JSON call record to the platform API
  (`mod_json_cdr` → `/v1/cdrs/ingest`). The demo cannot switch that off and
  does not try.
- It lands in `cdrs` under **`customer_id = X402_ESL_CUSTOMER_ID`**,
  `product_type = api`, `direction = outbound`, `uuid` = the demo's
  `switch_uuid`. It shows wherever that customer's calls show (call records,
  reporting, the live-call view while it is up).
- **The platform does not rate or debit it.** Ingest only stores the record.
  `rate_cdr()` runs only when an administrator calls
  `POST /v1/cdrs/{uuid}/rate`; nothing calls it automatically and there is no
  trigger. If someone does rate one of these records, the demo customer's
  platform balance is debited at that customer's outbound rate and a `usage`
  ledger row is written. Hence a dedicated demo customer, and do not rate
  these records.
- The demo's bill (x402, test USDC) and the platform's record are separate
  books. Nothing reconciles them.
- **The carrier bills Granite real money** for every answered minute, while
  the payer pays in free test tokens. The allow-list and
  `X402_MAX_CONCURRENT_CALLS` are what bound that.
- The call skips the platform's Lua. Its per-customer call-rate limits,
  outbound policy and fraud checks do not run; the demo's own destination
  rules and allow-list stand in for them. 911 is refused before any payment
  is asked for.

## 8. What cannot be proven without a real call

The tests prove the driver against a scripted Event Socket. They cannot prove
that the sandbox FreeSWITCH, the SBC and the carrier behave as scripted. The
first real call must confirm each of these:

1. The SBC accepts the originate from the external profile with
   `X-Carrier=primary`, the digits without `+`, and the carrier completes it
   with the chosen caller ID.
2. `&echo()` gives two-way audio on an originated leg, and the chime is heard.
3. `CHANNEL_ANSWER` arrives at the real answer, not on ringback.
4. `CHANNEL_HANGUP_COMPLETE` carries `variable_billmsec`, the answer and
   hang-up times and `variable_sip_hangup_disposition` (`recv_bye` when the
   phone hangs up, `send_bye` when the service does). Check `hangup_by` and
   `detail.billsec_source = switch_billmsec` in the call record for both.
5. `execute_on_answer=sched_hangup:+N` arms a hang-up at answer, and
   `sched_del <uuid>` removes the channel's scheduled hang-ups (`show tasks`,
   section 6). If `sched_del` does not remove them, every call is cut at the
   lease: fail-safe, and obvious.
6. The paid maximum, all from FreeSWITCH's source as remembered, none
   checkable in the repo:
   - `sched_api <epoch second> <group> <command>` takes an absolute time
     without a prefix (`+` is relative, `@` repeats) and answers `+OK`;
   - a group name of the form `x402max-<uuid>` is accepted;
   - `sched_hangup` files its task under the channel uuid as group, and
     `sched_del <uuid>` deletes that group only, never `x402max-<uuid>`;
   - a scheduled `uuid_kill <uuid> ALLOTTED_TIMEOUT` reports the hang-up with
     cause `ALLOTTED_TIMEOUT` and `variable_billmsec` at or past the maximum
     (if the cause differs, the call still ends on time but is recorded
     `failed` instead of `max_duration`);
   - the switch's clock, the answer timestamp and the scheduler agree to
     within a second.
   The `show tasks` check and the maximum test in section 6 settle all five.
7. The crash test in section 6.
8. No answer and busy: let an allowed phone ring out, and call one that is
   engaged; the record must say `no_answer` / `busy` with nothing charged.
9. The platform's call record appears as section 7 says.
10. A call longer than 15 minutes survives the SIP session refresh (the SBC
   adds `Session-Expires: 1800`).
11. The Event Socket admits the demo service (section 5, "Access").

## 9. Binding to the real products later

**Outbound API call** (`POST /v1/calls` on the platform). The same shape as the
capped call here. The route authorises a ceiling (`upto`) or the first block
of a channel (`batch-settlement`) before it originates; the call is placed the
platform's way (`originate_call`, `outbound_api.lua`, the platform's failover
and policy); the platform's own rated call record replaces this demo's rating,
and `capture` is called with what `rate_cdr()` returns. The driver then
becomes a thin adapter over the platform's Event Socket client and its call
record ingest, and keeps the two in-switch hang-ups of section 4.

**Build-a-Bot Operations Worker job.** A job in which a bot places a call is
also started by the payer, over HTTP, before any telephony happens. The job
request is the paid resource: quote it, authorise a ceiling for the whole job
(calls plus any other metered work), run it, rate its call records when it
finishes, capture the total once. A long-running job is the open-ended case:
a channel, a voucher per block of work, a later billing run.

**Why inbound products cannot be paid per call.** x402 charges an HTTP
request: the payer asks for something, receives a 402 with a price, signs, and
asks again. An inbound call (call forwarding, a SIP trunk number, voicemail,
an IVR) has none of that. It arrives from the carrier as SIP; the caller is a
stranger with no wallet; the customer who owes for the call is not part of
the exchange and cannot be asked to sign while the phone rings; and a call
cannot be answered with "payment required" or held for a signature without
becoming seconds of dead air. So inbound usage is paid ahead or afterwards,
never per call: a prepaid balance topped up with `exact`, or a
`batch-settlement` channel the customer funds and whose vouchers their agent
signs as usage accrues, with the call records rated and claimed in a billing
run. That is the open-ended model of this demo, without the per-call request.
