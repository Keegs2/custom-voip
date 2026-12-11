"""API DID management endpoints.

Multi-tenant: every read/write is scoped to the caller's customer_id. Admins
(customer_filter=None) may operate across customers and may target an explicit
customer via the create payload / list filter.
"""
import re

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, field_validator
from typing import Optional
from db import database as db
from auth.dependencies import get_current_user, get_customer_filter
from services import hosted_flows
from services import number_ownership
from services.tenant_redaction import redact_customer_fields
from services.validators import UnsafeValueError, validate_callback_url

router = APIRouter()

_DID_RE = re.compile(r"^\+?[0-9]{3,20}\Z", re.ASCII)


def _validate_did(v: str) -> str:
    v = (v or "").strip()
    if not _DID_RE.match(v):
        raise ValueError("did must be a phone number (digits, optionally starting with +)")
    return v


class APIDIDCreate(BaseModel):
    customer_id: int
    did: str
    voice_url: str
    status_callback: Optional[str] = None

    @field_validator("did")
    @classmethod
    def _did_ok(cls, v: str) -> str:
        return _validate_did(v)

    # C4 (write time): these values reach FreeSWITCH (the voice engine fetches
    # voice_url; both are set as channel variables), so they must be clean
    # http(s) URLs with none of , { } ' " ` | or whitespace.
    @field_validator("voice_url")
    @classmethod
    def _voice_url_ok(cls, v: str) -> str:
        return validate_callback_url(v, "voice_url", required=True)

    @field_validator("status_callback")
    @classmethod
    def _status_callback_ok(cls, v: Optional[str]) -> Optional[str]:
        return validate_callback_url(v, "status_callback")


class APIDIDUpdate(BaseModel):
    voice_url: Optional[str] = None
    status_callback: Optional[str] = None
    enabled: Optional[bool] = None

    @field_validator("voice_url")
    @classmethod
    def _voice_url_ok(cls, v: Optional[str]) -> Optional[str]:
        return validate_callback_url(v, "voice_url")

    @field_validator("status_callback")
    @classmethod
    def _status_callback_ok(cls, v: Optional[str]) -> Optional[str]:
        return validate_callback_url(v, "status_callback")


async def _check_url_target(url: Optional[str], field: str, customer_id: int,
                            is_admin: bool) -> None:
    """A webhook URL that addresses this API's internal base is fetched by
    FreeSWITCH WITH the ingest secret, so it may only be this customer's own
    hosted flow. Tenants may not point a number at a loopback /
    private host at all. 422 otherwise."""
    if not url:
        return
    if "/v2/flow-doc/" in url:
        raise HTTPException(status_code=422, detail=f"{field} is not allowed")
    if hosted_flows.is_internal_url(url):
        flow_id = hosted_flows.hosted_flow_id(url)
        row = None
        if flow_id is not None:
            row = await db.fetch_one(
                "SELECT customer_id FROM ivr_flows WHERE id = $1::int", flow_id
            )
        if not row or int(row["customer_id"]) != int(customer_id):
            raise HTTPException(
                status_code=422,
                detail=f"{field} must be a public URL or one of this account's hosted flows",
            )
        return
    if is_admin:
        return
    try:
        hosted_flows.assert_public_customer_url(url, field)
    except UnsafeValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _shown(row) -> dict:
    """A number as these legacy routes show it. The voice URL of a number that
    runs a Programmable Voice flow is the platform's own address (written by
    the server, see ``pv/flows``): it is never shown."""
    out = dict(row)
    if "/v2/flow-doc/" in (out.get("voice_url") or ""):
        out["voice_url"] = None
    return out


async def _get_owned_did(did: str, customer_filter: int | None) -> dict:
    """Fetch an API DID enforcing tenant isolation. 404 if it does not exist OR
    belongs to another customer (do not leak existence cross-tenant)."""
    row = await db.fetch_one(
        "SELECT id, did, customer_id, voice_url, status_callback, enabled FROM api_dids WHERE did = $1",
        did,
    )
    if not row:
        raise HTTPException(status_code=404, detail="API DID not found")
    if customer_filter is not None and row["customer_id"] != customer_filter:
        raise HTTPException(status_code=404, detail="API DID not found")
    return dict(row)


