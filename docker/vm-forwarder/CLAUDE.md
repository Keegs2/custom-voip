# vm-forwarder — voicemail spool forwarder

A small sidecar on every media VM that delivers voicemail FreeSWITCH sealed to disk while the East API was unreachable.

State: built 2026-10-25 with voicemail outage resilience (migration 58). Deploy state per VM is in `docs/runbooks/VOICEMAIL_OUTAGE_RESILIENCE_DEPLOY.md`; not checked here.

## Start here

**What it does**

- Watches the `vm_spool` volume for sealed messages (`<msg_uuid>.cms` + `<msg_uuid>.json`) that `docker/freeswitch/scripts/lib/vm_spool.lua` wrote when a deposit failed.
- Replays each one, oldest first, to `POST /v1/voicemail/fs/deposit-sealed` on the East API.
- Deletes a message only after the API confirms it stored it (or says it is a duplicate or gone).
- Enforces the spool caps: 7 days and 2 GiB per VM. Every drop is written to an append-only journal.
- Exposes metrics on `127.0.0.1:9105` for a dashboard tile. No alert is built on them (owner decision: no pagers).
- **Holds no keys.** It moves ciphertext it cannot read.

**Key files**

| Path | Purpose |
|---|---|
| `docker/vm-forwarder/forwarder.py` | The whole program. Python standard library only |
| `docker/vm-forwarder/Dockerfile` | `python:3.12-slim-bookworm`, one file copied, `python3 -I` entrypoint |
| `docker-compose.media.yml` (service `vm-forwarder`, volume `vm_spool`) | How it runs on a media VM |
| `docker/freeswitch/scripts/lib/vm_spool.lua` | The writer: seals a message into the spool |
| `docker/api/src/routers/voicemail.py` (`/fs/deposit-sealed`) | The receiver |
| `docker/vmagent/scrape-media.yml` (job `vm_forwarder`) | The metrics scrape |
| `tests/test_voicemail_outage_forwarder.py` | Tests for this program (15 tests, in CI) |
| `docs/VOICEMAIL_OUTAGE_RESILIENCE.md` | The design |

**Commands**

```bash
# Test (from the repo root; needs no PostgreSQL)
JWT_SECRET_KEY=x python3 -m pytest tests/test_voicemail_outage_forwarder.py -q -rsx

# Deploy, run by the owner on a media VM after git pull (never touches FreeSWITCH)
sudo docker compose -f docker-compose.media.yml up -d --no-deps --build vm-forwarder

# Look at it on the VM
curl -s http://127.0.0.1:9105/metrics
sudo docker logs --tail 50 voip-vm-forwarder
```

**Rules**

- **Never delete a message on a failure you do not understand.** Only `201`, `200`, `410` and `422` end a message's life in the pending queue. Everything else keeps it.
- **Never give this container a key or `openssl`.** The private key exists only on the services VM. A media VM must not be able to open voicemail.
- **Never log or journal the ingest secret, caller numbers, names or file contents.** Logs carry `msg_uuid`, `mailbox_id`, `received_at`, sizes and reasons only.
- **Standard library only.** No pip packages, so there is nothing to patch on a call-path VM.
- **Always deploy with `--no-deps`, and never add `depends_on: freeswitch`.** A sidecar must not pull the call server into a recreate.
- **Keep the container hardened**: read-only root, `cap_drop: ALL`, `no-new-privileges`, core dumps off.
- **Do not change the request shape alone.** The header names, the `X-VM-Meta` encoding and the response table are a contract with the API and the Lua writer (`docs/IVR_INTERFACES.md` §7 and §8.4).

**Read next**

