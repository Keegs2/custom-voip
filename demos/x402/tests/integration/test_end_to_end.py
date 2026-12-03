"""The four pieces together, offline: the real service, the real payment gate
(over the fake facilitator and chain of the payment tests), the real simulated
call driver and the real agent, on real time.

What only this test covers: an open-ended call that is rated below the blocks
paid for, the credit that follows, the payer's next voucher after that credit
going through the whole stack, and a billing run that claims exactly the sum
of the rated call records.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from eth_account import Account

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "payments"))

from x402_fakes import NETWORK, FakeChain, FakeChainReader, FakeFacilitator, FakeRpcSigner  # noqa: E402

from x402agent.agent import Agent  # noqa: E402
from x402demo.app import build_app  # noqa: E402
from x402demo.calls import build_driver  # noqa: E402
from x402demo.clock import SystemClock  # noqa: E402
from x402demo.payments.gate import X402Gate  # noqa: E402
from x402demo.settings import AgentSettings, Settings  # noqa: E402

ADMIN_TOKEN = "integration-admin-token-0123456789"
ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
SERVICE_URL = "http://service.test"
TO = "+16175550123"
# rates.json: 6-second increments, $0.06 a minute, $0.01 to connect.
INCREMENT = 6_000
CONNECT = 10_000


class Relay:
    """The gate is built before the service's timeline exists."""

    def __init__(self) -> None:
        self.target: Any = None

    def emit(self, *args: Any, **kwargs: Any) -> None:
        self.target.emit(*args, **kwargs)


class Stack:
    def __init__(self, tmp: Path):
        self.chain = FakeChain()
        self.buyer = Account.create()
        self.seller = Account.create().address
        self.chain.fund(self.buyer.address, 20_000_000)
        self.facilitator = FakeFacilitator(self.chain)
        settings = Settings.from_env({
            "X402_PAY_TO": self.seller,
            "X402_ADMIN_TOKEN": ADMIN_TOKEN,
            "X402_DATA_DIR": str(tmp / "data"),
            "X402_RECEIVER_AUTHORIZER_KEY": Account.create().key.hex(),
            "X402_PUBLIC_URL": SERVICE_URL,
            "X402_BILLING_RUN_SECONDS": "0",
            "X402_OPEN_INITIAL_SECONDS": "12",
            "X402_OPEN_EXTEND_SECONDS": "6",
        })
        relay = Relay()
        gate = X402Gate(settings, relay, facilitator=self.facilitator, chain=FakeChainReader(self.chain))
        self.app = build_app(settings, gate=gate, driver_factory=build_driver, clock=SystemClock())
        relay.target = self.app.state.runtime.timeline
        transport = httpx.ASGITransport(app=self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url=SERVICE_URL)
        self.agent = Agent(
            AgentSettings(
                private_key=self.buyer.key.hex(), service_url=SERVICE_URL, admin_token=ADMIN_TOKEN,
                network=NETWORK, rpc_url="http://rpc.invalid", max_deposit=2_000_000,
                max_payment=10_000_000, port=8403, data_dir=tmp / "agent",
            ),
            signer=FakeRpcSigner(self.buyer, self.chain), transport=transport,
            balance_reader=self.chain.balance, extend_lead_seconds=2.0, poll_seconds=0.05,
            settle_wait_seconds=10.0,
        )

    async def admin(self, method: str, path: str) -> Any:
        response = await self.http.request(method, path, headers=ADMIN)
        assert response.status_code in (200, 201), response.text
        return response.json()

    async def call_when(self, call_id: str, done) -> dict[str, Any]:
        """The call record once ``done`` holds: the credit lands just after
        the rating the agent waits for."""
        for _ in range(100):
            call = await self.admin("GET", f"/v1/admin/calls/{call_id}")
            if done(call):
                return call
            await asyncio.sleep(0.05)
        raise AssertionError(f"{call_id} never reached the expected state: {call}")

    async def kinds(self) -> list[str]:
        events = (await self.admin("GET", "/v1/admin/events?after=0&limit=500"))["events"]
        return [e["kind"] for e in events]


@pytest.fixture
async def stack(tmp_path: Path):
    s = Stack(tmp_path)
    lifespan = s.app.router.lifespan_context(s.app)
    await lifespan.__aenter__()
    try:
        yield s
    finally:
        await s.agent.close()
        await s.http.aclose()
        await lifespan.__aexit__(None, None, None)


async def test_topup_settles_the_exact_price_and_credits_the_payer(stack: Stack):
    result = await stack.agent.topup(amount_usd="1")
    assert stack.chain.balance(stack.seller) == 1_000_000
    account = (await stack.http.get(f"/v1/accounts/{stack.buyer.address}")).json()
    assert account["balance_atomic"] == "1000000"
    assert result["settlement"]["transaction"] == account["entries"][0]["transaction"]


