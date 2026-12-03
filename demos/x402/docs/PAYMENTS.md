# Payments in the x402 demo

How the demo takes payment for phone calls with x402 version 2, the official
Python SDK (`x402` 2.30.0) and the public test facilitator, on **Base Sepolia
with test USDC only**. Nothing here has run against the live test network yet;
[what that leaves unproven](#not-proven-without-the-live-test-network) is
listed below.

- Seller side: `service/x402demo/payments/` (`build_gate`, `X402Gate`).
- Buyer side: `agent/x402agent/` (the agent and its wallet).
- One-time helpers: `tools/`.

## The three ways to pay

| | Top-up | Capped call | Open-ended call |
|---|---|---|---|
| Scheme | `exact` | `upto` | `batch-settlement` |
| The payer signs | an ERC-3009 transfer of exactly the price | a Permit2 permit for **at most** the ceiling, bound to the seller and to this facilitator | a deposit into a payment channel (once), then one voucher per block of talk time |
| On-chain, and when | one transfer, at once | **one** transfer of the **rated** amount, after hang-up. Nothing if the call was not answered | the deposit, when the call is answered. Then nothing per block. Later, one claim for all channels and one payout, in a billing run |
| Who pays gas | the facilitator | the facilitator | the facilitator |

### Top-up (`exact`)

`authorize` verifies the signed transfer with the facilitator; `capture`
settles it immediately. The amount captured must equal the amount signed.

### Capped call (`upto`)

The 402 asks for the ceiling (connect fee plus the paid seconds) and a
validity of ring time + call time + 180 seconds. The SDK client derives the
permit's deadline from that. `authorize` verifies the permit and stores the
signed payload; the call is placed. After hang-up the service rates the call
record and calls `capture(payment_id, rated)`; the gate settles **that
amount**, not the ceiling, by sending the facilitator the same payload with
the requirement's amount lowered (the SDK's partial-settlement path). A rated
amount of zero settles nothing.

### Open-ended call (`batch-settlement`)

A payment channel is the payer's deposit held by the scheme's contract, plus
vouchers. A voucher is the payer's signature over one number: the **highest
cumulative total** the seller may claim from this channel.

1. First request: the client sends a deposit authorization (ERC-3009) and a
   voucher for the first block. `authorize` verifies both and reserves the
   channel. No money moves while the phone rings.
2. Answered: `capture` has the facilitator make the deposit and commits the
   block against the voucher, off-chain. Not answered: `release` drops the
   reservation; nothing was deposited.
3. Each later block: a new voucher for `charged + block`. Verified locally or
   by the facilitator, committed off-chain. Nothing on-chain.
4. Hang-up: the call is rated. The blocks paid for but not used are given
   back with `credit_channel` (next section).
5. Billing run: every channel's unclaimed total is claimed in **one**
   transaction, then paid out to the seller in a second one.
6. Close: the payer asks for its unspent deposit. One transaction claims what
   is owed and refunds the rest.

