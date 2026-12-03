"""Test support: the real gate over the fake facilitator, behind a stub of
the service's HTTP API, and agents wired to it."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
from eth_account import Account

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "payments"))

from stub_service import ADMIN_TOKEN, StubService  # noqa: E402
from x402_fakes import NETWORK, FakeChain, FakeChainReader, FakeFacilitator, FakeRpcSigner  # noqa: E402

from x402agent.agent import Agent  # noqa: E402
from x402demo.payments.gate import X402Gate  # noqa: E402
from x402demo.settings import AgentSettings, Settings  # noqa: E402


class Demo:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.chain = FakeChain()
        self.facilitator = FakeFacilitator(self.chain)
        self.buyer = Account.create()
        self.seller = Account.create().address
        self.chain.fund(self.buyer.address, 20_000_000)
        self.gate_events: list[dict[str, Any]] = []
        settings = Settings.from_env({
            "X402_PAY_TO": self.seller, "X402_ADMIN_TOKEN": ADMIN_TOKEN,
            "X402_DATA_DIR": str(tmp / "data"),
            "X402_RECEIVER_AUTHORIZER_KEY": Account.create().key.hex(),
            "X402_PUBLIC_URL": "http://service.test",
        })
        self.gate = X402Gate(settings, self, facilitator=self.facilitator,
                             chain=FakeChainReader(self.chain))
        self.service = StubService(self.gate)
        self.agents: list[Agent] = []

    def emit(self, actor, kind, summary, *, call_id=None, payer=None, data=None) -> None:
        self.gate_events.append({"kind": kind, "data": dict(data or {})})

    def agent(self, *, max_payment: int = 10_000_000, max_deposit: int = 2_000_000,
              name: str = "agent", balance: int | None = 123_000_000, handler=None) -> Agent:
        settings = AgentSettings(
            private_key=self.buyer.key.hex(), service_url="http://service.test",
            admin_token=ADMIN_TOKEN, network=NETWORK, rpc_url="http://rpc.invalid",
            max_deposit=max_deposit, max_payment=max_payment, port=8403,
            data_dir=self.tmp / name,
        )
        agent = Agent(
            settings, signer=FakeRpcSigner(self.buyer, self.chain),
            transport=httpx.MockTransport(handler or self.service.handle),
            balance_reader=lambda _address: balance,
            extend_lead_seconds=0.5, poll_seconds=0.03, settle_wait_seconds=5.0,
        )
        self.agents.append(agent)
        return agent
