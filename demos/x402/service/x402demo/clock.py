"""Time as the service sees it. Call timers go through a ``Clock`` so that the
tests can drive them without waiting for real call lengths."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Callable, Protocol


class TimerHandle(Protocol):
    def cancel(self) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        return asyncio.get_running_loop().call_later(max(delay, 0.0), callback)


async def sleep(clock: Clock, delay: float) -> None:
    done = asyncio.get_running_loop().create_future()
    handle = clock.call_later(delay, lambda: done.done() or done.set_result(None))
    try:
        await done
    finally:
        handle.cancel()


async def wait_event(clock: Clock, event: asyncio.Event, timeout: float) -> bool:
    """Wait for ``event`` for at most ``timeout`` clock seconds. True when set."""
    if event.is_set():
        return True
    expired = asyncio.get_running_loop().create_future()
    handle = clock.call_later(timeout, lambda: expired.done() or expired.set_result(None))
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({waiter, expired}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        handle.cancel()
        waiter.cancel()
        expired.cancel()
    return event.is_set()


def to_wire(moment: datetime) -> str:
    """ISO 8601 UTC with ``Z``; also the format the store keeps."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def from_wire(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
