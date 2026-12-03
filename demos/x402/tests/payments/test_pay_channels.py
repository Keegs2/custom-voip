"""batch-settlement through the gate: deposit, voucher charges, the credit
after rating (with the SDK client's resync), the billing run, the
cooperative close, and what a restart leaves behind."""
from __future__ import annotations

import asyncio

import pytest
from pay_support import RESOURCE, World, price
from eth_account import Account
from x402.http.utils import decode_payment_required_header
from x402.mechanisms.evm.batch_settlement.client import RefundOptions
from x402.mechanisms.evm.batch_settlement.errors import (
    ERR_CHANNEL_BUSY,
    ERR_CUMULATIVE_AMOUNT_MISMATCH,
)
from x402_fakes import FakeRpcSigner

from x402agent.wallet import build_wallet
from x402demo.contracts import CaptureFailed, ChannelBusy, GateUnavailable, PaymentRequired

DEPOSIT = 1_000_000
FIRST = 40_000      # connect fee + first block
BLOCK = 30_000      # each later block
CLOSE_URL = "http://localhost:8402/v1/channels/close"


def block(amount: int):
    return price("batch-settlement", amount, timeout=150, min_deposit=DEPOSIT)


async def pay(world: World, amount: int) -> None:
    """One paid request through the SDK's HTTP transport (402, sign, retry,
    and the corrective resync when the server's total has moved)."""
    async with world.http(lambda _request: block(amount)) as http:
        response = await http.post(RESOURCE)
    assert response.status_code == 200, response.text


async def only_channel(world: World):
    (state,) = [c for c in await world.gate.list_channels() if not c.closed]
    return state


# ------------------------------------------------------------ deposit / charge
async def test_first_payment_deposits_on_capture_and_charges_off_chain(world: World):
    p = block(FIRST)
    funds = world.chain.balance(world.buyer.address)
    auth = await world.gate.authorize(await world.sign(p), p)
    assert auth.scheme == "batch-settlement" and auth.authorized == FIRST and auth.valid_until is None
    # Verified, not answered yet: no money has moved and there is no channel.
    assert world.chain.balance(world.buyer.address) == funds
    assert await world.gate.list_channels() == []

    with pytest.raises(CaptureFailed):
        await world.gate.capture(auth.payment_id, FIRST - 1)
    settlement = await world.gate.capture(auth.payment_id, FIRST)
    state = settlement.channel
    assert state.channel_id == auth.channel_id
    assert (state.payer, state.deposit, state.charged, state.claimed, state.voucher_cap) == (
        world.buyer.address.lower(), DEPOSIT, FIRST, 0, FIRST)
    assert (state.unclaimed, state.remaining, state.closed) == (FIRST, DEPOSIT - FIRST, False)
    assert settlement.transaction is None                      # the charge itself is off-chain
    assert settlement.deposit_transaction == world.chain.transactions[0]
    assert "PAYMENT-RESPONSE" in settlement.response_headers
    assert world.chain.balance(world.buyer.address) == funds - DEPOSIT
    assert world.chain.balance(world.seller) == 0
    assert world.chain.channel(state.channel_id).balance == DEPOSIT
    assert await world.gate.capture(auth.payment_id, FIRST) == settlement
    assert len(world.facilitator.settle_calls) == 1
    assert await world.gate.channel_state(state.channel_id.upper().replace("0X", "0x")) == state
    assert world.events.last("channel_deposit")["data"]["amount"] == str(DEPOSIT)
    assert world.events.last("channel_charged")["data"]["charged"] == str(FIRST)


async def test_later_blocks_are_vouchers_with_nothing_on_chain(world: World):
    await pay(world, FIRST)
    transactions = len(world.chain.transactions)
    await pay(world, BLOCK)
    await pay(world, BLOCK)
    state = await only_channel(world)
    assert (state.deposit, state.charged, state.voucher_cap) == (DEPOSIT, FIRST + 2 * BLOCK, FIRST + 2 * BLOCK)
    assert len(world.chain.transactions) == transactions
    assert [c["type"] for c in world.facilitator.settle_calls] == ["deposit"]


