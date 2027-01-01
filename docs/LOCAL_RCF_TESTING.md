# Local RCF testing with softphones

A walkthrough that proves, on the local stack, that changing an RCF number's `forward_to` through the API changes where the next call rings.

## Status

- **Kind:** manual walkthrough for the local stack in `docker-compose.yml`. It is not a production procedure and not part of the automated tests.
- **Rewritten 2026-12-22** against the current code. The original (2026-04, proof-of-concept era) no longer matched the API or the FreeSWITCH config. What changed is listed in [History](#history).
- **Not re-run.** The steps below were derived from the files cited next to them. The stack was not started and no softphone call was placed for this rewrite. Treat the softphone settings in particular as "what the config requires", and correct this file if a real run shows otherwise.
- **Setup lives elsewhere.** Starting the stack, `.env`, ports and common failures are in `docs/agents/LOCAL_DEV.md`. This file only adds the call test.

## What the test exercises

```
softphone 1003 ──INVITE──> FreeSWITCH internal profile :5080 (context "public")
                                 │
                                 │ docker/freeswitch/scripts/inbound_router.lua
                                 │   DID lookup in PostgreSQL (rcf_numbers)
                                 ▼
                           bridge user/1001@voiceplatform.local   → softphone 1001 rings
```

- The call goes straight to FreeSWITCH. Kamailio and the carriers are not involved.
- The forward target is a local test extension, so no carrier leg is built.
- The API writes `rcf_numbers`. FreeSWITCH reads it from PostgreSQL on every call. There is no route cache in between (the Redis route cache was removed from `inbound_router.lua` in RCF-V1), so an update applies to the next call.

## Prerequisites

- The local stack running with FreeSWITCH: see `docs/agents/LOCAL_DEV.md`. Use a Linux host, because FreeSWITCH uses host networking.
- In `.env`: `JWT_SECRET_KEY`, `EXTERNAL_SIP_IP`, and `API_PORT=8000` (the reason is in `docs/agents/LOCAL_DEV.md` → Common failures). The examples below therefore use `http://localhost:8000`.
- Two or three softphones (any SIP client; Zoiper works) on the same machine or LAN.
- `curl` and `jq`.

## Step 1: register the softphones

The test users are static, in `docker/freeswitch/conf/directory/default.xml`: extensions `1001`, `1002` and `1003`. Their shared password is in the same file.

| Softphone setting | Value | Why |
|---|---|---|
| Username / auth user | `1001`, `1002` or `1003` | The static directory users |
| Password | see `docker/freeswitch/conf/directory/default.xml` | |
| Domain | `voiceplatform.local` | The directory domain (`docker/freeswitch/conf/freeswitch.xml:34`). The profile no longer forces a register domain, so the softphone must send this one. |
| Outbound proxy | `<machine IP>:5080` | The internal profile's port (`freeswitch.xml:41`) |
| Transport | UDP | |
| STUN | off | |

Check the registrations:

```bash
docker exec voip-freeswitch fs_cli -p "${FREESWITCH_ESL_PASSWORD:-ClueCon}" -x "sofia status profile internal reg"
```

Audio check before going further: dial `9196` from any softphone. FreeSWITCH answers and echoes your voice (`docker/freeswitch/conf/dialplan/public.xml`, extension `echo_test`).

Extension-to-extension dialing (`1003` calls `1001` directly) is not available. The `default` context was stripped for RCF-V1, and unauthenticated calls land in `public`, which routes only full phone numbers.

## Step 2: log in to the API

Every provisioning call needs an admin token. The seeded dev admin is described in `docs/agents/LOCAL_DEV.md` → Seed data.

```bash
API=http://localhost:8000
TOKEN=$(curl -s -X POST $API/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"<admin email>","password":"<admin password>"}' | jq -r .access_token)
```

## Step 3: create a customer and an RCF number

```bash
# Customer (admin only). Note the returned id.
curl -s -X POST $API/v1/customers \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Test RCF Customer","account_type":"rcf"}' | jq .

# RCF number forwarding to extension 1001 (admin only)
curl -s -X POST $API/v1/rcf \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"customer_id":<id>,"did":"+15555550001","forward_to":"1001","ring_timeout":30}' | jq .
```

Rules the request must meet (`docker/api/src/routers/rcf.py`, `docker/api/src/utils/phone.py`):

- `did` must be E.164. Use a full 10-digit number such as `+15555550001`. The `public` dialplan only hands 10 to 15 digit numbers to the router, so a short test DID such as `+15550001` is accepted by the API but never routed.
- `forward_to` may be a phone number or a 3 to 6 digit extension. Only staff may set an extension. FreeSWITCH treats only `10xx` as a local extension (`inbound_router.lua:1002`), so use `1001` to `1003`.

## Step 4: call it

From softphone `1003`, dial `5555550001`.

Expected:

- Softphone `1001` rings.
- The FreeSWITCH log shows the local bridge:

```bash
docker logs voip-freeswitch 2>&1 | grep "RCF Bridge (LOCAL)" | tail -5
# ... RCF Bridge (LOCAL): +15555550001 -> user/1001@voiceplatform.local
```

## Step 5: change the forward and call again

```bash
curl -s -X PUT "$API/v1/rcf/+15555550001" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"forward_to":"1002"}' | jq .
```

From softphone `1003`, dial `5555550001` again.

Expected:

- Softphone `1002` rings, and `1001` does not.
- The log line now ends `-> user/1002@voiceplatform.local`.

That is the whole proof: the API write changed the route with no restart.

## Summary

| Step | Action | Expected |
|---|---|---|
| 1 | Register 1001, 1002, 1003 | All listed by `sofia status profile internal reg` |
| 3 | Create `+15555550001` → `1001` | API returns the new row |
| 4 | 1003 dials `5555550001` | 1001 rings |
| 5 | `PUT` `forward_to` = `1002`, dial again | 1002 rings |

## Troubleshooting

| Symptom | Check |
|---|---|
| Softphone does not register | `docker compose ps freeswitch`. Then `docker logs voip-freeswitch 2>&1 | grep -i auth`. Confirm the softphone domain is `voiceplatform.local` and the proxy port is 5080. |
| API returns 401 | The token is missing or expired (8 hours by default). Log in again. |
| API returns 403 on create | The user is not an admin. Create and delete are admin only. |
| Call fails, log shows no `inbound_router` line | The dialed number is not 10 to 15 digits, so the dialplan did not hand it to the router. |
| Call rejected, router ran | Look the number up: `curl -s -H "Authorization: Bearer $TOKEN" "$API/v1/rcf/+15555550001"`. Check `enabled` and that the customer is active. Then `docker logs voip-freeswitch 2>&1 | grep inbound_router | tail -20`. |
| You hear a tone and the call ends | `TEST_MODE=true` and `forward_to` is a phone number, not a `10xx` extension. Test mode plays a tone instead of calling out. |
| Target does not ring | The target extension is not registered, or registered under another domain. |
| No audio | Dial `9196` to test media on its own. On a LAN, check `EXTERNAL_RTP_IP`. |
| API unreachable | `curl $API/health`, then `docker logs voip-api`. |

The stack's own start-up problems are in `docs/agents/LOCAL_DEV.md` → Common failures.

## API calls used

All need `Authorization: Bearer <token>`. The full endpoint reference is `docker/api/CLAUDE.md`.

| Call | Who |
|---|---|
| `POST /v1/rcf` | admin |
| `GET /v1/rcf/{did}` | any signed-in user, scoped to their customer |
| `PUT /v1/rcf/{identifier}` or `PATCH` | admin or a writer of the owning customer |
| `GET /v1/rcf` (optional `?customer_id=`) | any signed-in user, scoped |
| `DELETE /v1/rcf/{identifier}` | admin |

## Where the local-test support lives

| File | What it provides |
|---|---|
| `docker/freeswitch/conf/directory/default.xml` | Static test users 1001 to 1003 |
| `docker/freeswitch/conf/dialplan/public.xml` | `public` context: echo test `9196`, and the `inbound_handler` extension that runs `inbound_router.lua` for 10 to 15 digit numbers |
| `docker/freeswitch/scripts/inbound_router.lua` | `is_local_extension()` (`10xx`) and the `user/<ext>@<domain>` bridge. Phone-number targets go out through the SBC as `sofia/external/<number>@<SBC>:5060`. |
| `docker/freeswitch/conf/sofia/internal.xml` | Internal profile on 5080, `context=public`, `auth-calls=false`, inbound ACL `trusted` (loopback and private ranges) |

## History

- 2026-12-22: rewritten against the code. Corrections to the original:
  - The API is on host port 8088 by default (8080 is the UI), and every call needs a JWT. The original used port 8080 with no login.
  - Paths are `/v1/rcf` and `/v1/customers` (the unprefixed aliases also exist).
  - The 7-digit test DID (`5550001`) and direct extension dialing were dropped: softphone calls land in the `public` context, where neither is routed.
  - The Redis cache steps were removed. `inbound_router.lua` has no Redis route cache.
  - The "RTP ports are exposed" check was removed. FreeSWITCH uses host networking and publishes no ports.
  - The softphone domain is `voiceplatform.local`, not `localhost:5080`.
  - PSTN targets leave through `sofia/external` and the SBC, not `sofia/gateway/carrier`.
  - `auth-calls` is `false` on the internal profile, not enabled.
- 2026-04-07 (initial commit): written for the proof-of-concept stack.
