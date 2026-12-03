"""The agent's four scenarios against the stub service (real gate, fake
facilitator), its spending limits, and what it writes to the timeline."""
from __future__ import annotations

import json
import re

import httpx
import pytest
from agent_support import Demo
from stub_service import BLOCK, CONNECT_FEE, MIN_DEPOSIT

from x402agent.agent import AgentError
from x402agent.wallet import SpendingLimitExceeded

TO = "+16175550123"
FIRST = CONNECT_FEE + BLOCK


def kinds(demo: Demo) -> list[str]:
    return [e["kind"] for e in demo.service.events]


async def test_topup_pays_the_exact_price(demo: Demo):
    result = await demo.agent().topup(amount_usd="1")
    assert result["account"] == demo.buyer.address.lower()
    assert result["settlement"]["transaction"] == demo.chain.transactions[0]
    assert demo.chain.balance(demo.seller) == 1_000_000
    assert kinds(demo) == ["agent_request", "agent_challenge", "agent_signed"]
    challenge = demo.service.events[1]
    assert challenge["data"]["scheme"] == "exact" and challenge["data"]["amount"] == "1000000"
    assert challenge["payer"] == demo.buyer.address.lower()


async def test_capped_call_settles_what_was_used_once(demo: Demo):
    result = await demo.agent().capped_call(to=TO, max_seconds=6, talk_seconds=0.3)
    call = result["call"]
    assert result["answered"] is True and call["hangup_cause"] == "caller_hangup"
    assert call["settlement"]["status"] == "settled"
    rated = int(call["rated_atomic"])
    assert CONNECT_FEE < rated < CONNECT_FEE + 12 * 15_000        # well under the 6-second ceiling
    assert demo.chain.balance(demo.seller) == rated
    assert [c["scheme"] for c in demo.facilitator.settle_calls] == ["upto"]
    assert all(e.get("call_id") == call["id"] for e in demo.service.events[3:])


async def test_capped_call_is_cut_at_the_maximum_and_never_costs_more(demo: Demo):
    result = await demo.agent().capped_call(to=TO, max_seconds=1, talk_seconds=30)
    call = result["call"]
    assert call["hangup_cause"] == "max_duration"
    ceiling = CONNECT_FEE + 2 * 15_000                              # one second at two units a second
    assert int(call["rated_atomic"]) == ceiling
    assert demo.chain.balance(demo.seller) == ceiling


async def test_unanswered_capped_call_costs_nothing(demo: Demo):
    result = await demo.agent().capped_call(to=TO, max_seconds=6, talk_seconds=1,
                                            sim={"outcome": "no_answer"})
    assert result["answered"] is False
    assert result["call"]["settlement"]["status"] == "not_required"
    assert demo.chain.balance(demo.seller) == 0 and demo.facilitator.settle_calls == []


async def test_open_call_buys_blocks_and_is_billed_at_the_rated_amount(demo: Demo):
    agent = demo.agent()
    first = await agent.open_call(to=TO, talk_seconds=2.4)
    call = first["call"]
    assert first["answered"] is True and first["blocks_bought"] == 3
    assert call["hangup_cause"] == "caller_hangup" and call["settlement"]["status"] == "pending"
    charged, rated, credited = (int(call[k]) for k in ("charged_atomic", "rated_atomic", "credited_atomic"))
    assert charged == FIRST + 2 * BLOCK and rated < charged and credited == charged - rated
    assert demo.chain.channel(call["channel_id"]).balance == MIN_DEPOSIT
    assert demo.chain.balance(demo.seller) == 0                    # nothing is claimed per block

    # A second call: the credit moved the service's total, the agent resyncs.
    second = await agent.open_call(to=TO, talk_seconds=0.4)
    assert second["blocks_bought"] == 1
    total = rated + int(second["call"]["rated_atomic"])
    run = await demo.gate.run_billing()
    assert run.error is None and run.total == total
    assert demo.chain.channel(call["channel_id"]).claimed == total
    assert demo.chain.balance(demo.seller) == total

    status = await agent.status()
    assert status["channel"]["channel_id"] == call["channel_id"]
    assert status["channel"]["deposit_atomic"] == str(MIN_DEPOSIT)
    # The wallet's own total follows the blocks it bought on the resynced base.
    assert int(status["channel"]["charged_atomic"]) == rated + FIRST


async def test_open_call_that_stops_paying_is_cut_by_the_service(demo: Demo):
    result = await demo.agent().open_call(to=TO, talk_seconds=30, stop_paying_after=1)
    assert result["blocks_bought"] == 2
    assert result["call"]["hangup_cause"] == "payment_lapsed"
    assert int(result["call"]["rated_atomic"]) <= int(result["call"]["charged_atomic"])


