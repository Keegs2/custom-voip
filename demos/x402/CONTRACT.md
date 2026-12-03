# x402 payments demo — contract and work orders

Date: 2026-12-02. Branch `feat/x402-demo` (base `unified`). Sandbox only.

A small, standalone demonstration of paying for phone calls with the x402
protocol (version 2), using the **real** protocol, the official Python SDK
(`x402` 2.30.0) and the public test facilitator on **Base Sepolia** with test
USDC. No real money, no accounts, no platform database. It replaces the old
simulation (`PAYMENTS_DEMO_MODE`), which accepted any signature.

It shows three ways to charge, one per x402 scheme:

| What the buyer does | Scheme | How it is charged |
|---|---|---|
| Tops up a prepaid balance | `exact` | A fixed price, settled on-chain at once |
| Places a **capped call** ("up to N seconds") | `upto` | Signs a ceiling. After hang-up the call record is rated and only the real cost is settled, once. A call nobody answers costs nothing |
| Places an **open-ended call** | `batch-settlement` | Opens a payment channel with a deposit, then signs a voucher for each block of talk time. Nothing goes on-chain per block. After hang-up the call record is rated; a later **billing run** claims every finished call in one batch. This is the platform's usual model: rate the CDRs, bill afterwards |

Everything lives under `demos/x402/`. **Nothing outside it is touched**, except
`.github/workflows/x402-demo.yml` (orchestrator). Another session is building
Build-a-Bot in `docker/**`, `tests/**`, the compose files and the `.env`
examples: never edit those, and never read your way into depending on them.

## Owner rules (binding)

- Sandbox demo. Test network only; the service refuses to start on anything
  but `eip155:84532`. No mainnet code path, no real funds, no custody.
- Nobody commits, pushes, runs docker, gcloud, ssh or tofu. The orchestrator
  commits and opens the PR. The owner deploys.
- Never print, log, commit or echo a private key, the admin token or the ESL
  password. Test keys live only in a git-ignored `.env`.
- No calls to any network from tests. Tests run offline.
- Plain, professional code: no dead code, no speculative options, comments
  only where the reason is not obvious.
- If the contract cannot be met, **stop and report**; do not invent a variant.

## Teams and paths (four agents share ONE checkout; edit only what you own)

| Team | Owns |
|---|---|
| **ORCH** (orchestrator) | `CONTRACT.md`, `README.md`, `DEPLOY.md`, `.env.example`, `pytest.ini`, `requirements*.txt` (see below), `service/x402demo/__init__.py`, `service/x402demo/contracts.py`, `service/x402demo/settings.py`, `.github/workflows/x402-demo.yml` |
| **PAY** | `service/x402demo/payments/**`, `agent/**`, `tools/**`, `tests/payments/**`, `tests/agent/**`, `docs/PAYMENTS.md` |
| **SVC** | everything else under `service/` (`x402demo/app.py`, `main.py`, routes, store, rating, lifecycle, billing, events, the agent proxy, `rates.json`, `Dockerfile`), `docker-compose.yml`, `tests/service/**` |
| **TEL** | `service/x402demo/calls/**`, `tests/calls/**`, `docs/TELEPHONY.md` |
| **UI** | `web/**` |

`requirements.txt` / `requirements-dev.txt`: each team may ADD lines under its
own `# PAY` / `# SVC` / `# TEL` heading, pinned (`==`), and must say so in its
report. A shared virtualenv already exists at `demos/x402/.venv` (Python 3.12)
with the current requirements installed; after adding a line run
`tedos lock run heavy --wait -- demos/x402/.venv/bin/pip install -r demos/x402/requirements-dev.txt`.

Tests: `cd demos/x402 && TEDOS_HOLDER=<team> tedos lock run test-run --wait -- .venv/bin/python -m pytest tests/<your dir> -q -p no:cacheprovider`.
`pytest.ini` sets `pythonpath = service agent` and `asyncio_mode = auto`.

---

## Part 1 — Contracts

### C1. Code contracts

`service/x402demo/contracts.py` is the binding definition of `PaymentGate`,
`CallDriver`, `CallListener`, `EventSink` and every value they exchange.
`service/x402demo/settings.py` is the only reader of the environment.
Read both before anything else. Factories (exact names):