The channel contract lets the payer withdraw unilaterally after a delay
(900 seconds, the scheme's minimum). The seller is protected by claiming
within that window; a billing run every 300 seconds (the default) does.

## The credit after rating

The service charges whole blocks in advance and rates the call afterwards, so
the charged total can be above the bill. `credit_channel(channel, amount)`
lowers the channel's charged total by the difference **before anything is
claimed**, so the rated call record is the bill.

Why lowering it is sound:

- A voucher is a ceiling, not a debt. The claim sent to the chain is
  `(the payer's voucher, total to claim)` with `total <= ceiling`; claiming
  less than the payer signed is always inside the payer's authorization.
- The only lower bound is what is already claimed. The gate refuses a credit
  that would take the charged total below the claimed total, or below the
  **claim floor**: the highest total ever *sent* in a claim, written to disk
  before the claim is submitted, so that a claim whose answer was lost still
  counts.
- A credit is refused (retryable) while a payment is in flight on the channel.

Why the payer's next voucher still verifies: the scheme accepts only a voucher
for exactly `charged + price`. After a credit the payer's client still holds
the old total, so its next voucher is too high. The server answers with the
SDK's corrective 402 (`invalid_batch_settlement_evm_cumulative_amount_mismatch`)
carrying the server's charged total and, as proof, the payer's own last
voucher signature. The SDK client checks that signature is its own, reads the
channel's balance and claimed total from the chain, adopts the new total and
signs again. The SDK's HTTP transport does this in one extra round trip; the
agent does nothing special beyond using a signer that can read the chain
(`X402_RPC_URL`). The gate changes one field, `chargedCumulativeAmount`, which
is exactly the field the SDK reports back.

Proved offline in `tests/payments/test_pay_channels.py`
(`test_credit_then_new_voucher_then_claim_equals_the_rated_total`): charge,
credit, a new voucher from the SDK client is accepted after one corrective
402, and the claim equals the rated total.

## Money safety

**Capture happens once.** Each authorization has a persisted state:
`authorized -> capturing -> captured`, or `released`, or `failed`.
`capturing` is written, with the amount, before the facilitator is asked to
settle. If the answer is lost (timeout, crash, restart) the next `capture`
does not resend blindly: it first asks the chain whether the payer's
single-use nonce (ERC-3009 `authorizationState`, Permit2 `nonceBitmap`) is
spent. Spent means the money moved: the capture is recorded as done (without
a transaction hash). Not spent means it is safe to settle. If the chain
cannot be read the capture fails as retryable and nothing is sent. Whatever
the gate does, that nonce makes a second transfer impossible on-chain.

**Replay.**

- `exact` and `upto`: one signed authorization is accepted once, ever
  (a unique key on payer + nonce, kept across restarts), including after a
  release.
- `batch-settlement`: a voucher is accepted only for exactly
  `charged + price`, and one request at a time per channel, so a voucher
  cannot be used twice in a row. **Known limit:** a voucher signs a total and
  nothing else (no nonce, no resource). When a credit brings the expected
  total back to a value the payer signed before, a copy of that earlier
  request header is acceptable once more. Someone holding such a copy could
  have a block charged to the payer's channel. It cannot exceed the payer's
  highest signed ceiling, cannot pay anyone but the seller, and works once.
  The header travels only under TLS, the gate never logs it, and the timeline
  shows signatures cut to 10 characters. This is a property of crediting on
  this scheme, pinned by a test
  (`test_known_limit_an_old_voucher_can_match_again_after_a_credit`). The
  alternative that avoids it is to never lower the charged total and keep a
  separate credit ledger that the claim subtracts; the price is that credited
  money stays locked in the channel until close. Decide before real money.
- A payment signed for another amount, recipient, network or resource is
  refused; the signature is what the facilitator checks, not what the request
  claims.

**Deadlines.** A capped call's permit must outlive the call. The gate refuses
a permit whose deadline is more than 60 seconds shorter than asked for, before
the call is placed, and refuses to start a settlement in the last 15 seconds
before the deadline. After that the capture fails for good (not retryable).

**Spending limits (buyer).** The agent's wallet refuses, before anything is
signed: a request priced above `X402_AGENT_MAX_PAYMENT_USD`; a deposit that
would put more than `X402_AGENT_MAX_DEPOSIT_USD` in the channel in total; and
a request to be paid in anything but test USDC on Base Sepolia.

**No custody.** The service holds no funds and no payer keys. A deposit sits
in the scheme's contract and stays the payer's until claimed against the
payer's voucher; the unspent part goes back on close. The only key the seller
side has is the receiver-authorizer key, which can sign claims and refunds
for channels that name it and can move nothing by itself.

**Restart.** Authorizations, capture results, channel records, the claim
floor and credits are on disk under `X402_DATA_DIR/payments`. A capped call
can be captured after a restart. A channel payment that was verified but not
yet charged when the process died is dropped uncharged (its reservation lived
in memory); stale channel lock files and reservations are cleared at start.

**Billing run.** One claim for all channels with something unclaimed (minus
the ones with a live call), then one payout. A lost claim answer is
reconciled from the chain by the next run and billed there, never claimed
twice. A failed payout is retried by the next run. What a close claimed is
reported by the next run too, so its calls are marked settled.

## Wallets and one-time setup (owner)

Three throwaway wallets, all for **Base Sepolia only**:

| Wallet | Setting | Needs funds? |
|---|---|---|
| Seller | `X402_PAY_TO` (address only) | No. Receives test USDC |
| Agent (buyer) | `X402_AGENT_PRIVATE_KEY` | Test USDC. No ETH |
| Receiver authorizer | `X402_RECEIVER_AUTHORIZER_KEY` | No. It only signs claims and refunds |

The public test facilitator does not advertise a receiver authorizer, so
**`X402_RECEIVER_AUTHORIZER_KEY` is required for open-ended calls**. Without
it the service still runs; `/health` says open-ended calls are off.

From `demos/x402`, with the virtualenv active:

```bash
mkdir -p ~/x402-keys && chmod 700 ~/x402-keys
python tools/new_wallet.py --key-file ~/x402-keys/seller.key       # note the address -> X402_PAY_TO
python tools/new_wallet.py --key-file ~/x402-keys/agent.key
python tools/new_wallet.py --key-file ~/x402-keys/authorizer.key
printf 'X402_AGENT_PRIVATE_KEY=%s\n' "$(cat ~/x402-keys/agent.key)" >> .env
printf 'X402_RECEIVER_AUTHORIZER_KEY=%s\n' "$(cat ~/x402-keys/authorizer.key)" >> .env
```

`new_wallet.py` prints only the address; the key goes to the file (mode 0600)
and nowhere else. Put the seller's address in `.env` as `X402_PAY_TO`.

Fund the **agent's address** with test USDC:

1. Open <https://faucet.circle.com>, choose **Base Sepolia** and **USDC**,
   paste the agent's address, request. Repeat if you want more.
2. Check: `python tools/balances.py <agent address>`.

About 5 test USDC covers a 1-dollar top-up, the 1-dollar channel deposit and
many calls. The deposit comes back when the channel is closed.

No approval transaction and no test ETH are needed: the top-up and the
channel deposit use ERC-3009 signatures, and for the capped call the
facilitator offers `eip2612GasSponsoring`, so the agent signs the Permit2
allowance with each payment and the facilitator submits it. Only if a
facilitator stops offering that: get a little Base Sepolia test ETH for the
agent's address and run
`python tools/permit2_allowance.py <agent address> --approve --key-file ~/x402-keys/agent.key`.

## Addresses used (Base Sepolia, `eip155:84532`)

| What | Address |
|---|---|
| Test USDC | `0x036CbD53842c5426634e7929541eC2318f3dCF7e` |
| Permit2 | `0x000000000022D473030F116dDEE9F6B43aC78BA3` |
| x402 `upto` Permit2 proxy | `0x4020A4f3b7b90ccA423B9fabCc0CE57C6C240002` |
| Batch settlement (channels) | `0x4020074e9dF2ce1deE5A9C1b5c3f541D02a10003` |
| ERC-3009 deposit collector | `0x4020806089470a89826cB9fB1f4059150b550004` |
| Facilitator signer (in the `upto` witness) | `0xd407e409E34E0b9afb99EcCeb609bDbcD5e7f1bf` |

All come from the SDK's constants, except the facilitator signer, which
`GET https://x402.org/facilitator/supported` reported on 2026-12-02 together
with `exact`, `upto`, `batch-settlement` and the extensions
`eip2612GasSponsoring` and `erc20ApprovalGasSponsoring`.

## What the gate writes to the timeline

`challenge_issued`, `payment_rejected`, `payment_verified`, `payment_settled`,
`payment_released`, `channel_deposit`, `channel_charged`, `channel_credited`,
`channel_closed`, `billing_run`. The agent posts `agent_request`,
`agent_challenge`, `agent_signed`, `agent_run_started`, `agent_run_finished`.
Signatures are cut to 10 characters; keys and tokens never appear.

## Not proven without the live test network

The tests run offline against a fake facilitator that enforces the money
rules with real signature checks, but it is not the facilitator. Only a live
run on Base Sepolia can show:

1. That the facilitator accepts what the SDK client signs for each scheme,
   and its real error codes and timings.
2. `upto` settling less than the ceiling, with the sponsored EIP-2612 permit,
   on test USDC.
3. `batch-settlement` end to end: the ERC-3009 deposit, a claim for **less
   than the voucher's ceiling** after a credit (the contract rule the credit
   relies on), the payout, and the cooperative refund with our own
   receiver-authorizer signatures.
   The offline ledger assumes a claim for a total that is already claimed is
   a no-op, as the SDK's facilitator code treats it; the cooperative close
   after a billing run depends on that.
4. The corrective resync against the real chain: the client reads
   `channels(channelId)` over `X402_RPC_URL`.
5. That the SDK's contract addresses above are the ones deployed on Base
   Sepolia.
6. The lost-answer recovery reading `authorizationState` and `nonceBitmap`
   from the real contracts.
7. Latency: a facilitator verification on the first block and a deposit at
   answer time each add a network round trip to call set-up.
