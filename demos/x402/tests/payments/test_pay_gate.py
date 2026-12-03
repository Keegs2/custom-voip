"""exact and upto through the gate: challenge shape, every refusal, capture
exactly once (also across a lost answer and a restart), partial settlement,
deadlines, release."""
from __future__ import annotations

import json
import re

import pytest
from pay_support import RESOURCE, World, price
from eth_account import Account
from x402 import x402Client
from x402.http.utils import (
    decode_payment_required_header,
    decode_payment_signature_header,
    encode_payment_signature_header,
)
from x402.mechanisms.evm.exact import ExactEvmClientScheme
from x402_fakes import FACILITATOR_ADDRESS, NETWORK, USDC, FakeRpcSigner

from x402demo.contracts import CaptureFailed, GateUnavailable, PaymentGate, PaymentRequired

TOPUP = 1_000_000
CEILING = 130_000


def decoded(challenge):
    return decode_payment_required_header(challenge.headers["PAYMENT-REQUIRED"])


# ------------------------------------------------------------------ challenge
async def test_gate_satisfies_the_contract_protocol(world: World):
    assert isinstance(world.gate, PaymentGate)
    health = await world.gate.health()
    assert health == {"ok": True, "facilitator": "https://x402.org/facilitator", "network": NETWORK,
                      "schemes": ["exact", "upto", "batch-settlement"], "detail": "ready"}


@pytest.mark.parametrize("scheme", ["exact", "upto", "batch-settlement"])
async def test_challenge_is_x402_v2_for_each_scheme(world: World, scheme: str):
    challenge = world.gate.challenge(price(scheme, 70_000, timeout=150, min_deposit=1_000_000))
    assert challenge.status_code == 402
    required = decoded(challenge)
    assert required.x402_version == 2
    assert required.resource.url == RESOURCE
    (accept,) = required.accepts
    assert (accept.scheme, accept.network, accept.amount, accept.asset, accept.pay_to,
            accept.max_timeout_seconds) == (scheme, NETWORK, "70000", USDC, world.seller, 150)
    assert challenge.body["accepts"][0]["payTo"] == world.seller      # body mirrors the header
    assert challenge.body["x402Version"] == 2
    if scheme == "exact":
        assert accept.extra["name"] == "USDC" and accept.extra["version"] == "2"
        assert required.extensions is None
    if scheme == "upto":
        assert accept.extra["assetTransferMethod"] == "permit2"
        assert accept.extra["facilitatorAddress"] == FACILITATOR_ADDRESS
        assert "eip2612GasSponsoring" in required.extensions
    if scheme == "batch-settlement":
        authorizer = Account.from_key(world.authorizer_key).address
        assert accept.extra["receiverAuthorizer"] == authorizer
        assert accept.extra["withdrawDelay"] == 900
        assert accept.extra["minDeposit"] == "1000000"


async def test_challenge_error_is_carried(world: World):
    assert decoded(world.gate.challenge(price("exact", TOPUP), error="nope")).error == "nope"


# -------------------------------------------------------------------- refusals
async def refused(world: World, headers, p) -> PaymentRequired:
    with pytest.raises(PaymentRequired) as e:
        await world.gate.authorize(headers, p)
    assert e.value.challenge.status_code == 402
    assert decoded(e.value.challenge).error == (None if e.value.reason == "payment_required" else e.value.reason)
    return e.value


async def test_missing_payment_gets_the_challenge(world: World):
    p = price("exact", TOPUP)
    error = await refused(world, {}, p)
    assert error.reason == "payment_required"
    event = world.events.last("challenge_issued")
    assert event["data"]["requirement"] == {
        "scheme": "exact", "network": NETWORK, "amount": str(TOPUP), "asset": USDC,
        "payTo": world.seller, "maxTimeoutSeconds": 330,
    }


@pytest.mark.parametrize("header", ["not base64 !!", "e30=", "WzEsMl0="])
async def test_malformed_payment_is_refused(world: World, header: str):
    error = await refused(world, {"PAYMENT-SIGNATURE": header}, price("exact", TOPUP))
    assert error.reason == "malformed_payment"
    assert world.facilitator.verify_calls == 0


def forge_accepted(headers: dict[str, str], real) -> dict[str, str]:
    """Keep the signature, but claim it was made for the real requirement."""
    payload = decode_payment_signature_header(headers["PAYMENT-SIGNATURE"])
    payload.accepted = real
    return {"PAYMENT-SIGNATURE": encode_payment_signature_header(payload)}