async def test_unanswered_open_call_is_released_without_a_deposit(world: World):
    p = block(FIRST)
    funds = world.chain.balance(world.buyer.address)
    auth = await world.gate.authorize(await world.sign(p), p)
    await world.gate.release(auth.payment_id)
    assert world.chain.balance(world.buyer.address) == funds and world.facilitator.settle_calls == []
    assert await world.gate.list_channels() == []
    with pytest.raises(CaptureFailed):
        await world.gate.capture(auth.payment_id, FIRST)
    await pay(world, FIRST)                                    # the channel is not left reserved
    assert (await only_channel(world)).charged == FIRST


async def test_second_payment_waits_for_the_first_to_finish(world: World):
    await pay(world, FIRST)
    p = block(BLOCK)
    headers = await world.sign(p)
    auth = await world.gate.authorize(headers, p)
    with pytest.raises(PaymentRequired) as e:
        await world.gate.authorize(headers, p)
    assert e.value.reason == ERR_CHANNEL_BUSY
    await world.gate.capture(auth.payment_id, BLOCK)
    with pytest.raises(PaymentRequired) as replay:               # the same voucher again: stale now
        await world.gate.authorize(headers, p)
    assert replay.value.reason == ERR_CUMULATIVE_AMOUNT_MISMATCH
    assert (await only_channel(world)).charged == FIRST + BLOCK


async def test_deposit_that_fails_charges_nothing(world: World):
    p = block(FIRST)
    auth = await world.gate.authorize(await world.sign(p), p)
    funds = world.chain.usdc[world.buyer.address.lower()]
    world.chain.usdc[world.buyer.address.lower()] = 0
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, FIRST)
    assert e.value.retryable is False
    assert await world.gate.list_channels() == []
    world.chain.usdc[world.buyer.address.lower()] = funds
    await pay(world, FIRST)
    assert (await only_channel(world)).charged == FIRST


# ---------------------------------------------------------------------- credit
async def test_credit_then_new_voucher_then_claim_equals_the_rated_total(world: World):
    # Call 1: three blocks paid, rated at 55_000.
    await pay(world, FIRST)
    await pay(world, BLOCK)
    await pay(world, BLOCK)
    channel_id = (await only_channel(world)).channel_id
    state = await world.gate.credit_channel(channel_id, 45_000, reason="call rated below the blocks paid")
    assert (state.charged, state.claimed, state.voucher_cap) == (55_000, 0, 100_000)
    assert world.events.last("channel_credited")["data"] == {
        "channel_id": channel_id, "amount": "45000", "charged_before": "100000", "charged": "55000",
        "claimed": "0", "reason": "call rated below the blocks paid"}
    # The payer's wallet still believes 100_000 was charged.
    assert world.wallet.storage.get(channel_id).charged_cumulative_amount == "100000"

    # Call 2: the SDK client signs on its old total, is corrected, signs again.
    refusals = world.events.kinds().count("payment_rejected")
    await pay(world, FIRST)
    corrective = [e for e in world.events.items if e["kind"] == "payment_rejected"][refusals:]
    assert [e["data"]["reason"] for e in corrective] == [ERR_CUMULATIVE_AMOUNT_MISMATCH]
    state = await only_channel(world)
    assert (state.charged, state.voucher_cap) == (95_000, 95_000)
    assert world.wallet.storage.get(channel_id).charged_cumulative_amount == "95000"
    await pay(world, BLOCK)                                    # back in step: no further correction
    assert world.events.kinds().count("payment_rejected") == refusals + 1
    state = await world.gate.credit_channel(channel_id, 25_000, reason="call 2 rated at 45000")
    assert state.charged == 100_000

    # The bill is the rated calls: 55_000 + 45_000, and that is what is claimed.
    run = await world.gate.run_billing()
    assert run.error is None and run.skipped == []
    (claim,) = run.claims
    assert (claim.channel_id, claim.payer, claim.amount, claim.cumulative) == (
        channel_id, world.buyer.address.lower(), 100_000, 100_000)
    assert run.total == 100_000 and run.claim_transaction and run.settle_transaction
    assert world.chain.channel(channel_id).claimed == 100_000
    assert world.chain.balance(world.seller) == 100_000
    state = await only_channel(world)
    assert (state.charged, state.claimed, state.unclaimed, state.remaining) == (100_000, 100_000, 0, 900_000)

    # And the channel keeps working after the claim.
    await pay(world, FIRST)
    assert (await only_channel(world)).charged == 140_000


