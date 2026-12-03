"""Fixtures of the service tests: the app wired to the fakes, in-process."""
from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest
from svc_fakes import FakeClock, FakeGate, ScriptedDriver, make_settings
from svc_harness import Builder, Harness

from x402demo.app import build_app


@pytest.fixture
async def build(tmp_path: Path) -> AsyncIterator[Builder]:
    """Builds services over one data directory, clock and gate, so that a
    second build is a restart of the first."""
    clock = FakeClock()
    gate = FakeGate(clock)

    async def make(*, agent_transport: Any = None, **settings: Any) -> Harness:
        drivers: list[ScriptedDriver] = []

        def driver_factory(s: Any, events: Any, listener: Any) -> ScriptedDriver:
            drivers.append(ScriptedDriver(s, events, listener, clock))
            return drivers[0]

        app = build_app(
            make_settings(tmp_path / "data", **settings),
            gate=gate,
            driver_factory=driver_factory,
            clock=clock,
            agent_transport=agent_transport,
        )
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://service.test")
        harness = Harness(client, app.state.runtime, gate, drivers[0], clock, lifespan)
        harnesses.append(harness)
        return harness

    harnesses: list[Harness] = []
    try:
        yield make
    finally:
        for harness in reversed(harnesses):
            await harness.client.aclose()
            if not harness.down:
                await harness.shutdown()


@pytest.fixture
async def svc(build: Builder) -> Harness:
    return await build()
