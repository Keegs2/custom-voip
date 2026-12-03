# x402 payments demo

A small, standalone demonstration of a machine paying for phone calls with the
[x402 protocol](https://www.x402.org) (version 2). It uses the real protocol,
the official Python SDK and the public test facilitator on the **Base Sepolia
test network** with test USDC. **No real money moves**, and the service refuses
to start on any other network.

It is separate from the platform: its own containers, its own small database.
Sandbox only.

**Using it:** platform administrators open the **Payphone** tab in the portal.
The platform API proxies a fixed list of the demo's routes
(`docker/api/src/routers/payphone.py`) and holds the demo's admin token, so
nobody types a token. `DEPLOY.md` section 4 connects the two. The demo's own
page (`web/`) still works behind an SSH tunnel as the fallback.

## What it shows

| The buyer | x402 scheme | How it is charged |
|---|---|---|
| Tops up a prepaid balance | `exact` | A fixed price, paid on-chain at once |
| Places a **capped call** ("up to N seconds") | `upto` | Signs a ceiling. After hang-up the call record is rated and only the real cost is settled, once. A call nobody answers costs nothing |
| Places an **open-ended call** | `batch-settlement` | Opens a payment channel with a deposit and signs a voucher for each block of talk time; nothing goes on-chain per block. After hang-up the call record is rated and unused time is credited back. A later **billing run** claims every finished call in one batch |

The third row is the platform's usual model (rate the call records, bill
afterwards) expressed in x402.

## The pieces

| Piece | Where | What it is |
|---|---|---|
| Service | `service/` | The seller: FastAPI, the call lifecycle, rating, billing runs, the event timeline. Port 8402 |
| Payments | `service/x402demo/payments/` | The three schemes on the x402 SDK: verify, charge, credit, batch claim, close |
| Calls | `service/x402demo/calls/` | `simulated` (default, no phone rings) or `esl` (a real call on the sandbox FreeSWITCH) |
| Agent | `agent/` | The buyer, with its own test wallet and spending limits. Runs the scenarios |
| Page | `web/` | The demo's own page (the fallback): run each scenario and watch every step, the calls and the billing. The portal's Payphone tab shows the same |
| Tools | `tools/` | Make a test wallet, check balances |

Read next: `DEPLOY.md` (run it), `docs/PAYMENTS.md` (how each scheme works
here and what is not yet proven), `docs/TELEPHONY.md` (real calls: read it
before turning them on), `CONTRACT.md` (the interfaces the pieces were built
to).

## Develop

```
cd demos/x402
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q          # offline; no network, no wallet
cd web && npm ci && npm run build
```

`tests/integration` runs the service, the payment gate, the simulated call
driver and the agent together over a fake facilitator and chain.

## Known limits (it is a demo)

- Test network only. Real money needs counsel sign-off first
  (`docs/PAYMENTS_SYSTEM_DESIGN.md`, section 1) and is not a setting here.
- The x402 Python SDK is marked alpha (2.30.0, pinned).
- After a credit, a copy of one earlier voucher of the same payer could be
  accepted once more (it pays only the seller, never above what the payer
  signed). Explained in `docs/PAYMENTS.md`; decide before any real use.
- Requests without payment are not rate-limited and each adds a timeline
  line. The service listens on 127.0.0.1 by default for that reason; for the
  Payphone tab it listens on the platform bridge's host address
  (`X402_BIND=172.28.0.1`), which is reachable from the VM and its containers
  only.
- With real calls (`docker-compose.esl.yml`) the service listens on 127.0.0.1
  only, so the Payphone tab cannot reach it; use the demo's own page.
- A real call costs real carrier minutes while the payer pays test tokens.
  The destination allow-list and the concurrent-call limit bound that.