```python
# x402demo/payments/__init__.py   (PAY)
def build_gate(settings: Settings, events: EventSink) -> PaymentGate: ...
# x402demo/calls/__init__.py      (TEL)
def build_driver(settings: Settings, events: EventSink, listener: CallListener) -> CallDriver: ...
# x402demo/app.py                 (SVC)
def create_app(settings: Settings, *, gate: PaymentGate | None = None,
               driver_factory: Callable[[Settings, EventSink, CallListener], CallDriver] | None = None) -> FastAPI: ...
```
`create_app` uses `build_gate` / `build_driver` when the arguments are None.
`x402demo/main.py` exposes `app = create_app(Settings.from_env())` lazily
(importing the module must not read the environment; use a factory:
`uvicorn x402demo.main:create --factory`). One worker only: call timers live
in the process.

### C2. Rating (SVC)

`rates.json`: `{"increment_seconds": 6, "rates": [{"prefix": "1", "label": "US and Canada", "rate_per_minute_usd": "0.060000", "connect_fee_usd": "0.010000"}]}`.
Longest prefix of the number without `+` wins; no match → 422 `not_rateable`.
`per_increment = rate_per_minute × increment / 60` must be a whole number of
atomic units, checked at start-up.

- Answered call: `rated = connect_fee + ceil(max(billsec, 1) / increment) × per_increment`.
- Unanswered call (no answer, busy, failed): `rated = 0`.
- Block of `S` seconds (S a multiple of the increment): `S / increment × per_increment`.
- Capped-call ceiling: `connect_fee + block(max_seconds rounded up to an increment)`.

### C3. HTTP API (SVC serves; PAY's agent and UI consume) — port 8402

JSON everywhere. Every amount appears twice: `<name>_atomic` (integer as a
string) and `<name>_usd` (decimal string, 6 places). Times are ISO 8601 UTC
with `Z`. Errors: `{"error": "<code>", "message": "<plain sentence>"}`.
Order of checks on every paid route: body and destination (400/422) →
capacity (503 + `Retry-After`) → payment (402). A bad request never gets a 402.

**Public (payment is the only credential)**

| Route | Behaviour |
|---|---|
| `GET /health` | `{"ok": bool, "gate": {...}, "driver": {...}}` |
| `GET /v1/info` | network, asset, `pay_to`, facilitator URL, driver name, limits (max call seconds, block sizes, lead, grace), top-up amounts, the rate table |
| `GET /v1/quote?to=&mode=&max_seconds=` | the price a `POST /v1/calls` with the same values would ask for, with the rating breakdown; free |
| `POST /v1/topup` `{"amount_usd": "5"}` | `exact`. Amount must be one of the configured amounts (422 otherwise). 402 → paid → 200 `{"account": "0x…", "credited_*", "balance_*", "settlement": {"transaction", "network"}}` with `PAYMENT-RESPONSE`. Credits the prepaid ledger of the payer's address, idempotent on the transaction hash |
| `GET /v1/accounts/{address}` | `{"account", "balance_*", "entries": [{"at", "amount_*", "kind": "topup", "transaction"}]}` |
| `POST /v1/calls` | see C4 |
| `GET /v1/calls/{id}` | the call record (C5). `Authorization: Bearer <control_token>` |
| `POST /v1/calls/{id}/hangup` | Bearer control token. Ends the call (`caller_hangup`); 200 with the call record; idempotent |
| `POST /v1/calls/{id}/extend` | Bearer control token + `batch-settlement` payment; see C4 |
| `POST /v1/channels/close` | the payer's cooperative close of its channel (`PaymentGate.close_channel`). 409 `channel_busy` while the channel has an active call. 200 `{"channel_id", "refunded_*", "transaction"}` |

**Admin (`Authorization: Bearer <X402_ADMIN_TOKEN>`, constant-time compare; 401 otherwise)**

| Route | Behaviour |
|---|---|
| `GET /v1/admin/events?after=<id>&limit=<n≤500>` | `{"events": [event], "last_id": n}` oldest first |
| `POST /v1/admin/events` | the agent adds its own events: `{"kind", "summary", "call_id"?, "payer"?, "data"?}`; actor is forced to `agent` |
| `GET /v1/admin/calls?limit=&offset=` , `GET /v1/admin/calls/{id}` | call records, newest first (no control tokens) |
| `GET /v1/admin/channels` | `[{"channel_id", "payer", "deposit_*", "charged_*", "claimed_*", "unclaimed_*", "remaining_*", "closed", "active_call_id"}]` |
| `GET /v1/admin/billing-runs` , `POST /v1/admin/billing-runs` | list / run one now. A run: `{"id", "at", "trigger": "manual"|"schedule", "total_*", "claim_transaction", "settle_transaction", "claims": [{"channel_id", "payer", "amount_*", "call_ids": [...]}], "skipped": [...], "error"}` |
| `GET /v1/admin/summary` | totals: per scheme `{count, amount_*}`; calls by state; unclaimed total; last billing run |
| `ANY /v1/admin/agent/{path}` | reverse proxy to `X402_AGENT_URL/agent/{path}` (adds the admin token); 502 `agent_unreachable` when down |

