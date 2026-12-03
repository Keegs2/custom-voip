"""``engine_ready`` for ``GET /bots/status`` (contract B9).

True only when the product is on (``BOTS_ENABLED``) AND FreeSWITCH reports its
global variable ``bab_enabled`` as ``true`` (``global_getvar bab_enabled`` over
the API's ESL connection). The telephony side sets that global only when the
audio module actually loaded. Any error, a disconnected ESL or another value
reads as false. The answer is cached briefly so a page polling the status
does not turn into ESL traffic.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from services.bots import settings

logger = logging.getLogger(__name__)

CACHE_SECONDS = 15.0
_cache: tuple[float, bool] = (0.0, False)


async def _read_global() -> Optional[str]:
    from services.esl_client import get_esl_client
    client = get_esl_client()
    if not client.connected:
        return None
    return await client.api("global_getvar bab_enabled")


#: Test seam: an async callable returning FreeSWITCH's answer (or None).
read_global: Callable[[], Awaitable[Optional[str]]] = _read_global


def clear_cache() -> None:
    global _cache
    _cache = (0.0, False)


async def engine_ready() -> bool:
    global _cache
    if not settings.bots_enabled():
        return False
    now = time.monotonic()
    if _cache[0] > now:
        return _cache[1]
    try:
        reply = await asyncio.wait_for(read_global(), timeout=3.0)
        ready = (reply or "").strip() == "true"
    except Exception:  # noqa: BLE001 — false on any error
        logger.debug("bab_enabled read failed", exc_info=True)
        ready = False
    _cache = (now + CACHE_SECONDS, ready)
    return ready
