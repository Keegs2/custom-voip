"""A call that happens only in this process, in real elapsed time."""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..contracts import (
    HANGUP_CAUSES,
    CallEnded,
    CallListener,
    CallRequest,
    HangupBy,
    OriginateFailed,
    SimOptions,
)
from .destinations import canonical_nanp
from .dispatch import ListenerQueue

#: A timer never fires exactly on time. A hang-up armed for N seconds after
#: the answer lands a few milliseconds late; without this slack a 120-second
#: call would bill 121. Only the simulated clock needs it: a real switch
#: reports its own measured time.
TIMER_SLACK_SECONDS = 0.05

_OUTCOMES = ("answer", "no_answer", "busy", "failed")
_MAX_SIM_SECONDS = 3600.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Call:
    request: CallRequest
    options: SimOptions
    started_at: datetime
    task: asyncio.Task[None] | None = None
    answered_at: datetime | None = None
    answered_clock: float | None = None
    done: bool = False


class SimulatedDriver:
    name = "simulated"

    def __init__(self, listener: CallListener) -> None:
        self._listener = listener
        self._queue: ListenerQueue | None = None
        self._calls: dict[str, _Call] = {}

    async def start(self) -> None:
        if self._queue is None:
            self._queue = ListenerQueue(self._listener)
            self._queue.start()

    async def stop(self) -> None:
        if self._queue is None:
            return
        for call in list(self._calls.values()):
            self._finish(call, "service_restart", "service")
        queue, self._queue = self._queue, None
        await queue.close()

    async def health(self) -> dict[str, Any]:
        started = self._queue is not None
        return {
            "ok": started,
            "driver": self.name,
            "detail": f"simulated calls, {len(self._calls)} in progress" if started else "not started",
        }

    def validate_destination(self, to: str, sim: SimOptions | None) -> str:
        return canonical_nanp(to)

    async def originate(self, request: CallRequest) -> None:
        if self._queue is None:
            raise OriginateFailed("the simulated driver is not started")
        if request.call_id in self._calls:
            raise OriginateFailed("this call is already in progress")
        options = request.sim or SimOptions()
        _check_options(options, request.ring_timeout_seconds)
        limit = request.max_seconds
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
            raise OriginateFailed("the paid maximum must be a whole number of seconds")

        call = _Call(request=request, options=options, started_at=_utcnow())
        self._calls[request.call_id] = call
        call.task = asyncio.get_running_loop().create_task(self._run(call), name=f"x402-sim-{request.call_id}")

    async def hangup(self, call_id: str, cause: str) -> None:
        if cause not in HANGUP_CAUSES:
            raise ValueError(f"unknown hang-up cause {cause!r}")
        call = self._calls.get(call_id)
        if call is not None:
            self._finish(call, cause, "caller" if cause == "caller_hangup" else "service")

    async def _run(self, call: _Call) -> None:
        options = call.options
        ring_timeout = float(call.request.ring_timeout_seconds)
        await asyncio.sleep(min(options.ring_seconds, ring_timeout))
        if call.done:
            return
        if options.outcome == "busy":
            self._finish(call, "busy", "callee")
            return
        if options.outcome == "failed":
            self._finish(call, "failed", "switch")
            return
        if options.outcome == "no_answer" or options.ring_seconds > ring_timeout:
            self._finish(call, "no_answer", "switch")
            return

        assert self._queue is not None
        call.answered_at = _utcnow()
        call.answered_clock = asyncio.get_running_loop().time()
        self._queue.answered(call.request.call_id, call.answered_at)
        # Both of these times are part of the scenario, so the call is billed
        # as written, not as the timer happened to fire.
        remote, limit = options.remote_hangup_after, call.request.max_seconds
        if remote is not None and (limit is None or remote < limit):
            await asyncio.sleep(remote)
            if not call.done:
                self._finish(call, "callee_hangup", "callee", billsec=max(1, math.ceil(remote)))
        elif limit is not None:
            # A capped call ends at what was paid for, whether or not the
            # service's own timer hangs up as well.
            await asyncio.sleep(limit)
            if not call.done:
                self._finish(call, "max_duration", "service", billsec=limit)

    def _finish(self, call: _Call, cause: str, by: HangupBy, *, billsec: int | None = None) -> None:
        if call.done or self._queue is None:
            return
        call.done = True
        del self._calls[call.request.call_id]
        if call.task is not None and call.task is not asyncio.current_task():
            call.task.cancel()

        answered = call.answered_clock is not None
        if not answered:
            billsec = 0
        elif billsec is None:
            elapsed = asyncio.get_running_loop().time() - call.answered_clock  # type: ignore[operator]
            billsec = max(1, math.ceil(elapsed - TIMER_SLACK_SECONDS))
        ended = CallEnded(
            call_id=call.request.call_id,
            answered=answered,
            started_at=call.started_at,
            answered_at=call.answered_at,
            ended_at=_utcnow(),
            billsec=billsec,
            hangup_cause=cause,
            hangup_by=by,
            switch_uuid=None,
            detail={"simulated": True, "billsec_source": "simulated_clock"},
        )
        self._queue.ended(ended)


def _check_options(options: SimOptions, ring_timeout_seconds: int) -> None:
    if options.outcome not in _OUTCOMES:
        raise OriginateFailed("sim.outcome must be answer, no_answer, busy or failed")
    if ring_timeout_seconds < 0:
        raise OriginateFailed("the ring timeout cannot be negative")
    ring = options.ring_seconds
    if isinstance(ring, bool) or not isinstance(ring, (int, float)) or not 0 <= ring <= _MAX_SIM_SECONDS:
        raise OriginateFailed("sim.ring_seconds must be between 0 and 3600")
    after = options.remote_hangup_after
    if after is not None and (
        isinstance(after, bool) or not isinstance(after, (int, float)) or not 0 < after <= 24 * _MAX_SIM_SECONDS
    ):
        raise OriginateFailed("sim.remote_hangup_after must be a positive number of seconds")