**Event** `{"id": 12, "at": "…Z", "actor": "service"|"agent"|"facilitator"|"chain"|"switch", "kind": "…", "summary": "one plain sentence", "call_id": null, "payer": null, "data": {}}`.
Kinds (exact strings): `challenge_issued`, `payment_verified`,
`payment_rejected`, `payment_settled`, `payment_released`, `topup_credited`,
`channel_deposit`, `channel_charged`, `channel_credited`, `channel_closed`,
`billing_run`, `call_ringing`, `call_answered`, `call_extended`, `call_ended`,
`cdr_rated`, and from the agent `agent_request`, `agent_challenge`,
`agent_signed`, `agent_run_started`, `agent_run_finished`. `data` for
`challenge_issued` / `payment_verified` carries the decoded requirement
(scheme, network, amount, asset, payTo, maxTimeoutSeconds) and a redacted
payload summary (signatures cut to 10 characters). Never a key or token.

**Static page**: when `X402_WEB_DIR` exists the service serves it at `/`
(`index.html` fallback for unknown non-API paths).

### C4. Calls and how each mode is paid (SVC drives; PAY and TEL are called)

`POST /v1/calls` body: `{"to": "+16175550123", "mode": "capped" | "open", "max_seconds": 120, "sim": {"outcome": "answer", "ring_seconds": 2, "remote_hangup_after": null}}`.
`max_seconds` is required for `capped` (6 … `X402_MAX_CALL_SECONDS`) and
refused for `open`. `sim` is optional and only valid with the simulated
driver. `to` goes through `driver.validate_destination` first.

**Capped (`upto`)**
1. No payment → 402 for `Price(scheme="upto", amount=ceiling, max_timeout_seconds = ring_timeout + max_seconds + 180)`.
2. Payment → `gate.authorize`. Then `driver.originate`; if that raises, `gate.release` and 502 `call_failed`.
3. Answer **202** at once: `{"call": <record>, "control_token": "…"}`. No `PAYMENT-RESPONSE` (nothing is settled yet).
4. On answer the service arms a hang-up at `max_seconds` (`max_duration`).
5. On end: rate the record. `gate.capture(payment_id, rated)`; `rated = 0`
   → `gate.release` (settlement status `not_required`). A capture that fails
   and is retryable is retried (3 tries, backing off) while the authorization
   is still valid; otherwise settlement status `failed` with the reason.

**Open (`batch-settlement`)**
1. No payment → 402 for `Price(scheme="batch-settlement", amount=connect_fee + block(open_initial_seconds), min_deposit=X402_OPEN_MIN_DEPOSIT, max_timeout_seconds=ring_timeout + 120)`.
2. Payment → `gate.authorize` → `driver.originate`, and the request **waits
   for the answer** (at most the ring timeout + 5 s).
   - Answered → `gate.capture` (commits the first block, performs the
     deposit) → **201** `{"call", "control_token"}`, `paid_through = answered_at + open_initial_seconds`, with `PAYMENT-RESPONSE` when the gate returns one.
     If the capture fails: hang up (`failed`), 502 `payment_failed`.
   - Not answered / failed → `gate.release` → **409** `{"error": "call_not_answered", "message", "hangup_cause"}`. Nothing is charged.
3. `POST /v1/calls/{id}/extend`: 409 `call_not_active` unless the call is
   answered and live; 409 `too_early` when `paid_through - now >
   X402_OPEN_MAX_LEAD_SECONDS`; otherwise 402 for
   `Price("batch-settlement", block(open_extend_seconds))` → authorize →
   capture → 200 `{"call"}` with `paid_through += open_extend_seconds`. If
   the call ended between authorize and capture: release, 409 `call_not_active`.