async def test_corrective_402_carries_the_servers_total_and_the_payers_own_signature(world: World):
    await pay(world, FIRST)
    channel_id = (await only_channel(world)).channel_id
    await world.gate.credit_channel(channel_id, 10_000, reason="rated")
    p = block(BLOCK)
    with pytest.raises(PaymentRequired) as e:
        await world.gate.authorize(await world.sign(p), p)
    required = decode_payment_required_header(e.value.challenge.headers["PAYMENT-REQUIRED"])
    assert required.error == ERR_CUMULATIVE_AMOUNT_MISMATCH
    extra = required.accepts[0].extra
    assert extra["channelState"]["chargedCumulativeAmount"] == "30000"
    assert extra["voucherState"]["signedMaxClaimable"] == str(FIRST)
    assert (await only_channel(world)).charged == 30_000        # the refused attempt charged nothing


async def test_credit_is_bounded_by_what_is_unclaimed(world: World):
    await pay(world, FIRST)
    await pay(world, BLOCK)
    channel_id = (await only_channel(world)).channel_id
    for bad in (70_001, -1):
        with pytest.raises(CaptureFailed) as e:
            await world.gate.credit_channel(channel_id, bad, reason="x")
        assert e.value.retryable is False
    with pytest.raises(CaptureFailed):
        await world.gate.credit_channel("0x" + "ab" * 32, 1, reason="x")
    with pytest.raises(CaptureFailed):
        await world.gate.credit_channel("not-a-channel", 1, reason="x")
    assert (await world.gate.credit_channel(channel_id, 0, reason="x")).charged == 70_000
    assert world.events.kinds().count("channel_credited") == 0

    await world.gate.credit_channel(channel_id, 20_000, reason="rated")
    run = await world.gate.run_billing()
    assert run.total == 50_000
    with pytest.raises(CaptureFailed) as claimed:              # claimed money is never given back here
        await world.gate.credit_channel(channel_id, 1, reason="x")
    assert "not yet claimed" in claimed.value.reason
    assert (await only_channel(world)).charged == 50_000


async def test_credit_waits_for_a_payment_in_flight(world: World):
    await pay(world, FIRST)
    channel_id = (await only_channel(world)).channel_id
    p = block(BLOCK)
    auth = await world.gate.authorize(await world.sign(p), p)
    with pytest.raises(CaptureFailed) as e:
        await world.gate.credit_channel(channel_id, 10_000, reason="x")
    assert e.value.retryable is True
    await world.gate.capture(auth.payment_id, BLOCK)
    assert (await world.gate.credit_channel(channel_id, 10_000, reason="x")).charged == 60_000


async def test_known_limit_an_old_voucher_can_match_again_after_a_credit(world: World):
    """Pinned on purpose (docs/PAYMENTS.md, "Replay"). A voucher signs a
    cumulative total and nothing else, so when a credit brings the expected
    total back to one the payer already signed, that earlier request header
    is acceptable once more. It can never charge beyond what the payer
    signed, and never twice."""
    await pay(world, FIRST)
    p = block(BLOCK)
    old_header = await world.sign(p)                             # the voucher for 70_000
    auth = await world.gate.authorize(old_header, p)
    await world.gate.capture(auth.payment_id, BLOCK)
    channel_id = auth.channel_id
    await world.gate.credit_channel(channel_id, BLOCK, reason="rated")

    again = await world.gate.authorize(old_header, p)
    await world.gate.capture(again.payment_id, BLOCK)
    state = await only_channel(world)
    assert state.charged == FIRST + BLOCK == state.voucher_cap   # exactly the signed ceiling, no more
    with pytest.raises(PaymentRequired):
        await world.gate.authorize(old_header, p)
    assert (await world.gate.run_billing()).total == FIRST + BLOCK
    assert world.chain.channel(channel_id).claimed <= state.voucher_cap