@pytest.mark.parametrize("scheme", ["exact", "upto"])
async def test_underpriced_payment_is_refused(world: World, scheme: str):
    p = price(scheme, 500_000)
    real = decoded(world.gate.challenge(p)).accepts[0]

    def cheaper(required):
        required.accepts[0].amount = "5"
        return required

    honest = await world.sign(p, mutate=cheaper)
    assert (await refused(world, honest, p)).reason == "amount_mismatch"
    # The signature covers 5 units; saying otherwise does not change that.
    lying = forge_accepted(honest, real)
    error = await refused(world, lying, p)
    assert error.reason in ("authorization_value_mismatch", "amount_exceeds_permitted")
    assert world.chain.balance(world.seller) == 0


async def test_wrong_network_is_refused(world: World):
    p = price("exact", TOPUP)
    real = decoded(world.gate.challenge(p)).accepts[0]
    payload = decode_payment_signature_header((await world.sign(p))["PAYMENT-SIGNATURE"])
    payload.accepted = payload.accepted.model_copy(update={"network": "eip155:8453"})
    claimed = {"PAYMENT-SIGNATURE": encode_payment_signature_header(payload)}
    assert (await refused(world, claimed, p)).reason == "network_mismatch"

    # Signed for Base mainnet's chain id, presented as a Base Sepolia payment.
    mainnet = x402Client()
    mainnet.set_spend_controls(False)
    mainnet.register("eip155:8453", ExactEvmClientScheme(FakeRpcSigner(world.buyer, world.chain)))
    required = decoded(world.gate.challenge(p))
    required.accepts[0].network = "eip155:8453"
    signed = await mainnet.create_payment_payload(required)
    signed.accepted = real
    headers = {"PAYMENT-SIGNATURE": encode_payment_signature_header(signed)}
    assert (await refused(world, headers, p)).reason == "invalid_signature"
    assert world.chain.balance(world.seller) == 0


@pytest.mark.parametrize("scheme", ["exact", "upto"])
async def test_wrong_recipient_is_refused(world: World, scheme: str):
    p = price(scheme, 500_000)
    real = decoded(world.gate.challenge(p)).accepts[0]
    thief = Account.create().address

    def elsewhere(required):
        required.accepts[0].pay_to = thief
        return required

    honest = await world.sign(p, mutate=elsewhere)
    assert (await refused(world, honest, p)).reason == "recipient_mismatch"
    assert (await refused(world, forge_accepted(honest, real), p)).reason == "recipient_mismatch"


async def test_payment_for_another_resource_is_refused(world: World):
    headers = await world.sign(price("exact", TOPUP, resource="http://localhost:8402/v1/other"))
    assert (await refused(world, headers, price("exact", TOPUP))).reason == "resource_mismatch"


async def test_replayed_exact_payment_is_refused(world: World):
    p = price("exact", TOPUP)
    headers = await world.sign(p)
    auth = await world.gate.authorize(headers, p)
    assert (await refused(world, headers, p)).reason == "payment_replayed"      # even before capture
    await world.gate.capture(auth.payment_id, TOPUP)
    assert (await refused(world, headers, p)).reason == "payment_replayed"
    assert world.chain.balance(world.seller) == TOPUP


async def test_replayed_upto_payment_is_refused_even_after_release(world: World):
    p = price("upto", CEILING)
    headers = await world.sign(p)
    auth = await world.gate.authorize(headers, p)
    await world.gate.release(auth.payment_id)
    assert (await refused(world, headers, p)).reason == "payment_replayed"


async def test_upto_permit_shorter_than_the_call_is_refused(world: World):
    p = price("upto", CEILING, timeout=330)

    def short(required):
        required.accepts[0].max_timeout_seconds = 30
        return required

    real = decoded(world.gate.challenge(p)).accepts[0]
    headers = forge_accepted(await world.sign(p, mutate=short), real)
    assert (await refused(world, headers, p)).reason == "deadline_too_short"
    assert world.facilitator.verify_calls == 0


async def test_upto_without_permit2_allowance_needs_the_sponsored_permit(world: World):
    p = price("upto", CEILING)

    def no_extensions(required):
        required.extensions = None
        return required

    headers = await world.sign(p, mutate=no_extensions)
    assert (await refused(world, headers, p)).reason == "permit2_allowance_required"
    world.chain.permit2_approved.add(world.buyer.address.lower())
    assert (await world.gate.authorize(await world.sign(p, mutate=no_extensions), p)).authorized == CEILING