async def test_unanswered_open_call_deposits_nothing(demo: Demo):
    result = await demo.agent().open_call(to=TO, talk_seconds=5, sim={"outcome": "busy"})
    assert (result["answered"], result["blocks_bought"], result["hangup_cause"]) == (False, 0, "busy")
    assert demo.chain.channels == {} or all(c.balance == 0 for c in demo.chain.channels.values())
    assert demo.chain.balance(demo.buyer.address) == 20_000_000


async def test_close_channel_returns_the_unspent_deposit(demo: Demo):
    agent = demo.agent()
    call = (await agent.open_call(to=TO, talk_seconds=0.4))["call"]
    rated = int(call["rated_atomic"])
    result = await agent.close_channel()
    assert result["channel_id"] == call["channel_id"]
    assert int(result["refunded_atomic"]) == MIN_DEPOSIT - rated and result["transaction"]
    assert demo.chain.balance(demo.buyer.address) == 20_000_000 - rated
    assert (await agent.status())["channel"] is None
    assert (await demo.gate.run_billing()).total == rated


async def test_close_channel_while_a_call_is_live_is_reported(demo: Demo):
    agent = demo.agent()
    call = (await agent.open_call(to=TO, talk_seconds=0.4))["call"]
    demo.service.calls["live"] = {"state": "active", "mode": "capped", "channel_id": call["channel_id"],
                                  "answered_at": demo.service.calls[call["id"]]["answered_at"],
                                  "max_seconds": 3600}
    with pytest.raises(AgentError, match="channel_busy"):
        await agent.close_channel()
    assert demo.chain.channel(call["channel_id"]).balance == MIN_DEPOSIT


# ---------------------------------------------------------------------- limits
async def test_agent_refuses_a_payment_above_its_limit(demo: Demo):
    agent = demo.agent(max_payment=999_999)
    with pytest.raises(SpendingLimitExceeded, match="limit of \\$0.999999"):
        await agent.topup(amount_usd="1")
    assert "agent_signed" not in kinds(demo) and demo.facilitator.verify_calls == 0
    assert demo.chain.balance(demo.seller) == 0
    assert "refused to pay" in demo.service.events[-1]["summary"]
    assert (await demo.agent(max_payment=1_000_000, name="exactly").topup(amount_usd="1"))["account"]


async def test_agent_refuses_a_deposit_above_its_limit(demo: Demo):
    with pytest.raises(SpendingLimitExceeded, match="more than \\$0.039999 in the channel"):
        await demo.agent(max_deposit=FIRST - 1).open_call(to=TO, talk_seconds=1)
    assert demo.chain.balance(demo.buyer.address) == 20_000_000 and demo.facilitator.verify_calls == 0


async def test_agent_deposits_no_more_than_its_limit_and_never_tops_up_past_it(demo: Demo):
    agent = demo.agent(max_deposit=FIRST + BLOCK, name="small")
    with pytest.raises(SpendingLimitExceeded):
        await agent.open_call(to=TO, talk_seconds=30)             # the third block needs a top-up
    (channel,) = demo.chain.channels.values()
    assert channel.balance == FIRST + BLOCK                       # less than the service suggested
    assert demo.chain.balance(demo.buyer.address) == 20_000_000 - FIRST - BLOCK


async def test_agent_refuses_to_pay_in_another_asset(demo: Demo):
    agent = demo.agent()
    real_challenge = demo.gate.challenge

    def other_token(price, *, error=None):
        from x402.http.utils import decode_payment_required_header, encode_payment_required_header
        from x402demo.contracts import Challenge

        required = decode_payment_required_header(real_challenge(price).headers["PAYMENT-REQUIRED"])
        required.accepts[0].asset = "0x" + "11" * 20
        return Challenge(headers={"PAYMENT-REQUIRED": encode_payment_required_header(required)}, body={})

    demo.gate.challenge = other_token
    with pytest.raises(SpendingLimitExceeded, match="other than test USDC"):
        await agent.topup(amount_usd="1")
    assert "agent_signed" not in kinds(demo)


# -------------------------------------------------------------------- timeline
async def test_agent_events_never_carry_a_key_or_a_full_signature(demo: Demo):
    agent = demo.agent()
    await agent.topup(amount_usd="1")
    await agent.capped_call(to=TO, max_seconds=6, talk_seconds=0.1)
    await agent.open_call(to=TO, talk_seconds=0.4)
    text = json.dumps(demo.service.events, ensure_ascii=False)
    assert {"agent_request", "agent_challenge", "agent_signed"} <= set(kinds(demo))
    assert "…" in text
    assert not re.search(r"0x[0-9a-fA-F]{128,}", text)
    assert demo.buyer.key.hex().removeprefix("0x") not in text


async def test_a_service_that_is_down_is_a_clear_failure(demo: Demo):
    async def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(AgentError, match="could not be reached"):
        await demo.agent(handler=down).topup(amount_usd="1")
