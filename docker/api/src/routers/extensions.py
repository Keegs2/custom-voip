"""Extension management endpoints for UCaaS.

Extensions map users to phone extensions within a customer account.
Includes directory listing with presence status for BLF/contacts.
"""
import re
import logging
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import datetime

# E.164 format: + followed by 1-15 digits (ITU-T E.164)
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")

from db import database as db
from auth.dependencies import get_current_user, require_admin, get_customer_filter
from services import number_ownership
from services import sip_credentials

# A forward destination reaches the FreeSWITCH dial string, so it is digits
# only (an extension or an E.164 / NANP number) — contract C4.
_FORWARD_RE = re.compile(r"^\+?[0-9]{2,15}\Z", re.ASCII)
# Display names become a channel variable and directory XML: no characters
# FreeSWITCH expands or splits on.
_DISPLAY_NAME_FORBIDDEN = set("${}`|[],;<>\"'\\")


def _validate_forward(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = v.strip()
    if v == "":
        return ""
    if not _FORWARD_RE.match(v):
        raise ValueError("Forward destination must be digits (optionally starting with +)")
    return v


def _validate_display_name(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = v.strip()
    if len(v) > 64:
        raise ValueError("Display name is too long (max 64 characters)")
    if any(ch in _DISPLAY_NAME_FORBIDDEN or ord(ch) < 32 or ord(ch) == 127 for ch in v):
        raise ValueError("Display name contains characters that are not allowed")
    return v

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class ExtensionCreate(BaseModel):
    extension: str
    customer_id: int
    user_id: Optional[int] = None
    display_name: Optional[str] = None
    assigned_did: Optional[str] = None
    voicemail_enabled: bool = True
    # No shared default: when omitted the API generates a random 6-digit PIN.
    voicemail_pin: Optional[str] = None
    dnd: bool = False
    forward_on_busy: Optional[str] = None
    forward_on_no_answer: Optional[str] = None
    forward_timeout: int = 30

    @field_validator("extension")
    @classmethod
    def validate_extension(cls, v: str) -> str:
        if not v.isdigit() or len(v) < 2 or len(v) > 10:
            raise ValueError("Extension must be 2-10 digits")
        return v

    @field_validator("assigned_did")
    @classmethod
    def validate_assigned_did(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not _E164_RE.match(v):
            raise ValueError(
                "assigned_did must be in E.164 format (e.g. +17745551234)"
            )
        return v

    @field_validator("voicemail_pin")
    @classmethod
    def validate_pin(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if not v.isdigit() or len(v) < 4 or len(v) > 10:
            raise ValueError("Voicemail PIN must be 4-10 digits")
        return v

    @field_validator("forward_timeout")
    @classmethod
    def validate_timeout(cls, v: int) -> int:
        if v < 5 or v > 120:
            raise ValueError("Forward timeout must be between 5 and 120 seconds")
        return v

    @field_validator("forward_on_busy", "forward_on_no_answer")
    @classmethod
    def validate_forward(cls, v: Optional[str]) -> Optional[str]:
        return _validate_forward(v) or None

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v: Optional[str]) -> Optional[str]:
        return _validate_display_name(v)


class ExtensionUpdate(BaseModel):
    user_id: Optional[int] = None
    display_name: Optional[str] = None
    assigned_did: Optional[str] = None
    voicemail_enabled: Optional[bool] = None
    voicemail_pin: Optional[str] = None
    dnd: Optional[bool] = None
    forward_on_busy: Optional[str] = None
    forward_on_no_answer: Optional[str] = None
    forward_timeout: Optional[int] = None
    status: Optional[str] = None

    @field_validator("assigned_did")
    @classmethod
    def validate_assigned_did(cls, v: Optional[str]) -> Optional[str]:
        # Allow explicit empty string to clear the DID
        if v is not None and v != "" and not _E164_RE.match(v):
            raise ValueError(
                "assigned_did must be in E.164 format (e.g. +17745551234)"
            )
        # Normalise empty string to None so the DB stores NULL
        if v == "":
            return None
        return v

    @field_validator("voicemail_pin")
    @classmethod
    def validate_pin(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not v.isdigit() or len(v) < 4 or len(v) > 10):
            raise ValueError("Voicemail PIN must be 4-10 digits")
        return v

    @field_validator("forward_timeout")
    @classmethod
    def validate_timeout(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and (v < 5 or v > 120):
            raise ValueError("Forward timeout must be between 5 and 120 seconds")
        return v

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ("active", "disabled"):
            raise ValueError("Status must be 'active' or 'disabled'")
        return v

    @field_validator("forward_on_busy", "forward_on_no_answer")
    @classmethod
    def validate_forward(cls, v: Optional[str]) -> Optional[str]:
        # "" clears the forward (stored NULL).
        out = _validate_forward(v)
        return None if out == "" else out

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v: Optional[str]) -> Optional[str]:
        return _validate_display_name(v)


#: Fields a tenant user may change on THEIR OWN extension. Everything else
#: (who the extension belongs to, its number, its status) is administration.
#: ``sip_password`` is not updatable through PUT by anyone (contract C1).
_SELF_SERVICE_FIELDS = frozenset({
    "display_name", "dnd", "forward_on_busy", "forward_on_no_answer",
    "forward_timeout", "voicemail_enabled", "voicemail_pin",
})

_UPDATE_CASTS = {
    "user_id": "::int", "display_name": "::text", "assigned_did": "::text",
    "voicemail_enabled": "::bool", "voicemail_pin": "::text", "dnd": "::bool",
    "forward_on_busy": "::text", "forward_on_no_answer": "::text",
    "forward_timeout": "::int", "status": "::text",
}


async def _require_customer_user(user_id: int, customer_id: int) -> None:
    """The user an extension of ``customer_id`` is linked to must belong to
    that customer, or be a platform administrator whose home customer it is:
    in both cases ``users.customer_id`` is the extension's customer (400
    otherwise). An administrator without a home customer is linked only
    through ``POST /extensions/staff-extension``."""
    user_row = await db.fetch_one(
        "SELECT id, customer_id FROM users WHERE id = $1::int", user_id
    )
    if not user_row:
        raise HTTPException(status_code=400, detail="User not found")
    if user_row["customer_id"] != customer_id:
        raise HTTPException(
            status_code=400,
            detail="User does not belong to the specified customer",
        )


async def _require_assignable_did(did: str, customer_id: int,
                                  exclude_extension_id: int | None = None) -> None:
    """An extension's caller ID must be an inventory number ASSIGNED to the
    extension's customer (a merely requested/reserved number, another
    customer's number, or a number that is not in inventory is refused), and
    it may be on only one extension."""
    await number_ownership.require_assigned(did, customer_id, is_admin=False)
    did_conflict = await db.fetch_one(
        "SELECT id, extension FROM extensions WHERE assigned_did = $1::text "
        "AND ($2::int IS NULL OR id <> $2::int)",
        did, exclude_extension_id,
    )
    if did_conflict:
        raise HTTPException(
            status_code=409,
            detail=f"DID {did} is already assigned to extension {did_conflict['extension']}",
        )


class AutoProvisionRequest(BaseModel):
    customer_id: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _apply_customer_filter(
    query: str,
    values: list,
    idx: int,
    customer_filter: int | None,
) -> tuple[str, list, int]:
    """Append a customer_id WHERE clause if the user is not an admin."""
    if customer_filter is not None:
        query += f" AND e.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1
    return query, values, idx


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("")
async def list_extensions(
    customer_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = Query(default=100, le=500),
    offset: int = 0,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List extensions with user name and presence status.

    Non-admin users are automatically scoped to their own customer.
    """
    query = """
        SELECT e.id, e.extension, e.user_id, e.customer_id, e.display_name,
               e.assigned_did,
               e.voicemail_enabled, e.dnd, e.forward_on_busy, e.forward_on_no_answer,
               e.forward_timeout, e.status, e.created_at,
               u.name AS user_name, u.email AS user_email,
               COALESCE(
                   CASE WHEN p.updated_at > NOW() - INTERVAL '60 seconds'
                   THEN p.status ELSE 'offline' END,
                   'offline'
               ) AS presence_status,
               p.status_message AS presence_message
        FROM extensions e
        LEFT JOIN users u ON e.user_id = u.id
        LEFT JOIN presence_status p ON e.user_id = p.user_id
        WHERE 1=1
    """
    values: list = []
    idx = 1

    # Enforce customer scoping for non-admins
    query, values, idx = _apply_customer_filter(query, values, idx, customer_filter)

    # Optional filters
    if customer_id is not None:
        # Admin can explicitly filter by customer_id
        query += f" AND e.customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    if status is not None:
        query += f" AND e.status = ${idx}"
        values.append(status)
        idx += 1

    query += f" ORDER BY e.extension ASC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    rows = await db.fetch_all(query, *values)
    return [dict(r) for r in rows]


@router.get("/directory")
async def extension_directory(
    customer_id: Optional[int] = Query(None, description="Filter by customer (admin only)"),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List all extensions with presence status for BLF / contacts directory.

    Returns a compact list optimised for phone displays and soft-key panels.
    Admins can pass customer_id to scope results to a single customer.
    """
    query = """
        SELECT e.id, e.user_id, e.extension, e.display_name,
               e.assigned_did,
               u.name AS user_name,
               c.name AS customer_name,
               COALESCE(
                   CASE WHEN p.updated_at > NOW() - INTERVAL '60 seconds'
                   THEN p.status ELSE 'offline' END,
                   'offline'
               ) AS presence_status,
               p.status_message AS presence_message,
               e.dnd
        FROM extensions e
        LEFT JOIN users u ON e.user_id = u.id
        LEFT JOIN customers c ON e.customer_id = c.id
        LEFT JOIN presence_status p ON e.user_id = p.user_id
        WHERE e.status = 'active'
    """
    values: list = []
    idx = 1

    if customer_filter is not None:
        query += f" AND e.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1
    elif customer_id is not None:
        # Admin with explicit customer_id filter
        query += f" AND e.customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    query += " ORDER BY e.extension ASC"

    rows = await db.fetch_all(query, *values)
    return [dict(r) for r in rows]


@router.get("/{extension_id}")
async def get_extension(
    extension_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get a single extension with full details.

    Credentials are never part of a read: neither the voicemail PIN nor the
    SIP password is returned (contract C1)."""
    query = """
        SELECT e.id, e.extension, e.user_id, e.customer_id, e.display_name,
               e.assigned_did,
               e.voicemail_enabled, e.dnd,
               e.forward_on_busy, e.forward_on_no_answer, e.forward_timeout,
               e.status, e.created_at,
               u.name AS user_name, u.email AS user_email,
               COALESCE(
                   CASE WHEN p.updated_at > NOW() - INTERVAL '60 seconds'
                   THEN p.status ELSE 'offline' END,
                   'offline'
               ) AS presence_status,
               p.status_message AS presence_message
        FROM extensions e
        LEFT JOIN users u ON e.user_id = u.id
        LEFT JOIN presence_status p ON e.user_id = p.user_id
        WHERE e.id = $1
    """
    values: list = [extension_id]
    idx = 2

    if customer_filter is not None:
        query += f" AND e.customer_id = ${idx}"
        values.append(customer_filter)

    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="Extension not found")
    return dict(row)


@router.post("", status_code=201)
async def create_extension(
    body: ExtensionCreate,
    admin: dict = Depends(require_admin),
):
    """Create a new extension (admin only).

    Extension numbers must be unique within the customer.
    """
    # Check uniqueness within customer
    existing = await db.fetch_one(
        "SELECT id FROM extensions WHERE customer_id = $1 AND extension = $2",
        body.customer_id, body.extension,
    )
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Extension {body.extension} already exists for this customer",
        )

    # Validate user_id belongs to the same customer if provided
    if body.user_id is not None:
        await _require_customer_user(body.user_id, body.customer_id)

    # The caller ID must be an inventory number ASSIGNED to this customer.
    if body.assigned_did is not None:
        await _require_assignable_did(body.assigned_did, body.customer_id)

    # Credentials are generated here, never defaulted: a random SIP password
    # (>= 32 chars, never the PIN) and, when no PIN was supplied, a random
    # 6-digit voicemail PIN.
    generated_pin = body.voicemail_pin is None
    voicemail_pin = body.voicemail_pin or sip_credentials.generate_voicemail_pin()

    row = await db.fetch_one(
        """INSERT INTO extensions
               (extension, user_id, customer_id, display_name, assigned_did,
                voicemail_enabled, voicemail_pin, dnd,
                forward_on_busy, forward_on_no_answer, forward_timeout,
                sip_password)
           VALUES ($1::text, $2::int, $3::int, $4::text, $5::text, $6::bool,
                   $7::text, $8::bool, $9::text, $10::text, $11::int, $12::text)
           RETURNING id, extension, user_id, customer_id, display_name,
                     assigned_did, voicemail_enabled, dnd, status, created_at""",
        body.extension,
        body.user_id,
        body.customer_id,
        body.display_name,
        body.assigned_did,
        body.voicemail_enabled,
        voicemail_pin,
        body.dnd,
        body.forward_on_busy,
        body.forward_on_no_answer,
        body.forward_timeout,
        sip_credentials.generate_sip_password(),
    )
    out = dict(row)
    if generated_pin:
        # Shown ONCE, to the administrator who created the extension. It is
        # not returned by any read; the owner can change it.
        out["initial_voicemail_pin"] = voicemail_pin
    return out


_AUTO_PROVISION_INSERT = """
    INSERT INTO extensions (extension, user_id, customer_id, display_name,
                            voicemail_enabled, status, voicemail_pin, sip_password)
    VALUES ($1::text, $2::int, $3::int, $4::text, true, 'active', $5::text, $6::text)
    ON CONFLICT (customer_id, extension) DO NOTHING
    RETURNING id, extension, user_id, customer_id, display_name, status, created_at
"""


class StaffExtensionRequest(BaseModel):
    customer_id: int


@router.post("/staff-extension", status_code=200)
async def assign_staff_extension(
    body: StaffExtensionRequest,
    admin: dict = Depends(require_admin),
):
    """Give the CALLING platform administrator a softphone extension in a
    customer (admin only).

    * An administrator WITHOUT a home customer belongs to no customer, so the
      normal "the user must belong to the extension's customer" rule can never
      be met for them. This is the one deliberate exception, and it is narrow:
      the extension is always linked to the caller (never to another user),
      and the administrator has at most ONE extension — asking for a different
      customer moves it there with a new number and a new SIP password.
    * An administrator WITH a home customer has their softphone in the home
      customer: this route provisions it there and refuses any other customer
      (409). The home customer is read from the database, not the token.

    Idempotent for the same customer: the existing extension is returned.
    """
    admin_id = int(admin["sub"])
    cust = await db.fetch_one(
        "SELECT id, name, status, account_type, ucaas_enabled FROM customers WHERE id = $1::int",
        body.customer_id,
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found")
    if cust["status"] != "active":
        raise HTTPException(status_code=400, detail="Customer is not active")
    if not (cust["account_type"] in ("ucaas", "hybrid") or bool(cust.get("ucaas_enabled"))):
        raise HTTPException(
            status_code=400,
            detail="Customer does not have UCaaS access. Enable ucaas_enabled or set account_type to ucaas first.",
        )

    me = await db.fetch_one(
        "SELECT id, name, email, customer_id FROM users WHERE id = $1::int", admin_id
    )
    if not me:
        raise HTTPException(status_code=400, detail="User not found")
    if me["customer_id"] is not None and me["customer_id"] != body.customer_id:
        raise HTTPException(
            status_code=409,
            detail="Your softphone extension belongs to your home customer",
        )
    display_name = (me.get("name") or me.get("email") or "Administrator")[:100]

    existing = await db.fetch_one(
        """SELECT id, extension, user_id, customer_id, display_name, status, created_at
           FROM extensions WHERE user_id = $1::int AND customer_id = $2::int
           ORDER BY id LIMIT 1""",
        admin_id, body.customer_id,
    )
    if existing:
        # Same customer: nothing to do. Drop any stray extension elsewhere.
        await db.execute(
            "DELETE FROM extensions WHERE user_id = $1::int AND id <> $2::int",
            admin_id, existing["id"],
        )
        out = dict(existing)
        out["created"] = False
        return out

    voicemail_pin = sip_credentials.generate_voicemail_pin()
    row = None
    for _ in range(5):
        nxt = await db.fetch_one(
            """SELECT COALESCE(MAX(extension::int), 99) + 1 AS n
               FROM extensions
               WHERE customer_id = $1::int AND extension ~ '^[0-9]{1,9}$'""",
            body.customer_id,
        )
        row = await db.fetch_one(
            _AUTO_PROVISION_INSERT,
            str(int(nxt["n"])), admin_id, body.customer_id, display_name,
            voicemail_pin, sip_credentials.generate_sip_password(),
        )
        if row:
            break
    if not row:
        raise HTTPException(status_code=409, detail="Could not allocate an extension number; try again")

    # At most one extension per administrator: remove the previous one(s).
    await db.execute(
        "DELETE FROM extensions WHERE user_id = $1::int AND id <> $2::int",
        admin_id, row["id"],
    )
    out = dict(row)
    out["created"] = True
    out["initial_voicemail_pin"] = voicemail_pin
    return out


@router.delete("/staff-extension", status_code=204)
async def remove_staff_extension(admin: dict = Depends(require_admin)):
    """Remove the calling platform administrator's softphone extension."""
    await db.execute(
        "DELETE FROM extensions WHERE user_id = $1::int", int(admin["sub"])
    )
    return None


@router.post("/auto-provision", status_code=201)
async def auto_provision_extensions(
    body: AutoProvisionRequest,
    admin: dict = Depends(require_admin),
):
    """Bulk auto-provision extensions for a customer (admin only).

    Finds all users belonging to the specified customer who do not yet have
    an extension and creates one for each.  Extension numbers are assigned
    sequentially starting from the customer's current max + 1 (base 100).

    Returns the list of newly provisioned extensions.
    """
    # Verify customer exists and has UCaaS access
    cust = await db.fetch_one(
        "SELECT id, account_type, ucaas_enabled FROM customers WHERE id = $1",
        body.customer_id,
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found")

    has_ucaas = (
        cust["account_type"] in ("ucaas", "hybrid")
        or bool(cust.get("ucaas_enabled"))
    )
    if not has_ucaas:
        raise HTTPException(
            status_code=400,
            detail="Customer does not have UCaaS access. Enable ucaas_enabled or set account_type to ucaas first.",
        )

    # Find users without extensions
    users_without_ext = await db.fetch_all(
        """SELECT u.id, u.name
           FROM users u
           LEFT JOIN extensions e ON e.user_id = u.id AND e.customer_id = u.customer_id
           WHERE u.customer_id = $1 AND e.id IS NULL
           ORDER BY u.id""",
        body.customer_id,
    )

    if not users_without_ext:
        return {"provisioned": [], "count": 0, "message": "All users already have extensions"}

    # Get the current max extension for this customer
    max_row = await db.fetch_one(
        "SELECT COALESCE(MAX(CAST(extension AS INTEGER)), 99) AS max_ext "
        "FROM extensions WHERE customer_id = $1",
        body.customer_id,
    )
    next_ext_num = max_row["max_ext"] + 1

    provisioned = []
    for user_row in users_without_ext:
        ext_str = str(next_ext_num)
        # Each extension gets its OWN random 6-digit PIN (never a shared
        # default) and its own random SIP password.
        pin = sip_credentials.generate_voicemail_pin()
        # Use ON CONFLICT to gracefully handle races
        row = await db.fetch_one(
            _AUTO_PROVISION_INSERT,
            ext_str, user_row["id"], body.customer_id, user_row["name"],
            pin, sip_credentials.generate_sip_password(),
        )
        if row:
            provisioned.append({**dict(row), "initial_voicemail_pin": pin})
            next_ext_num += 1
        else:
            # Conflict — skip ahead and retry this user
            next_ext_num += 1
            row = await db.fetch_one(
                _AUTO_PROVISION_INSERT,
                str(next_ext_num), user_row["id"], body.customer_id, user_row["name"],
                pin, sip_credentials.generate_sip_password(),
            )
            if row:
                provisioned.append({**dict(row), "initial_voicemail_pin": pin})
                next_ext_num += 1

    logger.info(
        "Auto-provisioned %d extensions for customer %d",
        len(provisioned), body.customer_id,
    )

    return {
        "provisioned": provisioned,
        "count": len(provisioned),
    }


@router.put("/{extension_id}")
async def update_extension(
    extension_id: int,
    body: ExtensionUpdate,
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Update extension settings.

    * A platform admin may change any field of any extension.
    * A tenant user (writer role — ``readonly`` is refused by the router gate)
      may change only THEIR OWN extension, and only its self-service fields
      (display name, DND, forwards, voicemail on/off, voicemail PIN). Who an
      extension belongs to, its caller ID and its status are administration.
    * The SIP password cannot be set here by anyone; an admin rotates it with
      ``POST /extensions/{id}/rotate-sip-password``.
    """
    is_admin = customer_filter is None
    existing = await db.fetch_one(
        "SELECT id, customer_id, user_id FROM extensions WHERE id = $1::int "
        "AND ($2::int IS NULL OR customer_id = $2::int)",
        extension_id, customer_filter,
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Extension not found")

    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    if not is_admin:
        if existing["user_id"] is None or int(existing["user_id"]) != int(user["sub"]):
            raise HTTPException(
                status_code=403, detail="You can only change your own extension"
            )
        forbidden = sorted(set(update_data) - _SELF_SERVICE_FIELDS)
        if forbidden:
            raise HTTPException(
                status_code=403,
                detail=f"Only an administrator can change: {', '.join(forbidden)}",
            )

    if update_data.get("user_id") is not None:
        await _require_customer_user(update_data["user_id"], existing["customer_id"])

    if update_data.get("assigned_did") is not None:
        await _require_assignable_did(
            update_data["assigned_did"], existing["customer_id"], extension_id
        )

    if "voicemail_pin" in update_data and update_data["voicemail_pin"] is None:
        raise HTTPException(status_code=400, detail="Voicemail PIN cannot be empty")

    # Build dynamic UPDATE (field names come from the Pydantic model only)
    updates: list[str] = []
    values: list = []
    idx = 1

    for field, value in update_data.items():
        updates.append(f"{field} = ${idx}{_UPDATE_CASTS[field]}")
        values.append(value)
        idx += 1

    values.append(extension_id)
    values.append(existing["customer_id"])
    query = f"""
        UPDATE extensions SET {', '.join(updates)}
        WHERE id = ${idx}::int AND customer_id = ${idx + 1}::int
        RETURNING id, extension, user_id, customer_id, display_name,
                  assigned_did, voicemail_enabled, dnd, forward_on_busy,
                  forward_on_no_answer, forward_timeout, status, created_at
    """
    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="Extension not found")
    return dict(row)


@router.post("/{extension_id}/rotate-sip-password")
async def rotate_sip_password(
    extension_id: int,
    admin: dict = Depends(require_admin),
):
    """Regenerate the extension's SIP password (admin only). The new value is
    NOT returned: the softphone fetches it from ``GET /webrtc/credentials``."""
    if not await sip_credentials.rotate_sip_password(extension_id):
        raise HTTPException(status_code=404, detail="Extension not found")
    logger.info("SIP password rotated for extension id=%s by admin user %s",
                extension_id, admin.get("sub"))
    return {"rotated": True}


@router.delete("/{extension_id}")
async def delete_extension(
    extension_id: int,
    admin: dict = Depends(require_admin),
):
    """Delete an extension (admin only). Cascades to voicemails and greetings."""
    result = await db.execute("DELETE FROM extensions WHERE id = $1", extension_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Extension not found")
    return {"status": "deleted", "extension_id": extension_id}