4. A watchdog hangs the call up (`payment_lapsed`) when `now > paid_through +
   X402_OPEN_GRACE_SECONDS`. `X402_MAX_CALL_SECONDS` does **not** apply.
5. On end: rate the record. `charged` (the blocks committed for this call)
   minus `rated` is credited back with `gate.credit_channel` before anything
   is claimed, so **the rated record is the bill**. `rated > charged` cannot
   happen while the watchdog holds; if it does, bill `charged` and log it.
   Settlement status is `pending` until a billing run claims it, then
   `settled` with the run id and transactions.
6. Billing run (`X402_BILLING_RUN_SECONDS`, or the admin route):
   `gate.run_billing(skip_channels = channels with a live call)`; mark every
   ended, rated, pending call of the claimed channels as settled by that run.

Restart: every call left `ringing`/`active` in the store is ended as
`service_restart` (driver hang-up attempted), rated on what is known, and
settled or released by the rules above. A capped call whose authorization has
expired is `failed`.

### C5. Call record

```json
{ "id": "call_3f9a…", "mode": "capped", "state": "ringing|active|ended",
  "to": "+16175550123", "driver": "simulated",
  "payer": "0xabc…", "scheme": "upto", "channel_id": null,
  "created_at": "…Z", "answered_at": null, "ended_at": null,
  "billsec": 0, "hangup_cause": null, "hangup_by": null,
  "max_seconds": 120, "paid_through": null,
  "authorized_atomic": "130000", "authorized_usd": "0.130000",
  "charged_atomic": "0", "charged_usd": "0.000000",
  "rated_atomic": null, "rated_usd": null,
  "credited_atomic": "0", "credited_usd": "0.000000",
  "rating": {"prefix": "1", "label": "US and Canada", "rate_per_minute_usd": "0.060000", "connect_fee_usd": "0.010000", "increment_seconds": 6, "increments": null},
  "settlement": {"status": "none|pending|settled|failed|not_required", "transaction": null, "billing_run_id": null, "settled_at": null, "error": null} }
```
`authorized`: capped = the ceiling; open = the sum of blocks the payer has
paid for. `charged`: capped = what was captured; open = blocks committed.
`rated` is the bill.

### C6. The agent (PAY) — `demos/x402/agent`, package `x402agent`, port 8403

A buyer with its own test wallet. It pays with the SDK's client schemes
(`exact`, `upto`, `batch-settlement`) through an `httpx` client. It refuses to
sign anything above `X402_AGENT_MAX_PAYMENT_USD` or to deposit above
`X402_AGENT_MAX_DEPOSIT_USD`, and posts its own events to
`POST /v1/admin/events`.

Control API (Bearer admin token):
- `GET /agent/status` → `{"address", "network", "usdc_balance_*" | null, "channel": {...} | null, "busy": bool, "last_run": run | null}` (balance read from `X402_RPC_URL`; null when unreachable).
- `POST /agent/run` `{"scenario": "topup" | "capped_call" | "open_call" | "close_channel", "params": {...}}` → 202 `{"run_id"}`; 409 `busy` while one runs.
  - `topup`: `{"amount_usd": "5"}`
  - `capped_call`: `{"to", "max_seconds", "talk_seconds", "sim"?}`: place it, wait for the answer, talk for `talk_seconds` (or until it ends), hang up, wait for the settlement.
  - `open_call`: `{"to", "talk_seconds", "sim"?}`: place it, then buy the next block a few seconds before `paid_through` runs out, until `talk_seconds` have passed, then hang up. `{"stop_paying_after": n}` makes it stop buying blocks (to show `payment_lapsed`).
  - `close_channel`: `{}`
- `GET /agent/runs/{run_id}` → `{"id", "scenario", "state": "running|done|failed", "started_at", "finished_at", "result": {...}, "error": null}`.

The same scenarios are a command line: `python -m x402agent <scenario> [--to … --max-seconds … --talk-seconds …]`.

`tools/` (PAY): `new_wallet.py` (prints an address, writes the key ONLY to a
file the caller names, mode 0600, never to stdout), `balances.py` (test USDC
and ETH of an address), and whatever one-time approval the schemes need,
using the facilitator's gas-sponsoring extensions where it offers them.

---

## Part 2 — Work order: PAY (payments and wallet engineer)

