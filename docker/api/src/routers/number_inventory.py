"""DID inventory and lifecycle management endpoints.

Provides a complete DID management system backed by the did_inventory table:
  - Admin: full inventory, stats, Bandwidth sync, assign/unassign
  - Customer: browse available numbers, view own numbers, request a number

Cross-references Bandwidth TN inventory with internal product tables
(rcf_numbers, api_dids, trunk_dids) and manages the full DID lifecycle.
"""
import os
import re
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator

from db import database as db
from db import redis_client as cache
from auth.dependencies import (
    require_admin, get_current_user, get_customer_filter,
    get_customer_entitlements, has_rcf_product, has_api_product,
    has_trunk_product, has_voicemail, PRODUCT_NOT_ENABLED,
)
from services.bandwidth_client import get_all_tns, _credentials_configured
from services import number_ownership

logger = logging.getLogger(__name__)

router = APIRouter()

# E.164 pattern: + followed by 1-15 digits
E164_PATTERN = re.compile(r"^\+[1-9]\d{1,14}$")

# DEPLOY_ENV identifies which environment this API instance serves. Manual
# inventory writes stamp it into did_inventory.allocated_env so the RCF
# allocation guard (rcf._enforce_allocation_guard) can tell prod- vs
# sandbox-owned DIDs apart. Default 'prod'; the sandbox box sets 'sandbox'.
DEPLOY_ENV = (os.getenv("DEPLOY_ENV", "prod").strip().lower() or "prod")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

#: Products a customer may request a number for, and the entitlement each
#: needs (the same predicates as the server-side product gates).
REQUESTABLE_PRODUCTS = ("rcf", "api", "trunk", "voicemail", "bot")
_PRODUCT_ENTITLEMENT = {
    "rcf": has_rcf_product,
    "api": has_api_product,
    "trunk": has_trunk_product,
    "voicemail": has_voicemail,
}


class AssignRequest(BaseModel):
    customer_id: int
    product_type: str
    notes: Optional[str] = None

    @field_validator("product_type")
    @classmethod
    def validate_product_type(cls, v: str) -> str:
        allowed = ("rcf", "trunk", "api", "ucaas", "voicemail", "bot")
        if v not in allowed:
            raise ValueError(f"product_type must be one of {allowed}")
        return v


class UnassignRequest(BaseModel):
    notes: Optional[str] = None


class NumberRequest(BaseModel):
    product_type: str
    notes: Optional[str] = None

    @field_validator("product_type")
    @classmethod
    def validate_product_type(cls, v: str) -> str:
        allowed = REQUESTABLE_PRODUCTS
        if v not in allowed:
            raise ValueError(f"product_type must be one of {allowed}")
        return v


class AddDidRequest(BaseModel):
    """Manually add a single DID to inventory (owned by this DEPLOY_ENV)."""
    did: str
    state: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("did")
    @classmethod
    def validate_did(cls, v: str) -> str:
        e164 = _normalize_did(v)
        if not E164_PATTERN.match(e164):
            raise ValueError(
                f"Invalid DID: '{v}'. Must be E.164 (e.g., +16174544217)."
            )
        return e164


class AllocationRequest(BaseModel):
    """Change which environment OWNS a DID for routing (did_inventory.allocated_env)."""
    allocated_env: str

    @field_validator("allocated_env")
    @classmethod
    def validate_allocated_env(cls, v: str) -> str:
        allowed = ("prod", "sandbox", "reserved")
        if v not in allowed:
            raise ValueError(f"allocated_env must be one of {allowed}")
        return v


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalize_did(did: str) -> str:
    """Ensure a DID is in E.164 format (+1NPANXXXXXX).

    Accepts: +16174544217, 16174544217, 6174544217
    Returns: +16174544217
    """
    digits = did.strip().lstrip("+")
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    if did.startswith("+"):
        return did
    return f"+{digits}"


