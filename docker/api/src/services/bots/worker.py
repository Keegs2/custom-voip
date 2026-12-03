"""Build-a-Bot background work, started from the API lifespan.

One supervised loop per API process does, every :data:`TICK_SECONDS`:

* replay results parked in Redis while the database refused them;
* send due emails and completion webhooks (the outbox);
* run the outbound dialler (only while ``BOTS_ENABLED`` is true);

and once an hour, the transcript retention purge.

Every step is safe with several API workers running the same loop (claims use
``FOR UPDATE SKIP LOCKED`` / advisory locks; the purge is idempotent). A step
that fails is logged and the loop carries on; nothing here can stop the API.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

TICK_SECONDS = 5.0
RETENTION_EVERY_SECONDS = 3600.0

_task: Optional[asyncio.Task] = None


async def tick(state: dict) -> None:
    """One pass of every step (the tests drive this directly)."""
    from services.bots import conversations, mailer, outbound, retention, webhooks
    steps = [("replay", conversations.replay_spill), ("email", mailer.drain),
             ("webhook", webhooks.drain), ("dialler", outbound.dial_tick)]
    now = time.monotonic()
    if now >= state.get("next_retention", 0.0):
        steps.append(("retention", retention.purge_transcripts))
        state["next_retention"] = now + RETENTION_EVERY_SECONDS
    for name, step in steps:
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("Build-a-Bot %s step failed", name, exc_info=True)


async def _run() -> None:
    state: dict = {}
    await asyncio.sleep(TICK_SECONDS)   # let the pools come up first
    while True:
        await tick(state)
        await asyncio.sleep(TICK_SECONDS)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(), name="build-a-bot-worker")


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        _task = None
