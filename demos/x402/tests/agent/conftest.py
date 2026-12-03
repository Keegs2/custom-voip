"""Fixtures for the agent tests. Keys are generated in memory per test."""
from __future__ import annotations

from pathlib import Path

import pytest
from agent_support import Demo


@pytest.fixture
async def demo(tmp_path: Path):
    d = Demo(tmp_path)
    await d.gate.start()
    yield d
    for agent in d.agents:
        await agent.close()
    await d.gate.stop()