- Why this exists and what an outage looks like end to end → `docs/VOICEMAIL_OUTAGE_RESILIENCE.md`
- Deploying it and creating the spool certificate → `docs/runbooks/VOICEMAIL_OUTAGE_RESILIENCE_DEPLOY.md`
- The receiving endpoint and `VOICEMAIL_SPOOL_PRIVATE_KEY_B64` → `docker/api/CLAUDE.md`
- The sealing side → `docker/freeswitch/scripts/lib/vm_spool.lua` and `docker/freeswitch/CLAUDE.md`
- What each response does to a message → [Response table](#response-table)
- A message is stuck → [Troubleshooting](#troubleshooting)
- Running tests → `docs/agents/TESTING.md`

## The spool

The `vm_spool` named volume, mounted at `/var/lib/crag/vm-spool` in both FreeSWITCH and this container.

| Path | Content |
|---|---|
| `<msg_uuid>.cms` | The sealed message: CMS AuthEnvelopedData (AES-256-GCM, key wrapped with RSA-OAEP to the spool certificate) |
| `<msg_uuid>.json` | The sidecar: plaintext metadata, at most 4096 bytes. Must contain the same `msg_uuid` and an ISO-8601 `received_at` |
| `rejected/` | Pairs the API refused with 422, or whose sidecar is unusable. Kept for triage until the caps remove them |
| `audit/spool-audit.jsonl` | Append-only journal of every drop and rejection. `fsync`ed per line; rotated to `.1` above 10 MB |

Directories are created `0700`, files `0600`. FreeSWITCH writes as root, which is why this container also runs as uid 0, with every capability dropped.

## The loop

Every `VM_FORWARDER_SCAN_S` (10 s), `Forwarder.run_once()` does this:

1. **Scan** the spool and `rejected/`.
2. **Enforce the caps** (`Forwarder.enforce`):
   - Age: anything, pending or rejected, whose `received_at` is older than `VM_SPOOL_MAX_AGE_DAYS` (7) is dropped.
   - Size: while the spool is over `VM_SPOOL_MAX_BYTES` (2 GiB), drop the oldest rejected pair first, then the oldest pending one.
   - Each drop is journaled.
3. **Sweep leftovers** older than one hour (a crash between FreeSWITCH's two writes):
   - `*.tmp` → deleted.
   - A `.json` with no `.cms` → deleted.
   - A `.cms` with no `.json` → moved to `rejected/`, journaled.
4. **Replay** pending messages oldest first, unless backing off.

A pair with a bad sidecar (not JSON, wrong `msg_uuid`, bad `received_at`, too large) is moved to `rejected/` and journaled as `rejected_bad_sidecar`. It is never sent.

A pass that raises is logged and the loop continues. The spool is the source of truth, so a restart loses nothing.

## The request

```
POST http://<API_HOST>:<API_PORT>/v1/voicemail/fs/deposit-sealed
Content-Type: application/octet-stream
X-Ingest-Secret: <value read from the header file on every send>
X-VM-Meta: <base64url, no padding, of the sidecar's exact bytes>
User-Agent: crag-vm-forwarder/1

<the .cms bytes>
```

- The secret comes from `/run/revup/vm_ingest.header`, the same file FreeSWITCH uses. The file must be a single line `X-Ingest-Secret: <value>` with a value of at least 32 characters. A missing or malformed file means nothing is sent.
- Nothing is sent if `API_HOST` is unset or is not a plain hostname or IPv4 address.

## Response table

| API answer | Outcome | What the forwarder does |
|---|---|---|
| `201` with body `status` = `stored` or `duplicate` | stored | Delete the pair |
| `200` with body `status` = `stored` or `duplicate` | duplicate | Delete the pair |
| `410` | gone (the API audited the drop) | Delete the pair, journal `api_dropped_410` |
| `422` | rejected | Move the pair to `rejected/`, journal `api_rejected_422`, continue with the next message |
| Anything else: `503`, other `5xx`, `401`, `404`, a `2xx` without `status`, no HTTP answer | retry | Keep the pair, back off, **stop this pass** |

Why a failure stops the whole pass: an outage is global. One failure pauses the queue instead of resending every blob to an API that is down.

### Backoff

- Exponential from `VM_FORWARDER_BACKOFF_MIN_S` (5 s) to `VM_FORWARDER_BACKOFF_MAX_S` (300 s), with ±20 % jitter. A success resets it.
- **After a network failure** (no HTTP answer at all): once per scan the forwarder sends a cheap `GET /` to the API. The moment it answers, the queue is retried. Mail arrives within about one scan interval of East returning.
- **After an HTTP failure** (`503`, `401`, ...): the full backoff holds. The API is up but refusing, so retrying sooner would only resend the blob.

A `503` from the API usually means `VOICEMAIL_SPOOL_PRIVATE_KEY_B64` is not set on the services VM. The forwarders keep retrying until it is.

## Journal events

One JSON object per line in `audit/spool-audit.jsonl`, with `ts`, `event`, and for a message `msg_uuid`, `mailbox_id`, `bytes`, `received_at`.

| Event | Meaning |
|---|---|
| `api_dropped_410` | The API said the message is gone; deleted locally |
| `api_rejected_422` | The API refused the message; moved to `rejected/` |
| `rejected_bad_sidecar` | The sidecar was unusable; moved to `rejected/` |
| `dropped_age` | Older than the age cap; `where` says `pending` or `rejected` |
| `dropped_size` | Removed to get under the size cap; carries `where` and the spool size |
| `orphan_no_metadata` | A `.cms` with no sidecar after an hour; moved to `rejected/` |

## Metrics

Prometheus text at `http://127.0.0.1:9105/metrics`. `GET /healthz` returns 200 while the loop has run in the last 120 s; the compose healthcheck uses it.

| Series | Meaning |
|---|---|
| `vm_spool_messages{state}` | Message count; `state` is `pending` or `rejected` |
| `vm_spool_bytes{state}` | Bytes per state |
| `vm_spool_oldest_age_seconds` | Age of the oldest undelivered message (0 = none) |
| `vm_spool_forwarded_total{result}` | `stored`, `duplicate`, `dropped` (410), `rejected` (422) |
| `vm_spool_dropped_total{reason}` | `age`, `size`, `orphan`, `bad_sidecar` |
| `vm_spool_send_failures_total` | Sends that ended in retry |
| `vm_spool_api_reachable` | 1 if the last replay (or the recovery probe) got an HTTP answer |
| `vm_spool_last_scan_timestamp_seconds` | When the loop last ran |

## Compose wiring (`docker-compose.media.yml`)

| Setting | Value | Why |
|---|---|---|
| `network_mode` | `host` | Reaches the East API over the VPC exactly as FreeSWITCH's own deposits do |
| Volumes | `vm_spool:/var/lib/crag/vm-spool`; `./secrets/fs-voicemail:/run/revup:ro` | The spool, and the ingest header file |
| `read_only`, `tmpfs /tmp` (16 MB, `noexec`) | on | Nothing writable but the spool |
| `cap_drop: ALL`, `no-new-privileges`, `ulimits.core: 0` | on | Root here is only the owner of 0600 files |
| Healthcheck | `GET /healthz` every 30 s | |
| Limits | 0.25 CPU, 128 MB | |
| `depends_on` | none | See the rules |

## Environment

| Variable | Default | Range | Set in compose |
|---|---|---|---|
| `API_HOST` | none (nothing is sent) | plain hostname or IPv4 | Yes, from the VM `.env` |
| `API_PORT` | `8000` | 1–65535 | Yes |
| `VM_FORWARDER_METRICS_PORT` | `9105` | 0–65535 | Yes |
| `VM_FORWARDER_METRICS_HOST` | `127.0.0.1` | | No |
| `VM_SPOOL_DIR` | `/var/lib/crag/vm-spool` | | No |
| `VM_INGEST_HEADER_FILE` | `/run/revup/vm_ingest.header` | | No |
| `VM_SPOOL_MAX_AGE_DAYS` | `7` | 1–30 | No |
| `VM_SPOOL_MAX_BYTES` | 2 GiB | 1 MiB–64 GiB | No |
| `VM_FORWARDER_SCAN_S` | `10` | 1–300 | No |
| `VM_FORWARDER_BACKOFF_MIN_S` / `_MAX_S` | `5` / `300` | 1–600 / 1–3600 | No |
| `VM_FORWARDER_HTTP_TIMEOUT_S` | `60` | 5–600 | No |

An out-of-range or non-integer value logs a warning and falls back to the default.

## Tests

`tests/test_voicemail_outage_forwarder.py` loads the real `forwarder.py` and drives it against a temp spool and a real local HTTP server playing the API. It runs in CI as part of `pytest tests`. It proves:

- The exact request (path, body, `X-VM-Meta`, secret from the header file, never logged).
- Every row of the response table, the global backoff, oldest-first order, and the probe after a network failure.
- The caps, the leftover sweep and the bad-sidecar path, with their journal lines.
- That nothing is sent without a valid header file or `API_HOST`.
- That the journal and logs carry no caller number or name.
- `/metrics` and `/healthz`.

Related tests of the other two sides: `tests/test_voicemail_outage_sealed.py` (the API endpoint), `tests/test_voicemail_outage_crypto.py` (opening sealed blobs), `tests/test_voicemail_outage_migration58.py`, and the sealing paths in `tests/lua/voicemail_harness.lua`.

## Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| `vm_spool_messages{state="pending"}` stays above 0, `vm_spool_api_reachable` is 0 | East API unreachable from this VM | Container logs show `send ... failed` with a network error |
| Pending stays above 0, `api_reachable` is 1 | The API answers but refuses: `503` (spool private key unset on the services VM), `401` (ingest secret mismatch), `404` (API build without the route) | The `http <status>` in the log line |
| Log line `API_HOST unset` at start | The VM `.env` has no `API_HOST` | `.env` on the media VM |
| Log line `ingest header file ... missing or invalid` | `secrets/fs-voicemail/vm_ingest.header` absent or not one `X-Ingest-Secret:` line | The file on the VM (root, 0600) |
| Files in `rejected/` | A `422` from the API or a bad sidecar | `audit/spool-audit.jsonl` for the `msg_uuid` |
| Container unhealthy | The loop has not completed a pass in 120 s | Container logs for `forwarder pass failed` |

Logs of this container cannot be read through the ops-agent today: `voip-vm-forwarder` is not in its `KNOWN_CONTAINERS` list (`docker/carrier-monitor/CLAUDE.md`).

## History

- 2026-10-25: built with voicemail East-outage resilience (migration 58, `docs/VOICEMAIL_OUTAGE_RESILIENCE.md`).
