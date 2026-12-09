"""Background work of the Programmable Voice core, one set per API worker:

* the event consumer (``pv.events``), fed by the ESL connection;
* the dispatcher loop: place queued calls (at once when this worker queued
  one, otherwise every second), settle stale ones, reconcile calls that
  never reported their end, purge old idempotency rows.

Started and stopped from the API's lifespan. Nothing here may stop the API
from starting.
"""
from __future__ import annotations

import asyncio
import logging
import time

from pv import dispatcher, events, idempotency
from services import esl_client

logger = logging.getLogger(__name__)

TICK_SECONDS = 1.0
RECOVER_EVERY_SECONDS = 5.0
RECONCILE_EVERY_SECONDS = 60.0
PURGE_EVERY_SECONDS = 3600.0

_tasks: list[asyncio.Task] = []


async def _run_dispatcher() -> None:
    wake = dispatcher.wake_event()
    last_recover = last_reconcile = last_purge = 0.0
    while True:
        try:
            await asyncio.wait_for(wake.wait(), timeout=TICK_SECONDS)
        except asyncio.TimeoutError:
            pass
        wake.clear()
        now = time.monotonic()
        due: list = [dispatcher.run_once]
        if now - last_recover >= RECOVER_EVERY_SECONDS:
            last_recover = now
            due.append(dispatcher.recover)
        if now - last_reconcile >= RECONCILE_EVERY_SECONDS:
            last_reconcile = now
            due.append(dispatcher.reconcile)
        if now - last_purge >= PURGE_EVERY_SECONDS:
            last_purge = now
            due.append(idempotency.purge)
        for job in due:
            try:
                await job()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the loop outlives a failed pass
                logger.warning("Programmable Voice %s failed", job.__name__, exc_info=True)


async def start() -> None:
    if _tasks:
        return
    esl_client.get_esl_client().add_listener(events.on_esl_event)
    _tasks.append(asyncio.create_task(events.consume(), name="pv-events"))
    _tasks.append(asyncio.create_task(_run_dispatcher(), name="pv-dispatcher"))


async def stop() -> None:
    esl_client.get_esl_client().remove_listener(events.on_esl_event)
    for task in _tasks:
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    _tasks.clear()
    await dispatcher.drain_watchers()
