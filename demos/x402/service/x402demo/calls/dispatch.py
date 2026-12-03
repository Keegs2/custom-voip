"""Ordered delivery of call facts to the service's ``CallListener``.

The drivers never await the listener from the code that reads the switch or
runs a call: a listener may call straight back into the driver (``hangup``),
and the ESL reader must stay free to read the reply. One worker delivers
everything in the order it happened.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from ..contracts import CallEnded, CallListener

log = logging.getLogger(__name__)


class ListenerQueue:
    def __init__(self, listener: CallListener) -> None:
        self._listener = listener
        self._items: asyncio.Queue[tuple[str, object, object] | None] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._worker = asyncio.get_running_loop().create_task(self._run(), name="x402-call-listener")

    def answered(self, call_id: str, answered_at: datetime) -> None:
        self._items.put_nowait(("answer", call_id, answered_at))

    def ended(self, ended: CallEnded) -> None:
        self._items.put_nowait(("end", ended.call_id, ended))

    async def close(self) -> None:
        """Deliver everything already queued, then stop."""
        if self._worker is None:
            return
        self._items.put_nowait(None)
        await self._worker
        self._worker = None

    async def _run(self) -> None:
        while True:
            item = await self._items.get()
            if item is None:
                return
            kind, call_id, payload = item
            try:
                if kind == "answer":
                    await self._listener.on_answer(call_id, payload)  # type: ignore[arg-type]
                else:
                    await self._listener.on_end(payload)  # type: ignore[arg-type]
            except Exception:
                log.exception("call listener failed on %s for %s", kind, call_id)