async def _reconcile_product_tables() -> dict:
    """Reconcile did_inventory with actual product tables (rcf_numbers, api_dids, trunk_dids).

    For every DID assigned in a product table, upserts into did_inventory with
    status='assigned' and the correct customer_id/product_type/product_ref_id.

    This is idempotent and safe to run multiple times. It ensures did_inventory
    reflects the ground truth in the product tables, covering:
      - DIDs that existed before did_inventory was created
      - Ported numbers not from Bandwidth
      - Any drift between product tables and did_inventory
    """
    pool = await db.get_pool()
    reconciled = 0
    by_product = {"rcf": 0, "api": 0, "trunk": 0}

    async with pool.acquire() as conn:
        async with conn.transaction():
            # --- RCF numbers ---
            rcf_rows = await conn.fetch(
                """
                SELECT r.id AS ref_id, r.did, r.customer_id, r.created_at
                  FROM rcf_numbers r
                  JOIN customers c ON r.customer_id = c.id
                """
            )
            for row in rcf_rows:
                await conn.execute(
                    """
                    INSERT INTO did_inventory (did, customer_id, product_type, product_ref_id,
                                               status, assigned_at, updated_at, allocated_env)
                    VALUES ($1, $2, 'rcf', $3, 'assigned', $4, NOW(), $5)
                    ON CONFLICT (did) DO UPDATE
                       SET customer_id = EXCLUDED.customer_id,
                           product_type = EXCLUDED.product_type,
                           product_ref_id = EXCLUDED.product_ref_id,
                           status = 'assigned',
                           assigned_at = COALESCE(did_inventory.assigned_at, EXCLUDED.assigned_at),
                           updated_at = NOW()
                    """,
                    row["did"], row["customer_id"], row["ref_id"], row["created_at"], DEPLOY_ENV,
                )
                by_product["rcf"] += 1

            # --- API DIDs ---
            api_rows = await conn.fetch(
                """
                SELECT a.id AS ref_id, a.did, a.customer_id, a.created_at
                  FROM api_dids a
                  JOIN customers c ON a.customer_id = c.id
                """
            )
            for row in api_rows:
                await conn.execute(
                    """
                    INSERT INTO did_inventory (did, customer_id, product_type, product_ref_id,
                                               status, assigned_at, updated_at, allocated_env)
                    VALUES ($1, $2, 'api', $3, 'assigned', $4, NOW(), $5)
                    ON CONFLICT (did) DO UPDATE
                       SET customer_id = EXCLUDED.customer_id,
                           product_type = EXCLUDED.product_type,
                           product_ref_id = EXCLUDED.product_ref_id,
                           status = 'assigned',
                           assigned_at = COALESCE(did_inventory.assigned_at, EXCLUDED.assigned_at),
                           updated_at = NOW()
                    """,
                    row["did"], row["customer_id"], row["ref_id"], row["created_at"], DEPLOY_ENV,
                )
                by_product["api"] += 1

            # --- Trunk DIDs (join through sip_trunks to get customer_id) ---
            trunk_rows = await conn.fetch(
                """
                SELECT td.id AS ref_id, td.did, t.customer_id, t.created_at
                  FROM trunk_dids td
                  JOIN sip_trunks t ON td.trunk_id = t.id
                  JOIN customers c ON t.customer_id = c.id
                """
            )
            for row in trunk_rows:
                await conn.execute(
                    """
                    INSERT INTO did_inventory (did, customer_id, product_type, product_ref_id,
                                               status, assigned_at, updated_at, allocated_env)
                    VALUES ($1, $2, 'trunk', $3, 'assigned', $4, NOW(), $5)
                    ON CONFLICT (did) DO UPDATE
                       SET customer_id = EXCLUDED.customer_id,
                           product_type = EXCLUDED.product_type,
                           product_ref_id = EXCLUDED.product_ref_id,
                           status = 'assigned',
                           assigned_at = COALESCE(did_inventory.assigned_at, EXCLUDED.assigned_at),
                           updated_at = NOW()
                    """,
                    row["did"], row["customer_id"], row["ref_id"], row["created_at"], DEPLOY_ENV,
                )
                by_product["trunk"] += 1

    reconciled = sum(by_product.values())
    logger.info(
        "Product table reconciliation complete: %d total (rcf=%d, api=%d, trunk=%d)",
        reconciled, by_product["rcf"], by_product["api"], by_product["trunk"],
    )

    return {"reconciled": reconciled, "by_product": by_product}


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------