Read first: `contracts.py`, `settings.py`, this file, the installed SDK at
`demos/x402/.venv/lib/python3.12/site-packages/x402` (`server.py`,
`http/`, `mechanisms/evm/{exact,upto,batch_settlement}/`), and the scheme
specs in the x402 repository (`specs/schemes/…`). The public test facilitator
reports `exact`, `upto` and `batch-settlement` on `eip155:84532`.

1. `PaymentGate` implementation (`payments/`), built on the SDK's resource
   server, facilitator client and scheme classes. Do not hand-roll signature
   or wire formats the SDK provides. Wire format is x402 v2 exactly
   (`PAYMENT-REQUIRED`, `PAYMENT-SIGNATURE`, `PAYMENT-RESPONSE`, CAIP-2).
2. Persistence under `settings.data_dir / "payments"`: authorizations
   (so a capped call can be captured minutes later and after a restart),
   capture results (idempotency), and durable channel storage for
   batch-settlement. A capture must never happen twice for one payment.
3. `upto`: capture with the rated amount (partial settlement); zero settles
   nothing. Respect the authorization deadline.
4. `batch-settlement`: channel deposit, voucher verification, off-chain
   charge, `credit_channel` (see C4.5: lowering the charged total must leave
   the payer's next voucher valid; use the SDK's own resync path), batch
   claim + settle in `run_billing`, cooperative close. If `credit_channel`
   cannot be done soundly with the SDK and scheme, stop and report with the
   exact reason and the best alternative.
5. The agent (C6) and `tools/`.
6. `docs/PAYMENTS.md`: how each scheme works here, what goes on-chain and
   when, the wallets and the one-time funding/approval steps on Base Sepolia
   (faucet steps for the owner), the contract addresses used, what is not
   proven without the live test network, and the security properties
   (replay, double capture, deadline, spending limits).

Tests (offline, required): a fake facilitator behind the SDK's facilitator
client interface that really checks signatures and amounts where the SDK lets
you; challenge shape per scheme; authorize rejects a missing, malformed,
under-priced, wrong-network, wrong-recipient and replayed payment; capture
idempotency and partial `upto`; release; channel charge / credit / claim
arithmetic including credit followed by a new voucher; `run_billing` with
skipped channels; close with and without a busy channel; restart recovery
from the persisted state; the agent's spending limits; the agent scenarios
against a stub service.

## Part 3 — Work order: SVC (backend)

Read first: `contracts.py`, `settings.py`, this file.

1. The FastAPI app (C1), every route of C3, the call lifecycle of C4 with its
   timers, the rating engine (C2), the SQLite store under
   `settings.data_dir` (calls, prepaid entries, events, billing runs; WAL;
   no blocking I/O on the event loop), the event timeline (`EventSink`), the
   billing-run scheduler, the agent proxy, restart recovery, static page.