async def test_capped_call_settles_only_the_rated_record(stack: Stack):
    result = await stack.agent.capped_call(to=TO, max_seconds=60, talk_seconds=0.5,
                                           sim={"outcome": "answer", "ring_seconds": 0.1})
    call = result["call"]
    assert call["scheme"] == "upto" and call["settlement"]["status"] == "settled"
    assert int(call["authorized_atomic"]) == CONNECT + 10 * INCREMENT
    assert int(call["rated_atomic"]) == CONNECT + INCREMENT          # one started increment
    assert stack.chain.balance(stack.seller) == CONNECT + INCREMENT
    assert call["settlement"]["transaction"]


async def test_unanswered_calls_cost_nothing_in_either_mode(stack: Stack):
    sim = {"outcome": "no_answer", "ring_seconds": 0.1}
    capped = await stack.agent.capped_call(to=TO, max_seconds=30, talk_seconds=1, sim=sim)
    opened = await stack.agent.open_call(to=TO, talk_seconds=1, sim=sim)
    assert capped["call"]["settlement"]["status"] == "not_required"
    assert opened["answered"] is False
    assert stack.chain.balance(stack.seller) == 0
    assert await stack.admin("GET", "/v1/admin/channels") == []


async def test_open_calls_are_rated_credited_and_billed_in_one_batch(stack: Stack):
    sim = {"outcome": "answer", "ring_seconds": 0.1}
    block = CONNECT + 2 * INCREMENT                                   # 12 seconds paid up front

    # Call 1 ends inside the first increment: one of the two increments paid
    # for is credited back.
    first = (await stack.agent.open_call(to=TO, talk_seconds=0.5, sim=sim))["call"]
    first = await stack.call_when(first["id"], lambda c: c["credited_atomic"] != "0")
    assert first["scheme"] == "batch-settlement"
    assert int(first["charged_atomic"]) == block
    assert int(first["rated_atomic"]) == CONNECT + INCREMENT
    assert int(first["credited_atomic"]) == INCREMENT
    assert first["settlement"]["status"] == "pending"

    # Call 2 on the same channel: the payer's next voucher comes after a
    # credit lowered the charged total, and must still be accepted.
    second = (await stack.agent.open_call(to=TO, talk_seconds=0.5, sim=sim))["call"]
    second = await stack.call_when(second["id"], lambda c: c["credited_atomic"] != "0")
    assert second["channel_id"] == first["channel_id"]
    assert int(second["rated_atomic"]) == CONNECT + INCREMENT

    rated = int(first["rated_atomic"]) + int(second["rated_atomic"])
    (channel,) = await stack.admin("GET", "/v1/admin/channels")
    assert int(channel["charged_atomic"]) == rated and int(channel["claimed_atomic"]) == 0
    assert stack.chain.balance(stack.seller) == 0                     # nothing claimed yet

    # The billing run claims both calls in one batch: exactly the rated total.
    run = await stack.admin("POST", "/v1/admin/billing-runs")
    assert run["error"] is None and int(run["total_atomic"]) == rated
    assert sorted(run["claims"][0]["call_ids"]) == sorted([first["id"], second["id"]])
    assert stack.chain.balance(stack.seller) == rated
    for call_id in (first["id"], second["id"]):
        settled = await stack.admin("GET", f"/v1/admin/calls/{call_id}")
        assert settled["settlement"]["status"] == "settled"
        assert settled["settlement"]["billing_run_id"] == run["id"]

    # Closing the channel returns everything that was not billed.
    before = stack.chain.balance(stack.buyer.address)
    await stack.agent.close_channel()
    assert stack.chain.balance(stack.buyer.address) > before
    assert stack.chain.balance(stack.buyer.address) + rated == 20_000_000

    kinds = await stack.kinds()
    for kind in ("challenge_issued", "payment_verified", "channel_deposit", "channel_charged",
                 "channel_credited", "call_answered", "cdr_rated", "billing_run", "channel_closed",
                 "agent_signed"):
        assert kind in kinds, kind


async def test_an_open_call_that_stops_paying_is_cut_and_billed_what_was_paid(stack: Stack):
    result = await stack.agent.open_call(to=TO, talk_seconds=60, stop_paying_after=0,
                                         sim={"outcome": "answer", "ring_seconds": 0.1})
    call = result["call"]
    assert call["hangup_cause"] == "payment_lapsed"
    assert 12 <= call["billsec"] <= 17                                # 12 s paid + 3 s grace
    assert int(call["rated_atomic"]) == CONNECT + 2 * INCREMENT       # never more than was paid
    assert int(call["credited_atomic"]) == 0