@router.get("/inventory")
async def get_inventory(
    admin: dict = Depends(require_admin),
    status: Optional[str] = Query(None, description="Filter by status"),
    customer_id: Optional[int] = Query(None, description="Filter by customer"),
    product_type: Optional[str] = Query(None, description="Filter by product type"),
    allocated_env: Optional[str] = Query(None, description="Filter by owning environment (prod/sandbox/reserved)"),
    search: Optional[str] = Query(None, description="DID substring search"),
    state: Optional[str] = Query(None, description="Filter by state"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """Return the full DID inventory with filters and pagination. Admin only.

    Replica mode (INVENTORY_READ_URL set): ONLY ``did_inventory`` is read from
    the replica. ``customers`` / ``users`` on a replica are another
    environment's tenants, so they are never joined there — the names are
    returned as null and the ids are that environment's ids."""
    if db.inventory_is_separate():
        query = """
            SELECT d.*,
                   d.allocated_env,
                   NULL::text AS customer_name,
                   NULL::text AS assigned_by_name,
                   COUNT(*) OVER() AS total_count
              FROM did_inventory d
             WHERE 1=1
        """
    else:
        query = """
            SELECT d.*,
                   d.allocated_env,
                   c.name AS customer_name,
                   u.name AS assigned_by_name,
                   COUNT(*) OVER() AS total_count
              FROM did_inventory d
              LEFT JOIN customers c ON d.customer_id = c.id
              LEFT JOIN users u ON d.assigned_by = u.id
             WHERE 1=1
        """
    values = []
    idx = 1

    if status is not None:
        query += f" AND d.status = ${idx}"
        values.append(status)
        idx += 1

    if customer_id is not None:
        query += f" AND d.customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    if product_type is not None:
        query += f" AND d.product_type = ${idx}"
        values.append(product_type)
        idx += 1

    if allocated_env is not None:
        query += f" AND d.allocated_env = ${idx}"
        values.append(allocated_env)
        idx += 1

    if search is not None:
        query += f" AND d.did LIKE ${idx}"
        values.append(f"%{search}%")
        idx += 1

    if state is not None:
        query += f" AND d.state = ${idx}"
        values.append(state)
        idx += 1

    query += f" ORDER BY d.did LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    # Read-only: inventory/ownership reads go to the inventory pool (replica
    # when INVENTORY_READ_URL is set, otherwise the primary).
    rows = await db.fetch_all_inventory(query, *values)
    total = rows[0]["total_count"] if rows else 0

    items = []
    for r in rows:
        item = dict(r)
        item.pop("total_count", None)
        items.append(item)

    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/stats")
async def get_stats(admin: dict = Depends(require_admin)):
    """Summary statistics for the DID inventory. Admin only."""
    # Read-only: inventory/ownership reads go to the inventory pool.
    # Status breakdown
    status_rows = await db.fetch_all_inventory(
        "SELECT status, COUNT(*) AS cnt FROM did_inventory GROUP BY status"
    )
    by_status = {r["status"]: r["cnt"] for r in status_rows}

    # Product breakdown (only assigned DIDs)
    product_rows = await db.fetch_all_inventory(
        "SELECT product_type, COUNT(*) AS cnt FROM did_inventory "
        "WHERE product_type IS NOT NULL GROUP BY product_type"
    )
    by_product = {r["product_type"]: r["cnt"] for r in product_rows}

    # State breakdown (top 10)
    state_rows = await db.fetch_all_inventory(
        "SELECT state, COUNT(*) AS cnt FROM did_inventory "
        "WHERE state IS NOT NULL AND state != '' "
        "GROUP BY state ORDER BY cnt DESC LIMIT 10"
    )
    by_state = {r["state"]: r["cnt"] for r in state_rows}

    # Ownership (allocated_env) breakdown — prod vs sandbox vs reserved
    env_rows = await db.fetch_all_inventory(
        "SELECT allocated_env, COUNT(*) AS cnt FROM did_inventory GROUP BY allocated_env"
    )
    by_env = {r["allocated_env"]: r["cnt"] for r in env_rows}

    total = sum(by_status.values())
    available = by_status.get("available", 0)
    assigned = by_status.get("assigned", 0)
    reserved = by_status.get("reserved", 0)

    return {
        "total": total,
        "available": available,
        "assigned": assigned,
        "reserved": reserved,
        "by_status": by_status,
        "by_product": by_product,
        "by_state": by_state,
        "by_env": by_env,
        "deploy_env": DEPLOY_ENV,
    }


@router.post("")
async def add_did(body: AddDidRequest, admin: dict = Depends(require_admin)):
    """Manually add a single DID to inventory as 'available'. Admin only.

    The DID is stamped with this API instance's DEPLOY_ENV in allocated_env, so
    the environment that adds it owns it for routing. Use this to seed a
    sandbox-owned test DID (or a prod DID) that isn't sourced from Bandwidth.
    """
    e164 = body.did  # already normalized + validated to E.164 by AddDidRequest
    admin_user_id = int(admin["sub"])

    # Insert as available, owned by this environment. Never overwrite an existing
    # row (its ownership must be preserved) — 0 rows affected => already present.
    result = await db.execute(
        """
        INSERT INTO did_inventory (did, status, allocated_env, state, notes,
                                   created_at, updated_at)
        VALUES ($1, 'available', $2, $3, $4, NOW(), NOW())
        ON CONFLICT (did) DO NOTHING
        """,
        e164, DEPLOY_ENV, body.state, body.notes,
    )
    if result == "INSERT 0 0":
        raise HTTPException(
            status_code=409,
            detail=f"DID {e164} is already in inventory",
        )

    logger.info(
        "DID added to inventory: did=%s, env=%s, by_user=%d",
        e164, DEPLOY_ENV, admin_user_id,
    )

    row = await db.fetch_one(
        "SELECT id, did, status, allocated_env, state, notes "
        "FROM did_inventory WHERE did = $1",
        e164,
    )
    return dict(row)


@router.post("/sync")
async def sync_from_bandwidth(admin: dict = Depends(require_admin)):
    """Sync the Bandwidth TN inventory into did_inventory. Admin only.

    - New TNs from Bandwidth are inserted with status='available'
    - Existing TNs have their metadata (city/state/lata/rate_center) updated
    - TNs in our DB but no longer in Bandwidth are flagged (returned as 'removed')
    - Idempotent: safe to run multiple times
    """
    if not _credentials_configured():
        raise HTTPException(
            status_code=503,
            detail="Bandwidth API credentials not configured. "
                   "Set BANDWIDTH_API_CLIENT_ID and BANDWIDTH_API_CLIENT_SECRET.",
        )

    try:
        tns = await get_all_tns()
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    if not tns:
        return {"synced": 0, "inserted": 0, "updated": 0, "removed": []}

    # Build a set of E.164 DIDs from Bandwidth for comparison
    bw_dids: set[str] = set()
    bw_map: dict[str, dict] = {}
    for tn in tns:
        e164 = tn.get("fullNumber", "")
        if e164:
            bw_dids.add(e164)
            bw_map[e164] = tn

    # Get all DIDs currently in our inventory
    existing_rows = await db.fetch_all("SELECT did FROM did_inventory")
    existing_dids = {r["did"] for r in existing_rows}

    # New DIDs: in Bandwidth but not in our DB
    new_dids = bw_dids - existing_dids
    # Possibly removed: in our DB but not in Bandwidth
    removed_dids = existing_dids - bw_dids

    pool = await db.get_pool()
    inserted = 0
    updated = 0

    async with pool.acquire() as conn:
        async with conn.transaction():
            # Insert new DIDs
            if new_dids:
                insert_args = []
                for did in new_dids:
                    tn = bw_map[did]
                    insert_args.append((
                        did,
                        tn.get("city", "") or None,
                        tn.get("state", "") or None,
                        tn.get("lata", "") or None,
                        tn.get("rateCenter", "") or None,
                        DEPLOY_ENV,
                    ))
                await conn.executemany(
                    """
                    INSERT INTO did_inventory (did, city, state, lata, rate_center, status, allocated_env)
                    VALUES ($1, $2, $3, $4, $5, 'available', $6)
                    ON CONFLICT (did) DO NOTHING
                    """,
                    insert_args,
                )
                inserted = len(new_dids)

            # Update metadata for existing DIDs that are still in Bandwidth
            update_dids = existing_dids & bw_dids
            if update_dids:
                update_args = []
                for did in update_dids:
                    tn = bw_map[did]
                    update_args.append((
                        tn.get("city", "") or None,
                        tn.get("state", "") or None,
                        tn.get("lata", "") or None,
                        tn.get("rateCenter", "") or None,
                        did,
                    ))
                await conn.executemany(
                    """
                    UPDATE did_inventory
                       SET city = $1, state = $2, lata = $3, rate_center = $4,
                           updated_at = NOW()
                     WHERE did = $5
                    """,
                    update_args,
                )
                updated = len(update_dids)

    # Return removed DIDs as a warning (don't auto-delete; admin reviews)
    removed_list = sorted(removed_dids) if removed_dids else []

    # Reconcile product tables so assigned DIDs from rcf_numbers/api_dids/trunk_dids
    # are reflected in did_inventory (covers ported numbers not from Bandwidth)
    reconcile_result = await _reconcile_product_tables()

    logger.info(
        "Bandwidth sync complete: %d total, %d inserted, %d updated, %d removed from Bandwidth, %d reconciled from product tables",
        len(bw_dids), inserted, updated, len(removed_list), reconcile_result["reconciled"],
    )

    return {
        "synced": len(bw_dids),
        "inserted": inserted,
        "updated": updated,
        "removed": removed_list,
        "reconciled": reconcile_result["reconciled"],
        "reconciled_by_product": reconcile_result["by_product"],
    }


@router.post("/reconcile")
async def reconcile_product_tables(admin: dict = Depends(require_admin)):
    """Reconcile did_inventory with product tables. Admin only.

    Scans rcf_numbers, api_dids, and trunk_dids and upserts every assigned DID
    into did_inventory. Useful for initial setup or after manual DB changes,
    without needing Bandwidth API credentials.

    Idempotent: safe to run multiple times.
    """
    result = await _reconcile_product_tables()
    return {
        "status": "ok",
        "reconciled": result["reconciled"],
        "by_product": result["by_product"],
    }


@router.post("/{did}/assign")
async def assign_did(
    did: str,
    body: AssignRequest,
    admin: dict = Depends(require_admin),
):
    """Assign a DID to a customer for a specific product. Admin only.

    For RCF: also creates the rcf_numbers record.
    Changes status from 'available' (or 'reserved') to 'assigned'.
    """
    e164 = _normalize_did(did)
    admin_user_id = int(admin["sub"])

    # Verify customer exists and is active
    customer = await db.fetch_one(
        "SELECT id, name, status FROM customers WHERE id = $1",
        body.customer_id,
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    if customer["status"] != "active":
        raise HTTPException(status_code=400, detail="Customer is not active")

    # Verify DID exists in inventory and is assignable
    inv = await db.fetch_one(
        "SELECT id, status, customer_id FROM did_inventory WHERE did = $1",
        e164,
    )
    if not inv:
        raise HTTPException(status_code=404, detail=f"DID {e164} not found in inventory")
    if inv["status"] == "assigned":
        raise HTTPException(
            status_code=409,
            detail=f"DID {e164} is already assigned to customer_id={inv['customer_id']}",
        )
    if inv["status"] not in ("available", "reserved"):
        raise HTTPException(
            status_code=409,
            detail=f"DID {e164} has status '{inv['status']}' and cannot be assigned",
        )

    pool = await db.get_pool()
    product_ref_id = None

    async with pool.acquire() as conn:
        async with conn.transaction():
            # For RCF: create the rcf_numbers record
            if body.product_type == "rcf":
                try:
                    rcf_row = await conn.fetchrow(
                        """
                        INSERT INTO rcf_numbers (customer_id, did, name, forward_to, pass_caller_id, enabled, ring_timeout)
                        VALUES ($1, $2, $3, '', true, true, 30)
                        RETURNING id
                        """,
                        body.customer_id, e164, f"DID {e164}",
                    )
                    product_ref_id = rcf_row["id"]
                except Exception as e:
                    if "unique" in str(e).lower():
                        raise HTTPException(
                            status_code=409,
                            detail=f"DID {e164} already exists in rcf_numbers",
                        )
                    raise

            # Update did_inventory
            await conn.execute(
                """
                UPDATE did_inventory
                   SET customer_id = $1,
                       product_type = $2,
                       product_ref_id = $3,
                       status = 'assigned',
                       assigned_at = $4,
                       assigned_by = $5,
                       notes = $6,
                       updated_at = $4
                 WHERE did = $7
                """,
                body.customer_id,
                body.product_type,
                product_ref_id,
                datetime.now(timezone.utc),
                admin_user_id,
                body.notes,
                e164,
            )

    await _clear_release_request(e164)

    # Invalidate relevant caches
    await cache.cache_delete("bandwidth:tns")

    logger.info(
        "DID assigned: did=%s, customer=%s (%d), product=%s, by_user=%d",
        e164, customer["name"], body.customer_id, body.product_type, admin_user_id,
    )

    return {
        "status": "assigned",
        "did": e164,
        "customer_id": body.customer_id,
        "customer_name": customer["name"],
        "product_type": body.product_type,
        "product_ref_id": product_ref_id,
    }


@router.post("/{did}/unassign")
async def unassign_did(
    did: str,
    body: UnassignRequest = UnassignRequest(),
    admin: dict = Depends(require_admin),
):
    """Unassign a DID from a customer. Admin only.

    Removes the product record (rcf_numbers, etc.) and sets status back to 'available'.
    """
    e164 = _normalize_did(did)
    admin_user_id = int(admin["sub"])

    # Verify DID is currently assigned
    inv = await db.fetch_one(
        "SELECT id, status, customer_id, product_type, product_ref_id FROM did_inventory WHERE did = $1",
        e164,
    )
    if not inv:
        raise HTTPException(status_code=404, detail=f"DID {e164} not found in inventory")
    if inv["status"] not in ("assigned", "reserved"):
        raise HTTPException(
            status_code=409,
            detail=f"DID {e164} has status '{inv['status']}' and is not currently assigned",
        )

    pool = await db.get_pool()

    async with pool.acquire() as conn:
        async with conn.transaction():
            # Remove the product record based on product_type
            product_type = inv["product_type"]
            if product_type == "rcf":
                await conn.execute("DELETE FROM rcf_numbers WHERE did = $1", e164)
            elif product_type == "api":
                await conn.execute("DELETE FROM api_dids WHERE did = $1", e164)
            elif product_type == "trunk":
                await conn.execute("DELETE FROM trunk_dids WHERE did = $1", e164)
            elif product_type == "voicemail":
                await conn.execute(
                    "DELETE FROM voicemail_box_bindings "
                    "WHERE binding_type = 'dedicated_did' AND did = $1",
                    e164,
                )
            # A Build-a-Bot binding never outlives the customer's ownership
            # of the number, whatever product type it was assigned under. A
            # live bot left without its number goes back to draft.
            await conn.execute(
                "UPDATE bots SET status = 'draft', updated_at = NOW() "
                "WHERE status = 'live' AND id IN "
                "(SELECT bot_id FROM bot_numbers WHERE did = $1::text)",
                e164,
            )
            await conn.execute("DELETE FROM bot_numbers WHERE did = $1::text", e164)

            # Reset did_inventory
            now = datetime.now(timezone.utc)
            await conn.execute(
                """
                UPDATE did_inventory
                   SET customer_id = NULL,
                       product_type = NULL,
                       product_ref_id = NULL,
                       status = 'available',
                       assigned_at = NULL,
                       assigned_by = NULL,
                       notes = $1,
                       updated_at = $2
                 WHERE did = $3
                """,
                body.notes,
                now,
                e164,
            )

    await _clear_release_request(e164)

    # Invalidate caches
    if inv["product_type"] == "rcf":
        await cache.invalidate_rcf_cache(e164)
    await cache.cache_delete("bandwidth:tns")

    logger.info(
        "DID unassigned: did=%s, was_customer=%s, was_product=%s, by_user=%d",
        e164, inv["customer_id"], inv["product_type"], admin_user_id,
    )

    return {
        "status": "unassigned",
        "did": e164,
        "previous_customer_id": inv["customer_id"],
        "previous_product_type": inv["product_type"],
    }


@router.post("/{did}/allocation")
async def set_did_allocation(
    did: str,
    body: AllocationRequest,
    admin: dict = Depends(require_admin),
):
    """Change a DID's owning environment (did_inventory.allocated_env). Admin only.

    allocated_env tags which environment OWNS a DID for routing (prod/sandbox/
    reserved) and is consulted by the RCF allocation guard. This mutates
    ownership on the PRIMARY.

    Split-brain guard: if inventory on this box is read from a shared
    source-of-truth replica (INVENTORY_READ_URL set), writing allocated_env to
    the local primary would be silently shadowed by the replica-backed reads/
    guard. We refuse (409) rather than mislead — change ownership on the source
    environment instead.
    """
    e164 = _normalize_did(did)
    admin_user_id = int(admin["sub"])

    if db.inventory_is_separate():
        raise HTTPException(
            status_code=409,
            detail=(
                "Inventory on this environment is read from a shared "
                "source-of-truth replica; change DID ownership on the source "
                "environment, not here."
            ),
        )

    # Look up the DID on the PRIMARY (this is a write path — do NOT use the
    # inventory read pool).
    inv = await db.fetch_one(
        "SELECT id, status, allocated_env FROM did_inventory WHERE did = $1",
        e164,
    )
    if not inv:
        raise HTTPException(status_code=404, detail=f"DID {e164} not found in inventory")

    old_env = inv["allocated_env"]

    await db.execute(
        "UPDATE did_inventory SET allocated_env = $1, updated_at = NOW() WHERE did = $2",
        body.allocated_env, e164,
    )

    logger.info(
        "DID allocation changed: did=%s %s -> %s by_user=%d",
        e164, old_env, body.allocated_env, admin_user_id,
    )

    row = await db.fetch_one(
        "SELECT id, did, status, allocated_env, customer_id, product_type, state "
        "FROM did_inventory WHERE did = $1",
        e164,
    )
    return dict(row)


# ---------------------------------------------------------------------------
# Customer-facing endpoints
# ---------------------------------------------------------------------------

@router.get("/available")
async def get_available(
    user: dict = Depends(get_current_user),
    state: Optional[str] = Query(None, description="Filter by state"),
    city: Optional[str] = Query(None, description="Filter by city"),
    area_code: Optional[str] = Query(None, description="Filter by area code (3 digits)"),
    search: Optional[str] = Query(None, description="DID substring search"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Browse available DIDs. Accessible by any authenticated user.

    Reads ``did_inventory`` only. In replica mode (INVENTORY_READ_URL set) the
    inventory is shared between environments, so only numbers allocated to
    THIS environment are offered."""
    query = """
        SELECT did, city, state, rate_center,
               COUNT(*) OVER() AS total_count
          FROM did_inventory
         WHERE status = 'available'
    """
    values = []
    idx = 1

    if db.inventory_is_separate():
        query += f" AND allocated_env = ${idx}"
        values.append(DEPLOY_ENV)
        idx += 1

    if state is not None:
        query += f" AND state = ${idx}"
        values.append(state)
        idx += 1

    if city is not None:
        query += f" AND city ILIKE ${idx}"
        values.append(f"%{city}%")
        idx += 1

    if area_code is not None:
        # Area code is the 3 digits after +1 in E.164
        query += f" AND did LIKE ${idx}"
        values.append(f"+1{area_code}%")
        idx += 1

    if search is not None:
        query += f" AND did LIKE ${idx}"
        values.append(f"%{search}%")
        idx += 1

    query += f" ORDER BY did LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    # Read-only: inventory/ownership reads go to the inventory pool.
    rows = await db.fetch_all_inventory(query, *values)
    total = rows[0]["total_count"] if rows else 0

    items = []
    for r in rows:
        items.append({
            "did": r["did"],
            "city": r["city"],
            "state": r["state"],
            "rate_center": r["rate_center"],
        })

    return {"items": items, "total": total, "limit": limit, "offset": offset}


# did_inventory.release_requested_at arrives with init/46_did_release_request.sql,
# which is applied by hand on an existing database. True is cached for good; a
# False answer is re-checked after a minute so applying the script later needs
# no API restart.
_release_columns = {"present": False, "checked_at": 0.0}
_RELEASE_COLUMNS_RECHECK_SECONDS = 60.0


async def _has_release_columns() -> bool:
    import time
    if _release_columns["present"]:
        return True
    now = time.monotonic()
    if _release_columns["checked_at"] and \
            now - _release_columns["checked_at"] < _RELEASE_COLUMNS_RECHECK_SECONDS:
        return False
    try:
        row = await db.fetch_one(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'did_inventory' "
            "AND column_name = 'release_requested_at'"
        )
        _release_columns["present"] = row is not None
    except Exception:
        logger.debug("release-request column probe failed", exc_info=True)
        _release_columns["present"] = False
    _release_columns["checked_at"] = now
    return _release_columns["present"]


@router.get("/my")
async def get_my_numbers(
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get all DIDs assigned to the current user's customer. Any authenticated user.

    Each row: ``did, product_type, status, city, state, assigned_at, notes,
    customer_id, customer_name, release_requested_at`` (the last is the time
    the customer asked for the number to be released, or null).

    Uses a UNION query so that even if did_inventory hasn't been synced/reconciled
    yet, customers still see their real numbers from the product tables
    (rcf_numbers, api_dids, trunk_dids).

    ALWAYS reads the PRIMARY. "My numbers" are this environment's tenant rows
    (customers, rcf_numbers, api_dids, trunk_dids, and the local ownership in
    did_inventory); on a shared inventory replica the same customer id belongs
    to a DIFFERENT environment's customer, so joining tenant tables there
    would show one customer another customer's numbers.
    """
    # ``release_requested_at`` (init/46) is included when the column exists;
    # on a database where that script is not applied yet the key is still
    # present and null, so the response shape never changes.
    release_col = (
        "d.release_requested_at" if await _has_release_columns() else "NULL::timestamptz"
    )

    customer_id = customer_filter
    if customer_id is None:
        # Admin: show all assigned DIDs from did_inventory + product tables
        # (primary — see the docstring).
        rows = await db.fetch_all(
            f"""
            SELECT did, product_type, status, city, state,
                   assigned_at, notes, customer_id, customer_name,
                   release_requested_at
              FROM (
                SELECT d.did, d.product_type, d.status, d.city, d.state,
                       d.assigned_at, d.notes, d.customer_id,
                       c.name AS customer_name,
                       {release_col} AS release_requested_at
                  FROM did_inventory d
                  LEFT JOIN customers c ON d.customer_id = c.id
                 WHERE d.status IN ('assigned', 'reserved')
                UNION
                SELECT r.did, 'rcf' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       r.created_at AS assigned_at, NULL AS notes,
                       r.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM rcf_numbers r
                  JOIN customers c ON r.customer_id = c.id
                 WHERE r.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.status IN ('assigned', 'reserved'))
                UNION
                SELECT a.did, 'api' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       a.created_at AS assigned_at, NULL AS notes,
                       a.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM api_dids a
                  JOIN customers c ON a.customer_id = c.id
                 WHERE a.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.status IN ('assigned', 'reserved'))
                UNION
                SELECT td.did, 'trunk' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       t.created_at AS assigned_at, NULL AS notes,
                       t.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM trunk_dids td
                  JOIN sip_trunks t ON td.trunk_id = t.id
                  JOIN customers c ON t.customer_id = c.id
                 WHERE td.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.status IN ('assigned', 'reserved'))
              ) combined
             ORDER BY did
             LIMIT 500
            """
        )
    else:
        rows = await db.fetch_all(
            f"""
            SELECT did, product_type, status, city, state,
                   assigned_at, notes, customer_id, customer_name,
                   release_requested_at
              FROM (
                SELECT d.did, d.product_type, d.status, d.city, d.state,
                       d.assigned_at, d.notes, d.customer_id,
                       c.name AS customer_name,
                       {release_col} AS release_requested_at
                  FROM did_inventory d
                  LEFT JOIN customers c ON d.customer_id = c.id
                 WHERE d.customer_id = $1
                   AND d.status IN ('assigned', 'reserved')
                UNION
                SELECT r.did, 'rcf' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       r.created_at AS assigned_at, NULL AS notes,
                       r.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM rcf_numbers r
                  JOIN customers c ON r.customer_id = c.id
                 WHERE r.customer_id = $1
                   AND r.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.customer_id = $1)
                UNION
                SELECT a.did, 'api' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       a.created_at AS assigned_at, NULL AS notes,
                       a.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM api_dids a
                  JOIN customers c ON a.customer_id = c.id
                 WHERE a.customer_id = $1
                   AND a.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.customer_id = $1)
                UNION
                SELECT td.did, 'trunk' AS product_type, 'assigned' AS status,
                       NULL AS city, NULL AS state,
                       t.created_at AS assigned_at, NULL AS notes,
                       t.customer_id,
                       c.name AS customer_name,
                       NULL::timestamptz AS release_requested_at
                  FROM trunk_dids td
                  JOIN sip_trunks t ON td.trunk_id = t.id
                  JOIN customers c ON t.customer_id = c.id
                 WHERE t.customer_id = $1
                   AND td.did NOT IN (
                       SELECT di.did FROM did_inventory di
                        WHERE di.customer_id = $1)
              ) combined
             ORDER BY did
            """,
            customer_id,
        )

    return [dict(r) for r in rows]


#: A customer may hold at most this many pending (reserved) number requests.
MAX_RESERVED_PER_CUSTOMER = number_ownership.MAX_RESERVED_PER_CUSTOMER


@router.post("/{did}/request")
async def request_number(
    did: str,
    body: NumberRequest,
    user: dict = Depends(get_current_user),
):
    """Customer requests a number (contract C6). The row becomes ``reserved``.

    Body: ``{"product_type": "rcf"|"api"|"trunk"|"voicemail", "notes"?: str}``.
    The customer must have that product (403 ``product_not_enabled``
    otherwise — the same rule as the product's own routes).

    A reserved number is a REQUEST: it cannot be used by any product until an
    administrator assigns it (``status = 'assigned'``, via /assign). The UI
    shows it as "Pending approval". A customer may hold at most
    ``MAX_RESERVED_PER_CUSTOMER`` pending requests (429 beyond that).
    """
    e164 = _normalize_did(did)
    if not E164_PATTERN.match(e164):
        raise HTTPException(status_code=422, detail="Not a valid phone number")
    user_id = int(user["sub"])
    customer_id = user.get("customer_id")

    if customer_id is None:
        raise HTTPException(
            status_code=400,
            detail="User is not associated with a customer account",
        )
    # A request is a customer's action. A platform administrator assigns
    # numbers with /assign, whether or not they have a home customer.
    if user.get("role") == "admin":
        raise HTTPException(
            status_code=400,
            detail="Administrators assign numbers directly instead of requesting them",
        )
    customer_id = int(customer_id)

    # The number is requested FOR a product, so the customer must have that
    # product (the same predicate as the product's own gate).
    entitlements = await get_customer_entitlements(customer_id)
    if not _PRODUCT_ENTITLEMENT[body.product_type](entitlements):
        raise HTTPException(status_code=403, detail=PRODUCT_NOT_ENABLED)

    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await number_ownership.reserve_number(
                conn, e164, customer_id, body.product_type, user_id,
                body.notes or f"Requested by user {user.get('email', user_id)}",
            )

    logger.info(
        "DID requested: did=%s, customer_id=%s, product=%s, user=%d",
        e164, customer_id, body.product_type, user_id,
    )

    return {
        "status": "reserved",
        "did": e164,
        "customer_id": customer_id,
        "product_type": body.product_type,
        "message": "Number reserved. An administrator will review and complete the assignment.",
    }


# ---------------------------------------------------------------------------
# Release request (customer asks; an administrator releases)
# ---------------------------------------------------------------------------

async def _clear_release_request(e164: str) -> None:
    """Best-effort: a number that was just assigned or unassigned has no
    pending release request any more. Tolerates a database that does not have
    the columns yet (init/46_did_release_request.sql not applied)."""
    try:
        await db.execute(
            "UPDATE did_inventory SET release_requested_at = NULL, release_requested_by = NULL "
            "WHERE did = $1::text AND release_requested_at IS NOT NULL",
            e164,
        )
    except Exception:
        logger.debug("release-request columns not available; nothing cleared", exc_info=True)


@router.post("/{did}/release-request", status_code=202)
async def request_number_release(
    did: str,
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Ask for a number to be released. → 202 ``{"status": "release_requested"}``.

    * Writer role (a ``readonly`` login is refused by the router gate).
    * The number must be ASSIGNED to the caller's customer; anything else
      (another customer's, reserved, unknown) is 404 — existence is not leaked.
    * It does NOT unassign anything. The number keeps working; the request is
      recorded on the inventory row (``release_requested_at`` /
      ``release_requested_by``) for an administrator, who releases the number
      with ``POST /numbers/{did}/unassign``.
    * Idempotent: asking again keeps the first request time and still
      returns 202.

    Response: ``{"status": "release_requested", "did": "+1…",
    "release_requested_at": "<timestamp>"}``.
    """
    e164 = _normalize_did(did)
    if not E164_PATTERN.match(e164):
        raise HTTPException(status_code=422, detail="Not a valid phone number")
    user_id = int(user["sub"])

    try:
        row = await db.fetch_one(
            """
            UPDATE did_inventory
               SET release_requested_at = COALESCE(release_requested_at, NOW()),
                   release_requested_by = COALESCE(release_requested_by, $3::int),
                   updated_at = NOW()
             WHERE did = $1::text
               AND status = 'assigned'
               AND customer_id IS NOT NULL
               AND ($2::int IS NULL OR customer_id = $2::int)
            RETURNING did, release_requested_at
            """,
            e164, customer_filter, user_id,
        )
    except Exception as exc:
        # asyncpg UndefinedColumnError: init/46_did_release_request.sql is not
        # applied on this database yet.
        if type(exc).__name__ == "UndefinedColumnError":
            logger.error("release-request: did_inventory.release_requested_at is missing "
                         "(apply docker/postgres/init/46_did_release_request.sql)")
            raise HTTPException(status_code=503,
                                detail="Release requests are not available yet")
        raise
    if not row:
        raise HTTPException(status_code=404, detail="Number not found")

    logger.info("DID release requested: did=%s by_user=%d", e164, user_id)
    return {
        "status": "release_requested",
        "did": row["did"],
        "release_requested_at": row["release_requested_at"],
    }
