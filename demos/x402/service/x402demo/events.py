"""The event timeline: the service's ``EventSink``.

``emit`` only appends to memory, so it is safe from any coroutine and never
waits; a flush writes the queue to the store in order, where each event gets
its id.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from typing import Any, Mapping

from .clock import Clock, to_wire
from .contracts import Actor
from .store import Row, Store

log = logging.getLogger("x402demo.events")

ACTORS = ("service", "agent", "facilitator", "chain", "switch")
AGENT_KINDS = ("agent_request", "agent_challenge", "agent_signed", "agent_run_started", "agent_run_finished")
MAX_DATA_BYTES = 16_384
_SECRET_WORDS = ("secret", "password", "private", "token", "authorization")
_SIGNATURE_KEEP = 10
_INSERT = "INSERT INTO events (at, actor, kind, summary, call_id, payer, data) VALUES (?, ?, ?, ?, ?, ?, ?)"


def scrub(value: Any) -> Any:
    """Last line of defence under every emitter: no credential and no whole
    signature is ever stored, whatever a caller passes in ``data``."""
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            lowered = name.lower()
            if any(word in lowered for word in _SECRET_WORDS):
                clean[name] = "[redacted]"
            elif "signature" in lowered and isinstance(item, str):
                clean[name] = item[:_SIGNATURE_KEEP]
            else:
                clean[name] = scrub(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    return value


class Timeline:
    def __init__(self, store: Store, clock: Clock):
        self._store = store
        self._clock = clock
        self._queue: deque[tuple[Any, ...]] = deque()
        self._flush_lock = asyncio.Lock()
        self._flusher: asyncio.Task[None] | None = None

    def _row(
        self,
        actor: str,
        kind: str,
        summary: str,
        call_id: str | None,
        payer: str | None,
        data: Mapping[str, Any] | None,
    ) -> tuple[Any, ...]:
        encoded = json.dumps(scrub(data or {}), default=str, separators=(",", ":"))
        if len(encoded) > MAX_DATA_BYTES:
            encoded = '{"truncated":true}'
        return (
            to_wire(self._clock.now()),
            actor if actor in ACTORS else "service",
            str(kind),
            str(summary),
            call_id,
            payer,
            encoded,
        )

    def emit(
        self,
        actor: Actor,
        kind: str,
        summary: str,
        *,
        call_id: str | None = None,
        payer: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        try:
            self._queue.append(self._row(actor, kind, summary, call_id, payer, data))
            self._schedule_flush()
        except Exception:  # the contract: emit never raises
            log.exception("an event could not be queued")

    def _schedule_flush(self) -> None:
        if self._flusher is not None and not self._flusher.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # emitted before the loop runs; the next flush writes it
        self._flusher = loop.create_task(self._flush_quietly())

    async def _flush_quietly(self) -> None:
        try:
            await self.flush()
        except Exception:
            log.exception("events could not be written")

    async def flush(self) -> None:
        async with self._flush_lock:
            while self._queue:
                batch = [self._queue.popleft() for _ in range(len(self._queue))]
                await self._store.transact(lambda db, rows=batch: db.executemany(_INSERT, rows).rowcount)

    async def page(self, after: int, limit: int) -> dict[str, Any]:
        await self.flush()
        rows = await self._store.query(
            "SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (after, limit)
        )
        events = [_view(r) for r in rows]
        return {"events": events, "last_id": events[-1]["id"] if events else after}

    async def record(
        self,
        actor: Actor,
        kind: str,
        summary: str,
        *,
        call_id: str | None,
        payer: str | None,
        data: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Store one event now and return it with its id."""
        row = self._row(actor, kind, summary, call_id, payer, data)
        await self.flush()
        async with self._flush_lock:
            event_id = await self._store.transact(lambda db: db.execute(_INSERT, row).lastrowid)
        stored = await self._store.one("SELECT * FROM events WHERE id = ?", (event_id,))
        return _view(stored)


def _view(row: Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "at": row["at"],
        "actor": row["actor"],
        "kind": row["kind"],
        "summary": row["summary"],
        "call_id": row["call_id"],
        "payer": row["payer"],
        "data": json.loads(row["data"]),
    }