# --------------------------------------------------------------------- billing
async def second_buyer(world: World):
    other = Account.create()
    world.chain.fund(other.address, 5_000_000)
    first_wallet = world.wallet

    async def emit(*_args) -> None:
        return None

    world.wallet = build_wallet(
        FakeRpcSigner(other, world.chain), network="eip155:84532", max_payment=10_000_000,
        max_deposit=2_000_000, data_dir=world.tmp / "second", emit=emit,
    )
    await pay(world, FIRST)
    world.wallet = first_wallet
    return other.address.lower()


async def test_billing_claims_every_channel_in_one_batch_and_skips_live_ones(world: World):
    await pay(world, FIRST)
    mine = (await only_channel(world)).channel_id
    other_payer = await second_buyer(world)
    theirs = next(c.channel_id for c in await world.gate.list_channels() if c.payer == other_payer)

    run = await world.gate.run_billing(skip_channels=[theirs.upper().replace("0X", "0x")])
    assert [c.channel_id for c in run.claims] == [mine] and run.skipped == [theirs]
    assert run.total == FIRST and world.chain.channel(theirs).claimed == 0

    await pay(world, BLOCK)
    calls = len(world.facilitator.settle_calls)
    run = await world.gate.run_billing()
    assert {c.channel_id: (c.amount, c.cumulative) for c in run.claims} == {
        mine: (BLOCK, FIRST + BLOCK), theirs: (FIRST, FIRST)}
    assert run.total == BLOCK + FIRST
    assert [c["type"] for c in world.facilitator.settle_calls[calls:]] == ["claim", "settle"]   # one batch
    assert world.chain.balance(world.seller) == 2 * FIRST + BLOCK
    assert world.events.last("billing_run")["data"]["total"] == str(BLOCK + FIRST)


async def test_billing_with_nothing_to_claim_touches_nothing(world: World):
    empty = await world.gate.run_billing()
    assert (empty.claims, empty.total, empty.claim_transaction, empty.settle_transaction, empty.error) == (
        [], 0, None, None, None)
    await pay(world, FIRST)
    await world.gate.run_billing()
    calls = len(world.facilitator.settle_calls)
    again = await world.gate.run_billing()
    assert again.claims == [] and again.total == 0 and again.error is None
    assert again.skipped == [(await only_channel(world)).channel_id]
    assert len(world.facilitator.settle_calls) == calls


async def test_claim_whose_answer_was_lost_is_reconciled_not_repeated(world: World):
    await pay(world, FIRST)
    await pay(world, BLOCK)
    channel_id = (await only_channel(world)).channel_id
    world.facilitator.outage, world.facilitator.outage_on = "after", "claim"
    lost = await world.gate.run_billing()
    assert lost.claims == [] and lost.error and lost.total == 0
    assert world.chain.channel(channel_id).claimed == 70_000    # it did land
    assert (await only_channel(world)).claimed == 0             # but the gate was never told

    # The claim floor holds even though the local record says nothing is claimed.
    with pytest.raises(CaptureFailed):
        await world.gate.credit_channel(channel_id, 1, reason="x")

    world.reader.down = True
    blind = await world.gate.run_billing()
    assert blind.claims == [] and blind.skipped == [channel_id]

    world.reader.down = False
    calls = len(world.facilitator.settle_calls)
    run = await world.gate.run_billing()
    (claim,) = run.claims
    assert (claim.amount, claim.cumulative) == (70_000, 70_000) and run.error is None
    assert [c["type"] for c in world.facilitator.settle_calls[calls:]] == ["settle"]   # no second claim
    assert world.chain.balance(world.seller) == 70_000
    assert (await only_channel(world)).claimed == 70_000


