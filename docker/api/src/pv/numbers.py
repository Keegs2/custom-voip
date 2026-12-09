"""The customer's Programmable Voice numbers (``api_dids``; contract K6).

A number can be attached only when it is ASSIGNED to the customer in
``did_inventory`` (``services.number_ownership``, the one ownership rule) and
no other product uses it. Every read and write names the customer.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

import asyncpg
from fastapi import HTTPException

from db import database as db
from pv import calls, policy, urls
from pv.errors import PVError
from services import number_ownership

_COLUMNS = """id, did, enabled, voice_url, voice_method, fallback_url, status_callback,
              status_callback_events, created_at"""

#: Body field -> column cast, for the fields a PATCH may change.
_UPDATABLE = {
    "enabled": "bool", "voice_url": "text", "voice_method": "text", "fallback_url": "text",
    "status_callback": "text", "status_callback_events": "text[]",
}


def canonical_did(value: str) -> str:
    """A number as this API stores a new one: E.164."""
    if policy.digits_of(value) is None:
        raise PVError("invalid_request", "did: must be a phone number in E.164 form")
    did = calls.e164_of(value)
    if not 8 <= len(did) <= 16:
        raise PVError("invalid_request", "did: must be a phone number in E.164 form")
    return did


async def list_numbers(customer_id: int, limit: int, before_id: Optional[int]) -> list[dict]:
    rows = await db.fetch_all(
        f"""SELECT {_COLUMNS} FROM api_dids
             WHERE customer_id = $1::int AND ($2::int IS NULL OR id < $2::int)
             ORDER BY id DESC LIMIT $3::int""",
        customer_id, before_id, limit + 1,
    )
    return [dict(r) for r in rows]


async def attachable_numbers(customer_id: int) -> list[dict]:
    """The numbers ``attach_number`` would accept: assigned to the customer in
    inventory and used by no product (this one included)."""
    rows = await db.fetch_all(
        """SELECT i.did, i.city, i.state
             FROM did_inventory i
            WHERE i.customer_id = $1::int AND i.status = 'assigned'
              AND NOT EXISTS (SELECT 1 FROM api_dids x WHERE x.did = i.did)
              AND NOT EXISTS (SELECT 1 FROM rcf_numbers x WHERE x.did = i.did)
              AND NOT EXISTS (SELECT 1 FROM trunk_dids x WHERE x.did = i.did)
              AND NOT EXISTS (SELECT 1 FROM bot_numbers x WHERE x.did = i.did)
              AND NOT EXISTS (SELECT 1 FROM extensions x WHERE x.assigned_did = i.did)
              AND NOT EXISTS (SELECT 1 FROM voicemail_box_bindings x
                               WHERE x.binding_type = 'dedicated_did' AND x.did = i.did)
            ORDER BY i.did
            LIMIT 500""",
        customer_id,
    )
    return [{"did": r["did"],
             "label": ", ".join(p for p in (r["city"], r["state"]) if p) or r["did"]}
            for r in rows]


async def get_number(customer_id: int, did: str) -> dict:
    """The customer's number, or 404 ``number_not_found`` (also for a number
    of another customer)."""
    if policy.digits_of(did) is None:
        raise PVError("number_not_found")
    row = await db.fetch_one(
        f"""SELECT {_COLUMNS} FROM api_dids
             WHERE customer_id = $1::int AND did = ANY($2::text[])
             ORDER BY id LIMIT 1""",
        customer_id, calls.did_spellings(did),
    )
    if row is None:
        raise PVError("number_not_found")
    return dict(row)


async def _checked_urls(fields: Mapping[str, Any], customer_id: int, is_admin: bool) -> dict:
    out = dict(fields)
    if "voice_url" in out:
        out["voice_url"] = await urls.check(out["voice_url"], "voice_url", customer_id,
                                            is_admin, required=True)
    for name in ("fallback_url", "status_callback"):
        if name in out:
            out[name] = await urls.check(out[name], name, customer_id, is_admin)
    return out


async def attach_number(customer_id: int, is_admin: bool, did: str, *, voice_url: str,
                        voice_method: str, fallback_url: Optional[str],
                        status_callback: Optional[str],
                        status_callback_events: Sequence[str], enabled: bool) -> dict:
    did = canonical_did(did)
    customer = await db.fetch_one("SELECT status FROM customers WHERE id = $1::int", customer_id)
    if customer is None or customer["status"] != "active":
        raise PVError("account_not_active")
    fields = await _checked_urls(
        {"voice_url": voice_url, "fallback_url": fallback_url, "status_callback": status_callback},
        customer_id, is_admin)

    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            try:
                await number_ownership.require_assigned(did, customer_id, is_admin=is_admin,
                                                        conn=conn)
            except HTTPException as exc:
                # 409: pending approval, or bound to a bot. Anything else: not
                # this customer's number (never says whose it is).
                if exc.status_code == 409:
                    pending = "pending" in str(exc.detail)
                    raise PVError("number_pending" if pending else "number_in_use") from None
                raise PVError("number_not_assigned") from None
            for spelling in calls.did_spellings(did):
                if await number_ownership.product_using(spelling, conn) is not None:
                    raise PVError("number_in_use")
            try:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        f"""INSERT INTO api_dids
                                (customer_id, did, voice_url, voice_method, fallback_url,
                                 status_callback, status_callback_events, enabled)
                            VALUES ($1::int, $2::text, $3::text, $4::text, $5::text, $6::text,
                                    $7::text[], $8::bool)
                            RETURNING {_COLUMNS}""",
                        customer_id, did, fields["voice_url"], voice_method,
                        fields["fallback_url"], fields["status_callback"],
                        list(status_callback_events), enabled,
                    )
            except asyncpg.UniqueViolationError:
                raise PVError("number_in_use") from None
    return dict(row)


async def update_number(customer_id: int, is_admin: bool, did: str,
                        changes: Mapping[str, Any]) -> dict:
    current = await get_number(customer_id, did)
    fields = await _checked_urls({k: v for k, v in changes.items() if k in _UPDATABLE},
                                 customer_id, is_admin)
    if not fields:
        raise PVError("invalid_request", "No field to change.")
    names = list(fields)
    assignments = ", ".join(f"{n} = ${i + 3}::{_UPDATABLE[n]}" for i, n in enumerate(names))
    row = await db.fetch_one(
        f"""UPDATE api_dids SET {assignments}
             WHERE id = $1::int AND customer_id = $2::int
             RETURNING {_COLUMNS}""",
        current["id"], customer_id, *[fields[n] for n in names],
    )
    if row is None:
        raise PVError("number_not_found")
    return dict(row)


async def detach_number(customer_id: int, did: str) -> dict:
    """Remove the number from Programmable Voice. It stays assigned to the
    customer; calls to it are no longer answered by this product."""
    current = await get_number(customer_id, did)
    deleted = await db.fetch_one(
        "DELETE FROM api_dids WHERE id = $1::int AND customer_id = $2::int RETURNING id",
        current["id"], customer_id,
    )
    if deleted is None:
        raise PVError("number_not_found")
    return current
