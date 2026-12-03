"""Fixtures for the payment tests. Every key is generated in memory for the
test and thrown away."""
from __future__ import annotations

from pathlib import Path

import pytest
from eth_account import Account
from pay_support import Events, World
from x402_fakes import FakeChain, FakeChainReader, FakeFacilitator


@pytest.fixture
async def world(tmp_path: Path):
    chain = FakeChain()
    buyer = Account.create()
    chain.fund(buyer.address, 50_000_000)
    w = World(
        tmp=tmp_path, chain=chain, facilitator=FakeFacilitator(chain), reader=FakeChainReader(chain),
        events=Events(), seller=Account.create().address, buyer=buyer,
        authorizer_key=Account.create().key.hex(),
    )
    await w.start_gate()
    w.new_wallet()
    yield w
    await w.gate.stop()