async def test_failed_payout_is_retried_by_the_next_run(world: World):
    await pay(world, FIRST)
    world.facilitator.outage, world.facilitator.outage_on = "before", "settle"
    run = await world.gate.run_billing()
    assert run.total == FIRST and run.settle_transaction is None and "settle" in run.error
    assert world.chain.balance(world.seller) == 0
    retry = await world.gate.run_billing()
    assert retry.claims == [] and retry.settle_transaction and retry.error is None
    assert world.chain.balance(world.seller) == FIRST


async def test_billing_never_raises(world: World):
    await pay(world, FIRST)
    world.facilitator.outage, world.facilitator.outage_on = "before", "claim"
    run = await world.gate.run_billing()
    assert run.claims == [] and run.error and world.chain.balance(world.seller) == 0
    assert (await world.gate.run_billing()).total == FIRST


# ----------------------------------------------------------------------- close
class Reply:
    def __init__(self, status: int, headers: dict[str, str]):
        self.status = status
        self.headers = headers

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers.items() if k.lower() == name.lower()), None)


async def close(world: World, *, busy=()):
    """The payer's cooperative close, made by the SDK client (which is
    synchronous) against the gate."""
    loop = asyncio.get_running_loop()
    results = []

    async def handle(headers: dict[str, str]) -> Reply:
        try:
            closed = await world.gate.close_channel(headers, CLOSE_URL, busy_channels=busy)
        except PaymentRequired as e:
            return Reply(402, e.challenge.headers)
        except ChannelBusy:
            return Reply(409, {})
        results.append(closed)
        return Reply(200, closed.response_headers)

    def fetch(_url: str, headers: dict[str, str]) -> Reply:
        return asyncio.run_coroutine_threadsafe(handle(headers), loop).result()

    await asyncio.to_thread(world.wallet.channels.refund, CLOSE_URL, RefundOptions(fetch=fetch))
    return results[0]


async def test_close_refunds_the_unspent_deposit_and_bills_what_was_used(world: World):
    await pay(world, FIRST)
    await pay(world, BLOCK)
    channel_id = (await only_channel(world)).channel_id
    await world.gate.credit_channel(channel_id, 15_000, reason="rated")
    funds = world.chain.balance(world.buyer.address)

    closed = await close(world)
    assert closed.refunded == DEPOSIT - 55_000 and closed.transaction
    assert (closed.channel.closed, closed.channel.charged, closed.channel.claimed) == (True, 55_000, 55_000)
    assert world.chain.balance(world.buyer.address) == funds + DEPOSIT - 55_000
    onchain = world.chain.channel(channel_id)
    assert (onchain.balance, onchain.claimed) == (55_000, 55_000)
    assert world.wallet.storage.get(channel_id) is None
    (listed,) = await world.gate.list_channels()
    assert listed.closed and listed.unclaimed == 0 and listed.remaining == 0
    assert world.events.last("channel_closed")["data"] == {
        "channel_id": channel_id, "refunded": str(DEPOSIT - 55_000), "claimed": "55000",
        "transaction": closed.transaction}

    # What the close claimed is billed by the next run, and paid out by it.
    run = await world.gate.run_billing()
    (claim,) = run.claims
    assert (claim.channel_id, claim.amount, claim.cumulative) == (channel_id, 55_000, 55_000)
    assert run.claim_transaction == closed.transaction and run.settle_transaction
    assert world.chain.balance(world.seller) == 55_000
    assert (await world.gate.run_billing()).claims == []

    # The same payer can open the channel again with a fresh deposit.
    await pay(world, FIRST)
    state = await only_channel(world)
    assert (state.closed, state.charged, state.deposit) == (False, 55_000 + FIRST, 55_000 + DEPOSIT)


