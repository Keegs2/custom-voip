"""Who may USE a phone number — the one ownership rule for every product.

Contract C6 ("Number self-request"): a customer asking for a number makes its
``did_inventory`` row ``reserved`` — a request waiting for an administrator.
A reserved number CANNOT be used by any product until an admin assigns it
(``status = 'assigned'``). Every product gate (API number, RCF, trunk DID,
voicemail binding, extension caller ID, hosted-flow caller ID) therefore asks
this module, never ``customer_id`` alone.

All reads go to the PRIMARY: ownership in THIS environment is decided by this
environment's own tables, never by a shared inventory replica.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import HTTPException

from db import database as db

_NON_DIGITS = re.compile(r"\D")


def normalize_did(value: Optional[str]) -> str:
    """Normalize a phone number to E.164 for comparison (NANP 10/11 digits ->
    ``+1NPANXXXXXX``; anything else -> ``+digits``). '' for an empty value."""
    if not value:
        return ""
    digits = _NON_DIGITS.sub("", str(value))
    if not digits:
        return ""
    if len(digits) == 10:
        return "+1" + digits
    return "+" + digits


async def inventory_row(did: str, conn=None) -> Optional[dict]:
    """The ``did_inventory`` row for ``did`` (customer_id, status), or None."""
    q = "SELECT id, customer_id, status, product_type FROM did_inventory WHERE did = $1::text"
    row = await (conn.fetchrow(q, did) if conn is not None else db.fetch_one(q, did))
    return dict(row) if row else None


def is_assigned_to(inv: Optional[dict], customer_id: int) -> bool:
    """True iff the inventory row is ASSIGNED (not merely reserved) to
    ``customer_id``."""
    return bool(
        inv
        and inv.get("status") == "assigned"
        and inv.get("customer_id") is not None
        and int(inv["customer_id"]) == int(customer_id)
    )


async def require_assigned(did: str, customer_id: int, *, is_admin: bool,
                           conn=None) -> Optional[dict]:
    """Gate for wiring ``did`` to a product of ``customer_id``.

    * inventory row assigned to this customer -> allowed.
    * no inventory row -> an admin may provision an untracked number (ported /
      manual); a tenant may not (403).
    * reserved for this customer (a pending request) -> 409 "pending approval".
    * anything else (another customer's, available, suspended …) -> 403.

    Returns the inventory row (or None for an admin's untracked number).
    """
    inv = await inventory_row(did, conn)
    if inv is None:
        if is_admin:
            return None
        raise HTTPException(status_code=403, detail="DID is not assigned to your account")
    if is_assigned_to(inv, customer_id):
        return inv
    if (inv.get("status") == "reserved" and inv.get("customer_id") is not None
            and int(inv["customer_id"]) == int(customer_id)):
        raise HTTPException(
            status_code=409,
            detail="This number is pending approval and cannot be used yet",
        )
    raise HTTPException(status_code=403, detail="DID is not assigned to this customer")


async def owned_numbers(customer_id: int) -> set[str]:
    """Every number ``customer_id`` may present or route, normalized to E.164:
    its ASSIGNED inventory numbers plus its product rows (which can only exist
    behind the assigned gate)."""
    rows = await db.fetch_all(
        """
        SELECT did FROM did_inventory
         WHERE customer_id = $1::int AND status = 'assigned'
        UNION
        SELECT did FROM api_dids WHERE customer_id = $1::int
        UNION
        SELECT did FROM rcf_numbers WHERE customer_id = $1::int
        UNION
        SELECT td.did FROM trunk_dids td
          JOIN sip_trunks t ON t.id = td.trunk_id
         WHERE t.customer_id = $1::int
        """,
        int(customer_id),
    )
    return {normalize_did(r["did"]) for r in rows if r["did"]}


async def customer_owns_number(customer_id: int, did: str) -> bool:
    """True iff ``did`` is a number ``customer_id`` may present as caller ID."""
    target = normalize_did(did)
    if not target:
        return False
    return target in await owned_numbers(customer_id)


#: A customer may hold at most this many pending (reserved) number requests.
MAX_RESERVED_PER_CUSTOMER = 5


async def reserve_number(conn, did: str, customer_id: int, product_type: str,
                         user_id: int, notes: Optional[str] = None) -> None:
    """Reserve an AVAILABLE inventory number for ``customer_id`` — the one
    implementation of the C6 "number self-request" rule, used by
    ``POST /numbers/{did}/request`` and by a tenant's voicemail number claim.

    Must be called inside the caller's transaction (``conn``). The row becomes
    ``reserved``: a request waiting for an administrator, usable by no product
    until it is assigned.

    * 429 — the customer already holds ``MAX_RESERVED_PER_CUSTOMER`` requests.
    * 404 — the number is not in inventory.
    * 409 — the number is not available (never says who holds it).
    """
    customer_id = int(customer_id)
    # Serialize this customer's requests so two concurrent calls cannot both
    # pass the cap (transaction-scoped advisory lock; safe under PgBouncer
    # transaction pooling).
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('did_request'), $1::int)", customer_id
    )
    reserved = await conn.fetchval(
        "SELECT COUNT(*) FROM did_inventory "
        "WHERE customer_id = $1::int AND status = 'reserved'",
        customer_id,
    )
    if reserved >= MAX_RESERVED_PER_CUSTOMER:
        raise HTTPException(
            status_code=429,
            detail=(
                f"You already have {reserved} numbers pending approval "
                f"(limit {MAX_RESERVED_PER_CUSTOMER}). Wait for them to be "
                "approved before requesting more."
            ),
        )
    inv = await conn.fetchrow(
        "SELECT id, status FROM did_inventory WHERE did = $1::text FOR UPDATE", did
    )
    if not inv:
        raise HTTPException(status_code=404, detail=f"DID {did} not found in inventory")
    if inv["status"] != "available":
        raise HTTPException(status_code=409, detail=f"DID {did} is not available")
    result = await conn.execute(
        """
        UPDATE did_inventory
           SET customer_id = $1::int,
               product_type = $2::text,
               status = 'reserved',
               assigned_at = NOW(),
               assigned_by = $3::int,
               notes = $4::text,
               updated_at = NOW()
         WHERE did = $5::text AND status = 'available'
        """,
        customer_id, product_type, int(user_id), notes, did,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=409, detail=f"DID {did} is not available")
