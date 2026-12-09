"""API keys of the public API (contract K1, K6).

A key is ``crag_live_<prefix>_<secret>``. The database holds the prefix and
``sha256(secret)``; the key itself is returned once, by :func:`create_key`,
and is never written to a log, an audit row or an error.

Authentication reads the key's row on every request (one indexed lookup), so
revoking a key, or its expiry, takes effect on the next request.
"""
from __future__ import annotations

import hmac
import logging
import re
import time
from datetime import datetime, timezone
from typing import Mapping, Optional, Sequence

from db import database as db
from pv import ids
from pv.errors import PVError

logger = logging.getLogger(__name__)

SCOPES: tuple[str, ...] = (
    "calls:read", "calls:write", "numbers:read", "numbers:write",
    "recordings:read", "webhooks:read", "webhooks:write", "usage:read",
)

#: Unrevoked keys a customer may hold.
MAX_ACTIVE_KEYS = 50

_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,80}\Z")

#: Compared against when no key has the presented prefix, so that an unknown
#: prefix costs the same as a wrong secret.
_NO_SUCH_KEY_HASH = ids.hash_secret("no-such-key")

_KEY_COLUMNS = """id, customer_id, name, prefix, scopes, created_by, created_at,
                  last_used_at, expires_at, revoked_at"""

#: key id -> monotonic time of this worker's last ``last_used_at`` write.
_last_used_written: dict[int, float] = {}
_LAST_USED_INTERVAL_SECONDS = 60.0


def clean_name(value: object) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not _NAME_RE.match(name):
        raise PVError("invalid_request", "name: must be 1 to 80 characters")
    return name


def clean_scopes(value: object) -> list[str]:
    """The scopes of a new key, in catalogue order. An empty list means every
    scope (contract K6)."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or not all(isinstance(s, str) for s in value):
        raise PVError("invalid_request", "scopes: must be a list of scope names")
    unknown = sorted(set(value) - set(SCOPES))
    if unknown:
        raise PVError("invalid_request", f"scopes: unknown scope {unknown[0]!r}")
    return [s for s in SCOPES if s in set(value)]


def clean_expiry(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        raise PVError("invalid_request", "expires_at: must carry a time zone (use Z)")
    if value <= datetime.now(timezone.utc):
        raise PVError("invalid_request", "expires_at: must be in the future")
    return value


async def create_key(customer_id: int, name: str, scopes: Sequence[str],
                     expires_at: Optional[datetime], created_by: Optional[int]) -> tuple[dict, str]:
    """Create a key. Returns ``(row, full key)``; the full key is not kept."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('pv_api_keys'), $1::int)", customer_id
            )
            active = await conn.fetchval(
                """SELECT COUNT(*) FROM pv_api_keys
                    WHERE customer_id = $1::int AND revoked_at IS NULL""",
                customer_id,
            )
            if active >= MAX_ACTIVE_KEYS:
                raise PVError("too_many_keys")
            full_key, prefix, secret_hash = ids.generate_api_key()
            row = await conn.fetchrow(
                f"""INSERT INTO pv_api_keys
                        (customer_id, name, prefix, secret_hash, scopes, expires_at, created_by)
                    VALUES ($1::int, $2::text, $3::text, $4::text, $5::text[],
                            $6::timestamptz, $7::int)
                    RETURNING {_KEY_COLUMNS}""",
                customer_id, name, prefix, secret_hash, list(scopes), expires_at, created_by,
            )
    logger.info("API key created: id=%s customer=%s prefix=%s", row["id"], customer_id, prefix)
    return dict(row), full_key


async def list_keys(customer_id: int, limit: int, before_id: Optional[int]) -> list[dict]:
    """The customer's keys, newest first, ``limit + 1`` rows."""
    rows = await db.fetch_all(
        f"""SELECT {_KEY_COLUMNS} FROM pv_api_keys
             WHERE customer_id = $1::int AND ($2::bigint IS NULL OR id < $2::bigint)
             ORDER BY id DESC LIMIT $3::int""",
        customer_id, before_id, limit + 1,
    )
    return [dict(r) for r in rows]


async def revoke_key(customer_id: int, key_id: int) -> dict:
    """Revoke a key of the customer (404 for another customer's). Revoking a
    revoked key changes nothing and answers the same record."""
    row = await db.fetch_one(
        f"""UPDATE pv_api_keys
               SET revoked_at = COALESCE(revoked_at, NOW())
             WHERE id = $1::bigint AND customer_id = $2::int
             RETURNING {_KEY_COLUMNS}""",
        key_id, customer_id,
    )
    if row is None:
        raise PVError("key_not_found")
    logger.info("API key revoked: id=%s customer=%s", key_id, customer_id)
    return dict(row)


async def authenticate(presented: str, account_sid: Optional[str] = None) -> Optional[Mapping]:
    """The principal of a presented API key, or None.

    None for every failure alike: a malformed key, an unknown prefix, a wrong
    secret, a revoked or expired key, and (HTTP Basic) an account SID that is
    not the key's account. The secret is compared in constant time, and the
    comparison is made even when the prefix is unknown.
    """
    parsed = ids.parse_api_key(presented)
    if parsed is None:
        return None
    row = await db.fetch_one(
        """SELECT k.id, k.customer_id, k.secret_hash, k.scopes, k.revoked_at,
                  (k.expires_at IS NOT NULL AND k.expires_at <= NOW()) AS expired,
                  c.account_sid
             FROM pv_api_keys k
             JOIN customers c ON c.id = k.customer_id
            WHERE k.prefix = $1::text""",
        parsed.prefix,
    )
    secret_ok = ids.secret_matches(parsed.secret, row["secret_hash"] if row else _NO_SUCH_KEY_HASH)
    if row is None or not secret_ok or row["revoked_at"] is not None or row["expired"]:
        return None
    if account_sid is not None and not hmac.compare_digest(
            account_sid.encode("utf-8", "replace"), row["account_sid"].encode()):
        return None
    await _touch_last_used(int(row["id"]))
    return {
        "sub": f"key:{row['id']}",
        "role": "machine",
        "customer_id": int(row["customer_id"]),
        "scopes": list(row["scopes"] or []),
        "key_id": int(row["id"]),
    }


async def _touch_last_used(key_id: int) -> None:
    """Record that the key was used: at most one write a minute per key (the
    in-process time saves the statement, the WHERE clause holds across
    workers). Never fails the request."""
    now = time.monotonic()
    if now - _last_used_written.get(key_id, float("-inf")) < _LAST_USED_INTERVAL_SECONDS:
        return
    if len(_last_used_written) > 10000:
        _last_used_written.clear()
    _last_used_written[key_id] = now
    try:
        await db.execute(
            """UPDATE pv_api_keys SET last_used_at = NOW()
                WHERE id = $1::bigint
                  AND (last_used_at IS NULL OR last_used_at < NOW() - INTERVAL '1 minute')""",
            key_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("Could not record last use of API key %s", key_id, exc_info=True)