async def test_close_after_everything_was_claimed_only_refunds(world: World):
    await pay(world, FIRST)
    assert (await world.gate.run_billing()).total == FIRST
    funds = world.chain.balance(world.buyer.address)
    closed = await close(world)
    assert closed.refunded == DEPOSIT - FIRST and closed.channel.closed
    assert world.chain.balance(world.buyer.address) == funds + DEPOSIT - FIRST
    assert world.events.last("channel_closed")["data"]["claimed"] == "0"
    calls = len(world.facilitator.settle_calls)
    run = await world.gate.run_billing()                        # nothing new to bill or pay out
    assert run.claims == [] and run.error is None
    assert len(world.facilitator.settle_calls) == calls
    assert world.chain.balance(world.seller) == FIRST


async def test_close_is_refused_while_the_channel_has_a_live_call(world: World):
    await pay(world, FIRST)
    state = await only_channel(world)
    funds = world.chain.balance(world.buyer.address)
    with pytest.raises(RuntimeError, match="409"):
        await close(world, busy=[state.channel_id])
    assert world.chain.balance(world.buyer.address) == funds
    assert await only_channel(world) == state


async def test_close_needs_a_refund_request(world: World):
    with pytest.raises(PaymentRequired) as missing:
        await world.gate.close_channel({}, CLOSE_URL, busy_channels=())
    required = decode_payment_required_header(missing.value.challenge.headers["PAYMENT-REQUIRED"])
    assert (required.accepts[0].scheme, required.accepts[0].amount) == ("batch-settlement", "0")
    await pay(world, FIRST)
    close_price = price("batch-settlement", 0, timeout=120, resource=CLOSE_URL)
    with pytest.raises(PaymentRequired) as voucher:             # a zero-priced voucher is not a close
        await world.gate.close_channel(await world.sign(close_price), CLOSE_URL, busy_channels=())
    assert voucher.value.reason == "malformed_payment"
    assert (await only_channel(world)).charged == FIRST


# --------------------------------------------------------------------- restart
async def test_channel_state_survives_a_restart(world: World):
    await pay(world, FIRST)
    await pay(world, BLOCK)
    state = await only_channel(world)
    await world.gate.credit_channel(state.channel_id, 5_000, reason="rated")
    await world.gate.stop()
    await world.start_gate()
    after = await only_channel(world)
    assert (after.deposit, after.charged, after.claimed) == (DEPOSIT, 65_000, 0)
    await pay(world, BLOCK)                                      # resync, then charge
    assert (await world.gate.run_billing()).total == 95_000


async def test_payment_in_flight_at_a_restart_is_dropped_uncharged(world: World):
    await pay(world, FIRST)
    p = block(BLOCK)
    auth = await world.gate.authorize(await world.sign(p), p)
    lock = world.tmp / "data" / "payments" / "channels" / "server" / f"{auth.channel_id}.json.lock"
    lock.write_text("")                                          # the process died holding it
    await world.gate.stop()
    await world.start_gate()
    assert not lock.exists()
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, BLOCK)
    assert e.value.retryable is False and "restart" in e.value.reason
    assert (await only_channel(world)).charged == FIRST
    await world.gate.credit_channel(auth.channel_id, 10_000, reason="rated at restart")
    await pay(world, BLOCK)                                      # the reservation did not outlive it
    assert (await only_channel(world)).charged == FIRST - 10_000 + BLOCK


# ------------------------------------------------------------ no authorizer key
async def test_without_the_authorizer_key_only_channels_are_off(world: World):
    world.authorizer_key = None
    await world.start_gate()
    health = await world.gate.health()
    assert health["ok"] is True and health["schemes"] == ["exact", "upto"]
    assert "X402_RECEIVER_AUTHORIZER_KEY" in health["detail"]
    with pytest.raises(GateUnavailable):
        await world.gate.authorize({}, block(FIRST))
    with pytest.raises(GateUnavailable):
        await world.gate.close_channel({}, CLOSE_URL, busy_channels=())
    assert (await world.gate.run_billing()).error
    top_up = price("exact", 1_000_000)
    auth = await world.gate.authorize(await world.sign(top_up), top_up)
    assert (await world.gate.capture(auth.payment_id, 1_000_000)).transaction
