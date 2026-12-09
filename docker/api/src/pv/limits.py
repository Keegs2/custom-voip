"""Rate limits of the public API (contract K6). They fail CLOSED.

* every ``/v2`` request: a per-key (or per-session) limit of
  ``PV_RATE_LIMIT_PER_MINUTE`` requests a minute (default 600);
* placing a call: the customer's calls per second (their API tier) and calls
  per minute (``customers.cpm_limit``).

The counters live in Redis. When Redis cannot be asked, nothing is allowed:
the request is refused with 503 ``limits_unavailable``. A limit that cannot be
checked is not a limit.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time

from db import redis_client as cache
from pv.errors import PVError

logger = logging.getLogger(__name__)

DEFAULT_RATE_LIMIT_PER_MINUTE = 600
DEFAULT_CALLS_PER_SECOND = 5
DEFAULT_CALLS_PER_MINUTE = 60

_REDIS_TIMEOUT_SECONDS = 1.0


def rate_limit_per_minute() -> int:
    raw = (os.getenv("PV_RATE_LIMIT_PER_MINUTE") or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_RATE_LIMIT_PER_MINUTE


async def _hit(key: str, ttl_seconds: int) -> int:
    """Count one hit on ``key`` and return the new count. Raises 503
    ``limits_unavailable`` when Redis is down, slow or answers nonsense."""
    try:
        rc = await cache.get_client()
        if rc is None:
            raise ConnectionError("redis unavailable")
        pipe = rc.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, ttl_seconds)
        count, _ = await asyncio.wait_for(pipe.execute(), timeout=_REDIS_TIMEOUT_SECONDS)
        return int(count)
    except Exception as exc:  # noqa: BLE001 — any failure refuses the request
        logger.warning("Limit check unavailable (%s): refusing the request", type(exc).__name__)
        raise PVError("limits_unavailable") from None


async def check_request_rate(identity: str) -> tuple[int, int]:
    """Count one request of ``identity`` (``key:<id>`` or ``user:<id>``).
    Returns ``(limit, remaining)``; raises 429 ``rate_limited`` with
    ``Retry-After`` when the minute's limit is used up."""
    limit = rate_limit_per_minute()
    now = time.time()
    window = int(now // 60)
    count = await _hit(f"pv:rl:{identity}:{window}", 120)
    if count > limit:
        retry_after = max(1, int((window + 1) * 60 - now) + 1)
        raise PVError(
            "rate_limited",
            f"Rate limit of {limit} requests a minute exceeded.",
            headers={"Retry-After": str(retry_after), "X-RateLimit-Limit": str(limit),
                     "X-RateLimit-Remaining": "0"},
        )
    return limit, limit - count


async def check_call_rate(customer_id: int, calls_per_second: int, calls_per_minute: int) -> None:
    """Count one call attempt of the customer against both call rates. Raises
    429 ``call_rate_limited`` when either is exceeded."""
    now = time.time()
    second = int(now)
    if await _hit(f"pv:cps:{int(customer_id)}:{second}", 5) > calls_per_second:
        raise PVError(
            "call_rate_limited",
            f"More than {calls_per_second} calls a second.",
            headers={"Retry-After": "1"},
        )
    minute = int(now // 60)
    if await _hit(f"pv:cpm:{int(customer_id)}:{minute}", 120) > calls_per_minute:
        raise PVError(
            "call_rate_limited",
            f"More than {calls_per_minute} calls a minute.",
            headers={"Retry-After": str(max(1, int((minute + 1) * 60 - now) + 1))},
        )