2. `service/Dockerfile` (Python 3.12 slim, non-root, multi-stage: a Node 20
   stage runs `npm ci && npm run build` in `web/` and the result is copied to
   the image and served via `X402_WEB_DIR`; build context is `demos/x402`),
   and `demos/x402/docker-compose.yml` with `name: x402-demo` (its own project
   name so it can never touch the platform stacks), services `service`
   (published on `${X402_BIND:-127.0.0.1}:8402`) and `agent` (not published;
   its Dockerfile is PAY's at `agent/Dockerfile`, same build context), one
   named volume each, `env_file: .env`, health checks, restart policy.
3. Security: constant-time token checks; control tokens are random (≥ 128
   bits), stored hashed, returned once; request body size limit; no secret in
   any response, log or event; the public routes cannot enumerate calls.

Tests (offline, required): use a `FakeGate` and a scripted fake driver of
your own in `tests/service/` (both must satisfy the Protocols). Rating
(every rule of C2, table-driven); each route's happy path and each error
code; check order (no 402 for a bad request); capped: full flow, unanswered
(released), max-duration hang-up, capture retry, failed capture; open: full
flow, unanswered (409, released), extend rules (too early, not active, race
with hang-up), payment lapse, credit after rating, billing run marks calls
settled and skips live channels; top-up idempotency; restart recovery; admin
auth; event timeline; agent proxy up and down.

## Part 4 — Work order: TEL (telephony)

Read first: `contracts.py`, `settings.py`, this file; and, for the real-call
driver, read (do not edit) how the sandbox places an outbound call:
`docker/api/src/services/esl_client.py` (`originate_call`, the dial string
through the SBC, its injection guard), `docker/freeswitch/CLAUDE.md`,
`docker/freeswitch/scripts/CLAUDE.md`, root `CLAUDE.md`.

1. `SimulatedDriver`: real elapsed time, the `SimOptions` outcomes, exact
   `CallEnded` facts, `on_end` exactly once in every path.
2. `EslDriver`: a real call on the sandbox FreeSWITCH over ESL, using only
   what FreeSWITCH already offers. **No file under `docker/` changes.** Your
   own minimal asyncio ESL client (auth, `bgapi originate`, event
   subscription for answer and hang-up, `uuid_kill`, reconnect). The
   answered leg is parked on something audible that already exists in the
   image (say what, and why it is safe). The call must carry a hard duration
   ceiling inside FreeSWITCH itself (`sched_hangup` or equivalent) so a
   crashed demo service can never leave a call up: the capped maximum for
   capped calls, and for open calls a ceiling the service keeps pushing
   forward (say how, within the `CallDriver` interface: the service calls
   `hangup`; the in-switch ceiling is your safety net, sized from the
   settings). Every value interpolated into an ESL command is validated
   (`call_id` shape, E.164 digits only); nothing from the request body is
   ever interpolated raw. Channel variables mark the call as the demo's so
   the sandbox CDR is attributable (`X402_ESL_CUSTOMER_ID`), and say what
   the platform's own rating will do with that CDR.
3. `validate_destination` for both drivers: E.164; NANP only; never
   emergency or N11, never 900/976 or other premium, toll-free refused;
   the ESL driver additionally requires membership of
   `X402_ALLOWED_DESTINATIONS`; `sim` refused by the ESL driver.
4. `docs/TELEPHONY.md`: how a paid call maps to the switch, the answer and
   billsec source, the safety net, exactly what the owner sets on the sandbox
   VM and checks, what cannot be proven without a real call, and how this
   would bind to the real products later (outbound API call, Build-a-Bot
   Operations Worker job) and why inbound products cannot be paid per call.

Tests (offline, required): the simulated driver's every outcome and timing
edge; destination validation table; the ESL driver against a scripted fake
ESL server on a local socket (auth, originate command shape, answer, remote
hang-up, service hang-up, no answer, busy, lost connection, injection
attempts refused); `on_end` exactly once everywhere.

## Part 5 — Work order: UI (frontend)

Read first: this file (C3, C5, C6). Look at `docker/ui/CLAUDE.md` §15/§18 for
the Granite CRAG look (tokens, light and dark); do not import from
`docker/ui` and do not edit it.

A single page (Vite + React + TypeScript, no router, no state library, no UI
kit; `npm run build` = `tsc -b && vite build`; all API paths relative). It is
for showing a non-technical executive what happens when a machine pays for a
phone call, so plain words first, protocol detail on demand.

1. **Sign-in**: asks once for the admin token, keeps it in `sessionStorage`,
   clear error on 401.
2. **Header strip**: network ("Base Sepolia test network, no real money"),
   call driver, seller address, the agent's address and test-USDC balance,
   health.
3. **Three scenario cards** (Top up · Capped call · Open-ended call), each
   with one sentence on how it is charged, the few inputs it needs with
   sensible defaults (number, seconds; simulated-call options only when the
   driver is simulated), and a Run button that calls the agent
   (`/v1/admin/agent/run`) and follows the run. Plus "Stop paying" for the
   open call and "Close channel".
4. **Live timeline** of events (polls `/v1/admin/events?after=`), grouped by
   call, each line a plain sentence with the actor, expandable to the wire
   detail (the 402 requirement, the payload summary). Transaction hashes
   link to `https://sepolia.basescan.org/tx/<hash>`.
5. **Calls table** (state, mode, seconds, authorized, rated, credited,
   settlement) with a detail drawer showing the rating arithmetic.
6. **Billing** panel: channels (deposit, charged, claimed, unclaimed,
   remaining), a "Run billing now" button, past runs with their calls and
   transactions.
7. Empty, loading and error states for everything; accessible (labels,
   focus, keyboard); responsive down to a laptop; both colour themes.

Report: `npm run build` result, lint result if you add one, each item done
or not done, anything in the contract you could not meet. Build under
`tedos lock run heavy --wait -- …`.

---

## Reporting (all teams)

Work in the foreground and report once, when done or truly blocked: what you
built (files), test command and its exact last lines, each numbered item done
/ not done, every assumption you made, everything that only the live test
network or a real call can prove, and any contract point you could not meet.
