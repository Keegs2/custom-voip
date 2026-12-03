"""The service under test, wired to the fakes, and the steps the tests repeat."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
from svc_fakes import ADMIN_TOKEN, NUMBER, FakeClock, FakeGate, ScriptedDriver, payment

from x402demo.runtime import Runtime

ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
CAPPED_120 = 130_000        # connect fee + 20 increments
OPEN_FIRST = 40_000         # connect fee + the first 30 seconds
BLOCK_30 = 30_000


@dataclass
class Harness:
    client: httpx.AsyncClient
    rt: Runtime
    gate: FakeGate
    driver: ScriptedDriver
    clock: FakeClock
    lifespan: Any
    down: bool = field(default=False)

    async def eventually(self, condition: Callable[[], Any], timeout: float = 5.0) -> None:
        """Wait (real time, briefly) for background work to reach a state."""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            result = condition()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("the expected state was not reached")
            await asyncio.sleep(0.005)

    async def call_row(self, call_id: str) -> dict[str, Any]:
        row = await self.rt.calls.find(call_id)
        assert row is not None
        return row

    async def admin_call(self, call_id: str) -> dict[str, Any]:
        response = await self.client.get(f"/v1/admin/calls/{call_id}", headers=ADMIN)
        assert response.status_code == 200
        return response.json()

    async def settled(self, call_id: str, status: str) -> dict[str, Any]:
        async def reached() -> bool:
            return (await self.call_row(call_id))["settlement_status"] == status

        await self.eventually(reached)
        await self.rt.calls.drain()
        return await self.admin_call(call_id)

    async def kinds(self) -> list[str]:
        page = await self.client.get("/v1/admin/events?limit=500", headers=ADMIN)
        return [e["kind"] for e in page.json()["events"]]

    async def place_capped(self, max_seconds: int = 120, amount: int = CAPPED_120, **extra: Any) -> httpx.Response:
        return await self.client.post(
            "/v1/calls",
            json={"to": NUMBER, "mode": "capped", "max_seconds": max_seconds, **extra},
            headers=payment(amount),
        )

    async def answered_capped(self, max_seconds: int = 120, amount: int = CAPPED_120) -> tuple[str, dict[str, str]]:
        response = await self.place_capped(max_seconds, amount)
        assert response.status_code == 202, response.text
        call_id = response.json()["call"]["id"]
        await self.answer(call_id)
        return call_id, {"Authorization": f"Bearer {response.json()['control_token']}"}

    async def answer(self, call_id: str) -> None:
        await self.driver.answer(call_id)

        async def active() -> bool:
            return (await self.call_row(call_id))["state"] == "active"

        await self.eventually(active)

    def start_open(self, channel: str = "chan-1", **headers_extra: Any) -> "asyncio.Task[httpx.Response]":
        """An open call's POST waits for the answer, so it runs as a task."""
        return asyncio.ensure_future(
            self.client.post(
                "/v1/calls",
                json={"to": NUMBER, "mode": "open"},
                headers=payment(OPEN_FIRST, channel=channel, **headers_extra),
            )
        )

    async def ringing(self, count: int = 1) -> str:
        await self.eventually(lambda: len(self.driver.requests) >= count)
        return self.driver.last_call_id

    async def answered_open(self, channel: str = "chan-1") -> tuple[str, dict[str, str]]:
        before = len(self.driver.requests)
        pending = self.start_open(channel)
        call_id = await self.ringing(before + 1)
        await self.driver.answer(call_id)
        response = await pending
        assert response.status_code == 201, response.text
        return call_id, {"Authorization": f"Bearer {response.json()['control_token']}"}

    async def crash(self) -> None:
        """Stop the process without any of the orderly shutdown."""
        self.down = True
        self.rt.calls.stop()
        await self.rt.billing.stop()
        await self.rt.timeline.flush()
        await self.rt.store.close()

    async def shutdown(self) -> None:
        self.down = True
        await self.lifespan.__aexit__(None, None, None)


Builder = Callable[..., Awaitable[Harness]]