async def test_facilitator_outage_is_not_a_refusal(world: World):
    p = price("exact", TOPUP)
    headers = await world.sign(p)
    world.facilitator.verify_outage = True
    with pytest.raises(GateUnavailable):
        await world.gate.authorize(headers, p)
    world.facilitator.verify_outage = False
    assert (await world.gate.authorize(headers, p)).authorized == TOPUP    # nothing was consumed


async def test_gate_recovers_when_the_facilitator_comes_back(world: World):
    world.facilitator.supported_outage = True
    await world.start_gate()
    health = await world.gate.health()
    assert health["ok"] is False and health["schemes"] == []
    with pytest.raises(GateUnavailable):
        world.gate.challenge(price("exact", TOPUP))
    world.facilitator.supported_outage = False
    world.clock_offset[0] += 10
    assert (await world.gate.health())["ok"] is True


# --------------------------------------------------------------------- capture
async def test_exact_capture_settles_once(world: World):
    p = price("exact", TOPUP)
    auth = await world.gate.authorize(await world.sign(p), p)
    assert (auth.scheme, auth.payer, auth.authorized, auth.valid_until, auth.channel_id) == (
        "exact", world.buyer.address.lower(), TOPUP, None, None)
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, TOPUP - 1)
    assert e.value.retryable is False
    first = await world.gate.capture(auth.payment_id, TOPUP)
    second = await world.gate.capture(auth.payment_id, TOPUP)
    assert first == second
    assert first.amount == TOPUP and first.transaction == world.chain.transactions[0]
    assert first.network == NETWORK and "PAYMENT-RESPONSE" in first.response_headers
    assert len(world.facilitator.settle_calls) == 1
    assert world.chain.balance(world.seller) == TOPUP
    assert world.events.last("payment_settled")["data"]["transaction"] == first.transaction


async def test_upto_settles_the_rated_amount_not_the_ceiling(world: World):
    p = price("upto", CEILING)
    before = world.chain.balance(world.buyer.address)
    auth = await world.gate.authorize(await world.sign(p), p)
    assert auth.valid_until is not None
    with pytest.raises(CaptureFailed):
        await world.gate.capture(auth.payment_id, CEILING + 1)
    with pytest.raises(CaptureFailed):
        await world.gate.capture(auth.payment_id, -1)
    settlement = await world.gate.capture(auth.payment_id, 70_000)
    assert settlement.amount == 70_000 and settlement.transaction
    assert world.facilitator.settle_calls == [{"scheme": "upto", "amount": "70000", "type": None}]
    assert world.chain.balance(world.seller) == 70_000
    assert world.chain.balance(world.buyer.address) == before - 70_000
    # Asking again, even for a different amount, returns the first result.
    assert await world.gate.capture(auth.payment_id, 70_000) == settlement
    assert len(world.facilitator.settle_calls) == 1


async def test_upto_zero_settles_nothing(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    settlement = await world.gate.capture(auth.payment_id, 0)
    assert settlement.amount == 0 and settlement.transaction is None
    assert world.facilitator.settle_calls == [] and world.chain.balance(world.seller) == 0
    assert await world.gate.capture(auth.payment_id, 0) == settlement


async def test_upto_capture_after_the_deadline_fails_for_good(world: World):
    p = price("upto", CEILING, timeout=330)
    auth = await world.gate.authorize(await world.sign(p), p)
    world.clock_offset[0] = 330 - 10            # inside the safety margin before the deadline
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, 70_000)
    assert e.value.retryable is False and "expired" in e.value.reason
    assert world.facilitator.settle_calls == []
    with pytest.raises(CaptureFailed) as again:
        await world.gate.capture(auth.payment_id, 70_000)
    assert again.value.retryable is False


async def test_definite_settlement_failure_is_retryable_and_charges_once(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    funds = world.chain.usdc[world.buyer.address.lower()]
    world.chain.usdc[world.buyer.address.lower()] = 0
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, 70_000)
    assert e.value.retryable is True and e.value.reason == "insufficient_funds"
    world.chain.usdc[world.buyer.address.lower()] = funds
    world.reader.down = True                    # a definite failure needs no chain lookup
    assert (await world.gate.capture(auth.payment_id, 70_000)).amount == 70_000
    assert world.chain.balance(world.seller) == 70_000


