"""``Idempotency-Key`` on every POST of the public API (contract K6).

The first request with a key claims it (a row with no status yet), runs, and
stores its response. After that, for 24 hours:

* the same key with the same request  -> the stored response, replayed;
* the same key with another request   -> 409 ``idempotency_key_reused``;
* the same key while the first is still running -> 409 ``request_in_progress``.

A response that carries a secret (a new API key, a new signing secret) is
never stored: the key is still honoured (the request runs once), and a repeat
answers 409 ``response_not_stored`` instead of the secret.

Only a response that did something (2xx) is stored. A request that was refused
(4xx) or could not be checked (429 / 503) releases its claim, so the client
may send it again once the cause is fixed. A request that failed unexpectedly
(any other 5xx, or a worker that died) KEEPS its claim: it may have had an
effect, so the same key is never run a second time.

The key is scoped to the customer: ``UNIQUE (customer_id, key)`` is what makes
concurrent duplicates safe, on any number of workers.
"""
from __future__ import annotations

import hashlib
import re
from typing import NamedTuple, Optional

import orjson

from db import database as db
from pv.errors import PVError

HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotent-Replayed"
RETENTION = "24 hours"

_KEY_RE = re.compile(r"^[\x21-\x7e]{1,255}\Z")


class Stored(NamedTuple):
    status_code: int
    response: object    # None: the response was not kept (it held a secret)


def check_key(key: str) -> str:
    if not _KEY_RE.match(key or ""):
        raise PVError("idempotency_key_invalid")
    return key


def request_hash(method: str, path: str, query: bytes, body: bytes) -> str:
    h = hashlib.sha256()
    for part in (method.encode(), path.encode(), query, body):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


async def begin(customer_id: int, key: str, req_hash: str) -> Optional[Stored]:
    """Claim ``key`` for this request. Returns None when the caller should run
    the request, or the stored response to replay. Raises 409 for a reused key
    and for a request that is still running."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                f"""DELETE FROM pv_idempotency
                     WHERE customer_id = $1::int AND key = $2::text
                       AND created_at < NOW() - INTERVAL '{RETENTION}'""",
                customer_id, key,
            )
            claimed = await conn.fetchval(
                """INSERT INTO pv_idempotency (customer_id, key, request_hash)
                   VALUES ($1::int, $2::text, $3::text)
                   ON CONFLICT (customer_id, key) DO NOTHING
                   RETURNING 1""",
                customer_id, key, req_hash,
            )
            if claimed:
                return None
            row = await conn.fetchrow(
                """SELECT request_hash, status_code, response::text AS response
                     FROM pv_idempotency
                    WHERE customer_id = $1::int AND key = $2::text""",
                customer_id, key,
            )
    if row is None:
        # Released between the insert and the read: the client retries.
        raise PVError("request_in_progress", headers={"Retry-After": "1"})
    if row["request_hash"].strip() != req_hash:
        raise PVError("idempotency_key_reused")
    if row["status_code"] is None:
        raise PVError("request_in_progress", headers={"Retry-After": "1"})
    return Stored(int(row["status_code"]), orjson.loads(row["response"] or "null"))


async def finish(customer_id: int, key: str, status_code: int, body: bytes) -> None:
    """Store the response of the request that claimed ``key``. An empty
    ``body`` records that it succeeded without keeping what it answered."""
    await db.execute(
        """UPDATE pv_idempotency
              SET status_code = $3::int, response = $4::jsonb
            WHERE customer_id = $1::int AND key = $2::text AND status_code IS NULL""",
        customer_id, key, status_code, body.decode("utf-8") if body else "null",
    )


async def release(customer_id: int, key: str) -> None:
    """Give up the claim of a request that did nothing."""
    await db.execute(
        """DELETE FROM pv_idempotency
            WHERE customer_id = $1::int AND key = $2::text AND status_code IS NULL""",
        customer_id, key,
    )


async def purge() -> None:
    await db.execute(
        f"DELETE FROM pv_idempotency WHERE created_at < NOW() - INTERVAL '{RETENTION}'"
    )
