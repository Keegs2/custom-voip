# SIPp scenarios

SIP integration scenarios that drive real calls through the stack
(Kamailio SBC → FreeSWITCH). They need the running stack and provisioned data,
so they are not part of `make test`.

| Scenario | Product | What it models |
|---|---|---|
| `uac_short_call.xml` | generic | INVITE + SDP, answer, hold, BYE |
| `rcf_inbound.xml` | call forwarding | carrier → SBC → FreeSWITCH → forwarded party |
| `api_inbound.xml` | programmable voice | inbound number answered by the TwiML engine (`handlers/api_voice.lua`) |
| `trunk_outbound.xml` | SIP trunk | IP-authenticated PBX → SBC → FreeSWITCH → carrier |

## Where SIPp may send calls

**Always to the SBC (Kamailio, port 5060) — never to FreeSWITCH directly.**
FreeSWITCH accepts SIP from the SBC address only (`trusted` ACL on both sofia
profiles); an INVITE sent straight to 5080 or 5090 is answered 403.

The SBC decides what a SIPp call is from its **source address**:

| Source | Treated as |
|---|---|
| A container on the compose network (the `sipp` service) or `127.0.0.1` on the SBC host | Test inbound call: internal headers are stripped and the call is dispatched to FreeSWITCH like a carrier call |
| The address in `TESTING_IP` (SBC `.env`; empty by default) | The same, for an external test host |
| An address in `trunk_auth_ips` of an enabled trunk | That customer's trunk call (`trunk_outbound.xml`) |
| The media host's own address | Rejected (403) unless it really is FreeSWITCH |
| Anything else | Rejected (403) |

A SIPp call can therefore reach a platform number, but it can never use the
carrier bridge directly: that is reserved for FreeSWITCH.

## The runner service (all-in-one sandbox)

`docker/sipp` is a small HTTP wrapper around SIPp. It is an opt-in compose
profile and is reached **only by the API** over the compose network (no port is
published; the UI talks to the API). Enable it in `.env`:

```
COMPOSE_PROFILES=sipp
SIPP_SERVICE_URL=http://sipp:8001
```

then `sudo docker compose up -d --build sipp api`. With `SIPP_SERVICE_URL`
empty the portal's SIPp page shows "not configured".

The runner's target is fixed by its environment, never by the caller:
`SIPP_TARGET_HOST` (default: the SBC, `SBC_INTERNAL_IP`) and `SIPP_TARGET_PORT`
(default `5060`). Its built-in presets use the stock SIPp UAC scenario.

## Running one of these scenario files by hand

From the repository root on the sandbox host (replace `<NIC_IP>` with
`SBC_INTERNAL_IP`):

```
sudo docker compose --profile sipp run --rm sipp sipp <NIC_IP>:5060 -sf /app/scenarios/rcf_inbound.xml -s 16175550100 -d 3000 -m 1 -trace_err -trace_msg
```

- `-s <number>` the To user (the platform number for inbound scenarios, the
  PSTN destination for `trunk_outbound.xml`)
- `-d <ms>` hold/talk time before BYE
- `-m 1` stop after one call

Inspect the ladder in the portal's SIP troubleshooting page, or with
`-trace_msg`.

## Data the scenarios need (why a call may get 404 / 403 instead of 200)

- **`rcf_inbound.xml`** — the `-s` number must exist in `rcf_numbers`, enabled,
  for an active customer. Its `forward_to` is dialed for real unless
  `TEST_MODE=true`: on a stack with a carrier, use a number you own.
- **`api_inbound.xml`** — the `-s` number must exist in `api_dids` with a
  `voice_url` that returns a `<Response>` document (an `https://` URL, or a
  hosted call flow, whose URL is on the platform API base).
- **`trunk_outbound.xml`** — the SIPp **source address** must be in
  `trunk_auth_ips` for an enabled trunk, and the From user must be a number in
  `trunk_dids` for that trunk. This scenario places a real carrier call unless
  `TEST_MODE=true`.
- Short test numbers (`9196` echo, `9195` delay echo, `9198` tone, `9197`
  milliwatt) are answered by FreeSWITCH itself and need no data.