@pytest.mark.parametrize("scheme,amount", [("exact", TOPUP), ("upto", 70_000)])
async def test_lost_answer_never_charges_twice(world: World, scheme: str, amount: int):
    p = price(scheme, TOPUP if scheme == "exact" else CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    world.facilitator.outage = "after"          # the money moves, the answer is lost
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, amount)
    assert e.value.retryable is True
    assert world.chain.balance(world.seller) == amount

    world.reader.down = True                    # cannot tell yet: do not guess, do not resend
    with pytest.raises(CaptureFailed) as unsure:
        await world.gate.capture(auth.payment_id, amount)
    assert unsure.value.retryable is True
    assert len(world.facilitator.settle_calls) == 1

    with pytest.raises(CaptureFailed) as other:
        await world.gate.capture(auth.payment_id, amount - 1 if scheme == "upto" else amount + 1)
    assert other.value.retryable is False

    world.reader.down = False
    settlement = await world.gate.capture(auth.payment_id, amount)
    assert settlement.amount == amount and settlement.transaction is None
    assert settlement.wire == {"settled": True, "recovered": True}
    assert len(world.facilitator.settle_calls) == 1
    assert world.chain.balance(world.seller) == amount
    assert await world.gate.capture(auth.payment_id, amount) == settlement


async def test_outage_before_settlement_is_retried_and_charges_once(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    world.facilitator.outage = "before"
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, 70_000)
    assert e.value.retryable is True and world.chain.balance(world.seller) == 0
    settlement = await world.gate.capture(auth.payment_id, 70_000)
    assert settlement.transaction and world.chain.balance(world.seller) == 70_000
    assert len(world.facilitator.settle_calls) == 1


# --------------------------------------------------------------------- restart
async def test_capped_call_is_captured_after_a_restart(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    await world.gate.stop()
    await world.start_gate()
    settlement = await world.gate.capture(auth.payment_id, 60_000)
    assert settlement.amount == 60_000 and world.chain.balance(world.seller) == 60_000
    await world.gate.stop()
    await world.start_gate()
    assert await world.gate.capture(auth.payment_id, 60_000) == settlement
    assert len(world.facilitator.settle_calls) == 1


async def test_restart_in_the_middle_of_a_capture_does_not_charge_twice(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    world.facilitator.outage = "after"
    with pytest.raises(CaptureFailed):
        await world.gate.capture(auth.payment_id, 60_000)
    await world.gate.stop()
    await world.start_gate()
    settlement = await world.gate.capture(auth.payment_id, 60_000)
    assert settlement.amount == 60_000 and settlement.wire["recovered"] is True
    assert world.chain.balance(world.seller) == 60_000
    assert len(world.facilitator.settle_calls) == 1


async def test_replay_is_still_refused_after_a_restart(world: World):
    p = price("exact", TOPUP)
    headers = await world.sign(p)
    auth = await world.gate.authorize(headers, p)
    await world.gate.capture(auth.payment_id, TOPUP)
    await world.gate.stop()
    await world.start_gate()
    assert (await refused(world, headers, p)).reason == "payment_replayed"


# --------------------------------------------------------------------- release
async def test_release_drops_the_authorization(world: World):
    p = price("upto", CEILING)
    auth = await world.gate.authorize(await world.sign(p), p)
    await world.gate.release(auth.payment_id)
    await world.gate.release(auth.payment_id)
    await world.gate.release("pay_unknown")
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture(auth.payment_id, 10_000)
    assert e.value.retryable is False
    assert world.facilitator.settle_calls == [] and world.events.kinds().count("payment_released") == 1


async def test_release_after_capture_changes_nothing(world: World):
    p = price("exact", TOPUP)
    auth = await world.gate.authorize(await world.sign(p), p)
    settlement = await world.gate.capture(auth.payment_id, TOPUP)
    await world.gate.release(auth.payment_id)
    assert await world.gate.capture(auth.payment_id, TOPUP) == settlement


async def test_capture_of_an_unknown_payment_fails(world: World):
    with pytest.raises(CaptureFailed) as e:
        await world.gate.capture("pay_unknown", 1)
    assert e.value.retryable is False


# ------------------------------------------------------------------- redaction
async def test_no_full_signature_or_key_reaches_the_timeline(world: World):
    for scheme, amount in (("exact", TOPUP), ("upto", CEILING), ("batch-settlement", 40_000)):
        p = price(scheme, amount, timeout=150, min_deposit=1_000_000)
        headers = await world.sign(p)
        auth = await world.gate.authorize(headers, p)
        await world.gate.capture(auth.payment_id, amount)
        await refused(world, headers, p)
        assert "…" in json.dumps(auth.wire, ensure_ascii=False)
    text = json.dumps(world.events.items, default=str)
    assert not re.search(r"0x[0-9a-fA-F]{128,}", text)       # a 65-byte signature
    assert world.authorizer_key.removeprefix("0x") not in text
    assert world.buyer.key.hex().removeprefix("0x") not in text
