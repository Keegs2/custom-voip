"""The callback sender, one supervised loop per API process (contract K7).

Each pass releases stale claims, claims the due rows that are at the head of
their call's queue, sends them at the same time and records each result.
Safe with several API workers (the claim is atomic); a pass that fails is
logged and the loop carries on.

Test seams (replace in tests, never in code): :data:`clock`, :data:`jitter`.
"""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timezone
from typing import Callable, Mapping, Optional
from urllib.parse import parse_qsl

from db import database as db
from pv import signing
from pv.delivery import outbox, transport

logger = logging.getLogger(__name__)

TICK_SECONDS = 2.0
BATCH = 20


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


clock: Callable[[], datetime] = _utcnow
jitter: Callable[[], float] = random.random

_task: Optional[asyncio.Task] = None


def build_request(row: Mapping, secrets: list[str], t: int) -> tuple[str, Optional[bytes], dict]:
    """``(url, body, headers)`` for one delivery, signed per K5."""
    body = row["body"].encode("utf-8")
    headers = {signing.EVENT_ID_HEADER: str(row["id"]),
               signing.CALL_SID_HEADER: row["call_sid"]}
    if row["method"] == "GET":
        url = row["url"] + ("&" if "?" in row["url"] else "?") + row["body"]
        headers.update(signing.signature_headers(
            secrets, method="GET", url=url, body=b"", params={}, t=t))
        return url, None, headers
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    headers.update(signing.signature_headers(
        secrets, method="POST", url=row["url"], body=body,
        params=dict(parse_qsl(row["body"], keep_blank_values=True)), t=t))
    return row["url"], body, headers


async def _deliver(row: Mapping) -> None:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        secrets = await signing.active_secrets(conn, row["customer_id"])
    url, body, headers = build_request(row, secrets, int(clock().timestamp()))
    result = await transport.send(row["method"], url, body, headers)
    async with pool.acquire() as conn:
        await outbox.finish(
            conn, row, status_code=result.status_code, latency_ms=result.latency_ms,
            error=result.error, response_excerpt=result.response_excerpt,
            final=result.final, now=clock(), jitter_unit=jitter())


async def drain(limit: int = BATCH) -> int:
    """One pass. Returns the number of rows this worker sent."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await outbox.release_stale(conn, clock())
        rows = await outbox.claim(conn, clock(), limit)
    results = await asyncio.gather(*(_deliver(row) for row in rows), return_exceptions=True)
    for row, result in zip(rows, results):
        if isinstance(result, BaseException):
            # The row stays `sending` and is released as stale, then retried.
            logger.warning("callback delivery %s was not recorded (%s)",
                           row["id"], type(result).__name__)
    return len(rows)


async def _run() -> None:
    while True:
        try:
            await drain()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("callback delivery pass failed (%s)", type(exc).__name__)
        await asyncio.sleep(TICK_SECONDS)


async def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(), name="pv-callback-delivery")


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        _task = None