@router.get("")
async def list_api_dids(
    customer_id: Optional[int] = None,
    enabled: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List API DIDs. Non-admins are scoped to their own customer."""
    query = """
        SELECT a.id, a.did, a.customer_id, a.voice_url, a.status_callback,
               a.enabled, a.created_at, c.name as customer_name
        FROM api_dids a
        JOIN customers c ON a.customer_id = c.id
        WHERE 1=1
    """
    values = []
    idx = 1

    # Enforce tenant scoping for non-admins; admins may filter by customer_id.
    if customer_filter is not None:
        query += f" AND a.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1
    elif customer_id is not None:
        query += f" AND a.customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    if enabled is not None:
        query += f" AND a.enabled = ${idx}"
        values.append(enabled)
        idx += 1

    query += f" ORDER BY a.created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    results = await db.fetch_all(query, *values)
    return [_shown(r) for r in results]


@router.post("")
async def create_api_did(
    api_did: APIDIDCreate,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Create a new API DID. Non-admins may only create within their own
    customer; the payload's customer_id is forced to the caller's."""
    customer_id = api_did.customer_id
    if customer_filter is not None:
        # Non-admin: ignore any attempt to target another customer.
        customer_id = customer_filter

    # Verify customer exists and is active
    customer = await db.fetch_one(
        "SELECT id, status FROM customers WHERE id = $1",
        customer_id,
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    if customer["status"] != "active":
        raise HTTPException(status_code=400, detail="Customer is not active")

    # SEC-3 (DID-claim IDOR) + contract C6: the DID must be ASSIGNED to this
    # customer in did_inventory before it can be wired to an API voice app. A
    # number the customer merely REQUESTED (status 'reserved', pending an
    # administrator's approval) cannot be used. Without this gate a tenant could
    # claim another tenant's (or an unallocated) DID and intercept its calls /
    # spoof its caller ID. An admin may provision a DID that is not yet in
    # inventory, but may NOT attach one that is not assigned to the customer.
    is_admin = customer_filter is None
    await number_ownership.require_assigned(api_did.did, customer_id, is_admin=is_admin)

    await _check_url_target(api_did.voice_url, "voice_url", customer_id, is_admin)
    await _check_url_target(api_did.status_callback, "status_callback", customer_id, is_admin)

    try:
        result = await db.fetch_one(
            """
            INSERT INTO api_dids (customer_id, did, voice_url, status_callback)
            VALUES ($1::int, $2::text, $3::text, $4::text)
            RETURNING id, did, customer_id, voice_url, status_callback, enabled, created_at
            """,
            customer_id, api_did.did, api_did.voice_url, api_did.status_callback
        )
        return _shown(result)
    except Exception as e:
        if "unique" in str(e).lower():
            raise HTTPException(status_code=409, detail="DID already exists")
        raise


@router.get("/{did}")
async def get_api_did(
    did: str,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get API DID by DID number (tenant-scoped)."""
    # Ownership gate first (404 cross-tenant), then enrich.
    await _get_owned_did(did, customer_filter)
    result = await db.fetch_one(
        """
        SELECT a.id, a.customer_id, a.did, a.voice_url, a.fallback_url,
               a.status_callback, a.voice_method, a.enabled, a.created_at,
               c.name as customer_name, c.traffic_grade
        FROM api_dids a
        JOIN customers c ON a.customer_id = c.id
        WHERE a.did = $1
        """,
        did
    )
    if not result:
        raise HTTPException(status_code=404, detail="API DID not found")
    if customer_filter is not None:
        # C6: the internal routing grade is never returned to a tenant.
        return _shown(redact_customer_fields(result))
    return _shown(result)


@router.put("/{did}")
async def update_api_did(
    did: str,
    api_did: APIDIDUpdate,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Update API DID settings (tenant-scoped)."""
    # Ownership gate first so a non-owner gets 404, not a silent update.
    owned = await _get_owned_did(did, customer_filter)
    is_admin = customer_filter is None

    data = api_did.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    await _check_url_target(data.get("voice_url"), "voice_url", owned["customer_id"], is_admin)
    await _check_url_target(data.get("status_callback"), "status_callback",
                            owned["customer_id"], is_admin)

    casts = {"voice_url": "::text", "status_callback": "::text", "enabled": "::bool"}
    updates = []
    values = []
    idx = 1
    for field, value in data.items():
        updates.append(f"{field} = ${idx}{casts[field]}")
        values.append(value)
        idx += 1

    values.append(did)
    values.append(owned["customer_id"])
    query = f"""
        UPDATE api_dids SET {', '.join(updates)}
        WHERE did = ${idx}::text AND customer_id = ${idx + 1}::int
        RETURNING id, did, voice_url, status_callback, enabled
    """

    result = await db.fetch_one(query, *values)
    if not result:
        raise HTTPException(status_code=404, detail="API DID not found")
    return _shown(result)


@router.delete("/{did}")
async def delete_api_did(
    did: str,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Delete an API DID (tenant-scoped)."""
    owned = await _get_owned_did(did, customer_filter)
    result = await db.execute(
        "DELETE FROM api_dids WHERE did = $1::text AND customer_id = $2::int",
        did, owned["customer_id"],
    )

    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="API DID not found")
    return {"status": "deleted", "did": did}
