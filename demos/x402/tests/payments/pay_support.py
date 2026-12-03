"""Test support: a seller gate over the fake facilitator and a buyer wallet
built exactly as the agent builds it."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from x402.http.clients.httpx import x402AsyncTransport
from x402_fakes import NETWORK, FakeChain, FakeChainReader, FakeFacilitator, FakeRpcSigner

from x402agent.wallet import Wallet, build_wallet
from x402demo.contracts import PaymentRequired, Price
from x402demo.payments.gate import X402Gate
from x402demo.settings import Settings

RESOURCE = "http://localhost:8402/v1/calls"


class Events:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def emit(self, actor, kind, summary, *, call_id=None, payer=None, data=None) -> None:
        self.items.append({"actor": actor, "kind": kind, "summary": summary, "payer": payer,
                           "data": dict(data or {})})

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.items]

    def last(self, kind: str) -> dict[str, Any]:
        return next(e for e in reversed(self.items) if e["kind"] == kind)


@dataclass
class World:
    tmp: Path
    chain: FakeChain
    facilitator: FakeFacilitator
    reader: FakeChainReader
    events: Events
    seller: str
    buyer: Any
    authorizer_key: str | None
    clock_offset: list[float] = field(default_factory=lambda: [0.0])
    gate: X402Gate | None = None
    wallet: Wallet | None = None
    agent_events: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)

    def settings(self) -> Settings:
        env = {
            "X402_PAY_TO": self.seller,
            "X402_ADMIN_TOKEN": "test-admin-token-0123456789abcdef",
            "X402_DATA_DIR": str(self.tmp / "data"),
        }
        if self.authorizer_key:
            env["X402_RECEIVER_AUTHORIZER_KEY"] = self.authorizer_key
        return Settings.from_env(env)

    async def start_gate(self) -> X402Gate:
        """A fresh gate over the same data directory: a restart."""
        self.gate = X402Gate(
            self.settings(), self.events, facilitator=self.facilitator, chain=self.reader,
            clock=lambda: time.time() + self.clock_offset[0],
        )
        await self.gate.start()
        return self.gate

    def new_wallet(self, *, max_payment: int = 10_000_000, max_deposit: int = 2_000_000,
                   name: str = "wallet") -> Wallet:
        async def emit(kind: str, summary: str, data: dict[str, Any]) -> None:
            self.agent_events.append((kind, summary, data))

        self.wallet = build_wallet(
            FakeRpcSigner(self.buyer, self.chain), network=NETWORK, max_payment=max_payment,
            max_deposit=max_deposit, data_dir=self.tmp / name, emit=emit,
        )
        return self.wallet

    async def sign(self, price: Price, *, mutate=None) -> dict[str, str]:
        """What a payer sends for ``price``: ask, get the 402, sign it."""
        from x402.http.utils import decode_payment_required_header, encode_payment_signature_header

        required = decode_payment_required_header(
            self.gate.challenge(price).headers["PAYMENT-REQUIRED"]
        )
        if mutate is not None:
            required = mutate(required)
        payload = await self.wallet.client.create_payment_payload(required)
        return {"PAYMENT-SIGNATURE": encode_payment_signature_header(payload)}

    def http(self, price_for) -> httpx.AsyncClient:
        """An HTTP client paying through the SDK's own transport, against a
        one-route service: authorize, then capture the full price."""
        gate = self.gate

        async def route(request: httpx.Request) -> httpx.Response:
            price = price_for(request)
            try:
                auth = await gate.authorize(request.headers, price)
            except PaymentRequired as e:
                return httpx.Response(402, headers=e.challenge.headers, json=e.challenge.body)
            settlement = await gate.capture(auth.payment_id, price.amount)
            return httpx.Response(200, headers=settlement.response_headers,
                                  json={"payment_id": auth.payment_id})

        return httpx.AsyncClient(
            transport=x402AsyncTransport(self.wallet.client, httpx.MockTransport(route))
        )


def price(scheme: str, amount: int, *, timeout: int = 330, min_deposit: int | None = None,
          resource: str = RESOURCE) -> Price:
    return Price(scheme=scheme, amount=amount, resource=resource,
                 description="A test call.", max_timeout_seconds=timeout, min_deposit=min_deposit)
