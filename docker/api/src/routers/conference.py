"""Conference management endpoints for UCaaS.

Provides conference room CRUD, scheduling, participant management, join info,
and live conference controls via FreeSWITCH ESL.  All resources are scoped
per-customer (multi-tenant).

FreeSWITCH conference naming: room_{customer_id}_{room_number}
"""
import asyncio
import os
import logging
from datetime import datetime, timezone
from typing import Optional, List

from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, field_validator

from db import database as db
from auth.dependencies import get_current_user, get_customer_filter
from services.esl_client import _send_esl_command, get_esl_client
from services import storage
from services.conference_rooms import (
    parse_conference_json_list,
    scope_conferences,
    room_owner_customer_id,
    room_visible,
    is_safe_room_name,
    is_call_id,
    parse_live_room,
    find_member_by_call,
    live_member_view,
    SCREEN_SHARE_VAR,
    CAMERA_OFF_VAR_PREFIX,
    MEETING_MAX_MEMBERS,
    MEETING_MIN_MEMBERS,
    effective_max_members,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Shared spool volume mounted in BOTH the api and freeswitch containers. FS
# writes the conference recording here; the API reads it back on stop and
# uploads to object storage. Env-tunable for non-default mounts.
SPOOL_ROOT = os.getenv("MEDIA_SPOOL_ROOT", "/media/spool")
RECORDING_URL_TTL = int(os.getenv("RECORDING_URL_TTL", "3600"))


# ---------------------------------------------------------------------------
# Pydantic request / response models
# ---------------------------------------------------------------------------

class ConferenceCreate(BaseModel):
    name: str
    # Platform administrators only: the room's customer. Defaults to their
    # home customer; required when they have none. Ignored for tenants.
    customer_id: Optional[int] = None
    pin: Optional[str] = None
    moderator_pin: Optional[str] = None
    max_members: int = MEETING_MAX_MEMBERS
    recording_enabled: bool = False
    video_enabled: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not v or len(v.strip()) < 1 or len(v) > 100:
            raise ValueError("Name must be 1-100 characters")
        return v.strip()

    @field_validator("pin", "moderator_pin")
    @classmethod
    def validate_pin(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not v.isdigit() or len(v) < 4 or len(v) > 10):
            raise ValueError("PIN must be 4-10 digits")
        return v

    @field_validator("max_members")
    @classmethod
    def validate_max_members(cls, v: int) -> int:
        if v < MEETING_MIN_MEMBERS or v > MEETING_MAX_MEMBERS:
            raise ValueError(
                f"max_members must be between {MEETING_MIN_MEMBERS} and {MEETING_MAX_MEMBERS}"
            )
        return v


class ConferenceUpdate(BaseModel):
    name: Optional[str] = None
    pin: Optional[str] = None
    moderator_pin: Optional[str] = None
    max_members: Optional[int] = None
    recording_enabled: Optional[bool] = None
    video_enabled: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (len(v.strip()) < 1 or len(v) > 100):
            raise ValueError("Name must be 1-100 characters")
        return v.strip() if v else v

    @field_validator("pin", "moderator_pin")
    @classmethod
    def validate_pin(cls, v: Optional[str]) -> Optional[str]:
        # Allow empty string to clear the PIN
        if v is not None and v != "" and (not v.isdigit() or len(v) < 4 or len(v) > 10):
            raise ValueError("PIN must be 4-10 digits")
        if v == "":
            return None
        return v

    @field_validator("max_members")
    @classmethod
    def validate_max_members(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and (v < MEETING_MIN_MEMBERS or v > MEETING_MAX_MEMBERS):
            raise ValueError(
                f"max_members must be between {MEETING_MIN_MEMBERS} and {MEETING_MAX_MEMBERS}"
            )
        return v


class ScheduleCreate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    start_time: datetime
    end_time: datetime
    recurrence_rule: Optional[str] = None

    @field_validator("end_time")
    @classmethod
    def validate_end_after_start(cls, v: datetime, info) -> datetime:
        start = info.data.get("start_time")
        if start and v <= start:
            raise ValueError("end_time must be after start_time")
        return v


class ParticipantInvite(BaseModel):
    user_ids: List[int]
    role: str = "participant"

    @field_validator("role")
    @classmethod
    def validate_role(cls, v: str) -> str:
        if v not in ("moderator", "participant"):
            raise ValueError("role must be 'moderator' or 'participant'")
        return v

    @field_validator("user_ids")
    @classmethod
    def validate_user_ids(cls, v: List[int]) -> List[int]:
        if not v:
            raise ValueError("user_ids must not be empty")
        return v


class MuteAction(BaseModel):
    mute: bool = True


class SelfControl(BaseModel):
    """What a participant changes about THEIR OWN presence in a meeting.

    ``call_id`` is the id of the caller's own softphone call into the room (the
    Verto callID, which is the FreeSWITCH channel uuid). Only fields that are
    present are changed.
    """
    call_id: str
    audio_muted: Optional[bool] = None
    camera_off: Optional[bool] = None
    screen_share: Optional[bool] = None

    @field_validator("call_id")
    @classmethod
    def validate_call_id(cls, v: str) -> str:
        if not is_call_id(v):
            raise ValueError("call_id must be a call uuid")
        return v


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fs_room_name(customer_id: int, room_number: str) -> str:
    """Build the FreeSWITCH conference room name (multi-tenant namespaced)."""
    return f"room_{customer_id}_{room_number}"


async def _get_conference(conference_id: int, customer_id: int | None) -> dict:
    """Fetch a conference ensuring tenant isolation. Returns the row dict or
    raises 404."""
    query = "SELECT * FROM conferences WHERE id = $1"
    values: list = [conference_id]
    if customer_id is not None:
        query += " AND customer_id = $2"
        values.append(customer_id)

    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="Conference not found")
    conf = dict(row)
    # What is enforced, not what an older row may still hold.
    conf["max_members"] = effective_max_members(conf.get("max_members"))
    return conf


async def _get_conference_active(conference_id: int, customer_id: int | None) -> dict:
    """Fetch an active conference or raise 404."""
    conf = await _get_conference(conference_id, customer_id)
    if conf["status"] != "active":
        raise HTTPException(status_code=404, detail="Conference not found")
    return conf


# ---------------------------------------------------------------------------
# Conference CRUD
# ---------------------------------------------------------------------------

@router.get("")
async def list_conferences(
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List conferences for the current user's customer.

    Admins (customer_filter=None) see all conferences.  Regular users are
    scoped to their own customer_id automatically.
    """
    query = """
        SELECT c.id, c.customer_id, c.name, c.room_number, c.pin IS NOT NULL AS has_pin,
               c.moderator_pin IS NOT NULL AS has_moderator_pin,
               c.max_members, c.recording_enabled, c.video_enabled,
               c.created_by, c.status, c.created_at,
               u.name AS creator_name
        FROM conferences c
        LEFT JOIN users u ON c.created_by = u.id
        WHERE 1=1
    """
    values: list = []
    idx = 1

    if customer_filter is not None:
        query += f" AND c.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1

    if status is not None:
        query += f" AND c.status = ${idx}"
        values.append(status)
        idx += 1

    query += f" ORDER BY c.created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    rows = await db.fetch_all(query, *values)
    out = [dict(r) for r in rows]
    for conf in out:
        conf["max_members"] = effective_max_members(conf.get("max_members"))
    return out


@router.post("", status_code=201)
async def create_conference(
    body: ConferenceCreate,
    user: dict = Depends(get_current_user),
):
    """Create a new conference room.

    Room numbers are auto-assigned per-customer starting from 100, similar to
    extension auto-provisioning.
    """
    user_id = int(user["sub"])

    # The room's customer comes from the SESSION for everyone but a platform
    # admin. A body ``customer_id`` from a non-admin is ignored — never trusted
    # (a tenant login without a customer scope is refused, not "promoted" to
    # the customer named in the body).
    if user.get("role") == "admin":
        customer_id = body.customer_id if body.customer_id is not None else user.get("customer_id")
        if customer_id is None:
            raise HTTPException(
                status_code=400,
                detail="Admin users must specify customer_id when creating conferences",
            )
        exists = await db.fetch_one(
            "SELECT 1 FROM customers WHERE id = $1::int", customer_id
        )
        if not exists:
            raise HTTPException(status_code=404, detail="Customer not found")
    else:
        customer_id = user.get("customer_id")
        if customer_id is None:
            raise HTTPException(status_code=403, detail="Token is missing a customer scope")

    # Auto-assign room_number: max existing + 1, base 100
    max_row = await db.fetch_one(
        "SELECT COALESCE(MAX(CAST(room_number AS INTEGER)), 99) AS max_room "
        "FROM conferences WHERE customer_id = $1",
        customer_id,
    )
    next_room = str(max_row["max_room"] + 1)

    row = await db.fetch_one(
        """INSERT INTO conferences
               (customer_id, name, room_number, pin, moderator_pin,
                max_members, recording_enabled, video_enabled, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
           RETURNING id, customer_id, name, room_number, pin IS NOT NULL AS has_pin,
                     moderator_pin IS NOT NULL AS has_moderator_pin,
                     max_members, recording_enabled, video_enabled,
                     created_by, status, created_at""",
        customer_id,
        body.name,
        next_room,
        body.pin,
        body.moderator_pin,
        body.max_members,
        body.recording_enabled,
        body.video_enabled,
        user_id,
    )

    result = dict(row)
    result["fs_room_name"] = _fs_room_name(customer_id, next_room)
    return result


# ---------------------------------------------------------------------------
# Live / active FreeSWITCH conferences (tenant-scoped by room-name prefix)
# ---------------------------------------------------------------------------
#
# These endpoints expose ACTIVE conferences on the media server — including the
# programmable-voice ``conf_<customer_id>_<sanitized_name>`` rooms created by the
# TwiML ``<Conference>`` verb, which have NO row in the ``conferences`` table.
# Tenant ownership is therefore enforced ENTIRELY from the room-name prefix via
# ``services.conference_rooms`` (admin => customer_filter None => sees all).
#
# NOTE on route ordering: these MUST be declared BEFORE ``/{conference_id}`` —
# otherwise FastAPI tries to coerce the literal "live" segment into the int
# ``conference_id`` path param and 422s.
#
# NOTE on local env: on Docker Desktop the bridge API container cannot reach
# host-net FreeSWITCH over ESL, so ``_send_esl_command`` returns None. The parser
# degrades to an empty list and these endpoints return cleanly (200 / empty),
# never a 500.


def _assert_room_owned(room_name: str, customer_filter: int | None) -> None:
    """Tenant gate for room-name-keyed control. 404 (not 403) so we never leak
    the existence of another tenant's room — mirrors ``_get_conference``. Also
    rejects unsafe names (would otherwise allow ESL command injection)."""
    if not is_safe_room_name(room_name) or not room_visible(room_name, customer_filter):
        raise HTTPException(status_code=404, detail="Conference not found")


def _require_member_id(member_id: str) -> str:
    """Conference member ids are numeric. Reject anything else before it reaches
    an ESL command line (a space or newline would inject extra arguments)."""
    if not isinstance(member_id, str) or not member_id.isascii() \
            or not member_id.isdigit() or len(member_id) > 10:
        raise HTTPException(status_code=400, detail="member_id must be numeric")
    return member_id


async def _is_moderator(conf: dict, user: dict) -> bool:
    """Who may see a room's PINs: a platform admin, the user who created the
    room, or a user invited with the ``moderator`` role."""
    if user.get("role") == "admin":
        return True
    try:
        user_id = int(user["sub"])
    except (KeyError, TypeError, ValueError):
        return False
    if conf.get("created_by") is not None and int(conf["created_by"]) == user_id:
        return True
    row = await db.fetch_one(
        "SELECT 1 FROM conference_participants "
        "WHERE conference_id = $1::int AND user_id = $2::int AND role = 'moderator'",
        conf["id"], user_id,
    )
    return row is not None


def _without_pins(conf: dict) -> dict:
    """Replace the PIN values with has_pin / has_moderator_pin booleans."""
    out = dict(conf)
    out["has_pin"] = out.pop("pin", None) is not None
    out["has_moderator_pin"] = out.pop("moderator_pin", None) is not None
    return out


@router.get("/live")
async def list_live_conferences(
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List ACTIVE FreeSWITCH conferences (UCaaS ``room_*`` + programmable
    ``conf_*``), tenant-scoped by the room-name prefix. Non-admins see only their
    own customer's rooms; admins see all.

    Degrades gracefully when ESL is unreachable: returns an empty list with
    ``esl_connected=false`` — never a 500.
    """
    raw = await _send_esl_command("conference json_list")
    parsed = parse_conference_json_list(raw)
    conferences = scope_conferences(parsed, customer_filter)
    return {
        "esl_connected": get_esl_client().connected,
        "count": len(conferences),
        "conferences": conferences,
    }


@router.get("/live/{room_name}")
async def get_live_conference(
    room_name: str,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Live status for a single FS room by name (tenant-scoped by prefix)."""
    _assert_room_owned(room_name, customer_filter)
    raw = await _send_esl_command("conference json_list")
    match = next(
        (c for c in parse_conference_json_list(raw) if c["name"] == room_name), None
    )
    if match is None:
        return {
            "fs_room_name": room_name,
            "customer_id": room_owner_customer_id(room_name),
            "is_active": False,
            "member_count": 0,
            "members": [],
            "recording": False,
        }
    return {
        "fs_room_name": room_name,
        "customer_id": room_owner_customer_id(room_name),
        "is_active": match["member_count"] > 0,
        "member_count": match["member_count"],
        "members": match["members"],
        "recording": match["recording"],
    }


@router.post("/live/{room_name}/kick/{member_id}")
async def kick_live_member(
    room_name: str,
    member_id: str,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Kick a member from a live FS room by NAME (tenant-scoped by prefix).

    The tenant gate runs BEFORE any ESL call, so a cross-tenant attempt is 404
    even when FreeSWITCH is unreachable.
    """
    _assert_room_owned(room_name, customer_filter)
    _require_member_id(member_id)
    response = await _send_esl_command(f"conference {room_name} kick {member_id}")
    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to kick member: {response or 'ESL unavailable'}",
        )
    return {"status": "kicked", "fs_room_name": room_name, "member_id": member_id}


@router.post("/live/{room_name}/mute/{member_id}")
async def mute_live_member(
    room_name: str,
    member_id: str,
    body: MuteAction = MuteAction(),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Mute/unmute a member in a live FS room by NAME (tenant-scoped by prefix)."""
    _assert_room_owned(room_name, customer_filter)
    _require_member_id(member_id)
    action = "mute" if body.mute else "unmute"
    response = await _send_esl_command(f"conference {room_name} {action} {member_id}")
    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to {action} member: {response or 'ESL unavailable'}",
        )
    return {"status": action + "d", "fs_room_name": room_name, "member_id": member_id}


@router.get("/{conference_id}")
async def get_conference(
    conference_id: int,
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get conference details including participants and upcoming schedules.

    ``pin`` / ``moderator_pin`` are returned ONLY to a moderator (the room's
    creator, a moderator-role participant, or a platform admin). Everyone else
    gets ``has_pin`` / ``has_moderator_pin``."""
    conf = await _get_conference(conference_id, customer_filter)
    if await _is_moderator(conf, user):
        conf["has_pin"] = conf.get("pin") is not None
        conf["has_moderator_pin"] = conf.get("moderator_pin") is not None
    else:
        conf = _without_pins(conf)

    # Fetch participants with user info
    participants = await db.fetch_all(
        """
        SELECT cp.id, cp.user_id, cp.extension, cp.role, cp.invited_at,
               u.name AS user_name, u.email AS user_email
        FROM conference_participants cp
        LEFT JOIN users u ON cp.user_id = u.id
        WHERE cp.conference_id = $1
        ORDER BY cp.invited_at ASC
        """,
        conference_id,
    )
    conf["participants"] = [dict(p) for p in participants]

    # Fetch upcoming schedules
    now = datetime.now(timezone.utc)
    schedules = await db.fetch_all(
        """
        SELECT id, title, description, start_time, end_time,
               recurrence_rule, created_by, created_at
        FROM conference_schedules
        WHERE conference_id = $1 AND end_time > $2
        ORDER BY start_time ASC
        LIMIT 20
        """,
        conference_id, now,
    )
    conf["upcoming_schedules"] = [dict(s) for s in schedules]

    return conf


@router.put("/{conference_id}")
async def update_conference(
    conference_id: int,
    body: ConferenceUpdate,
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Update conference settings (name, pin, max_members, video_enabled, etc.).

    Changing a PIN is a moderator action (the same people who may read it)."""
    conf = await _get_conference_active(conference_id, customer_filter)

    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")
    if ("pin" in update_data or "moderator_pin" in update_data) \
            and not await _is_moderator(conf, user):
        raise HTTPException(status_code=403, detail="Only a moderator can change the PINs")

    updates: list[str] = []
    values: list = []
    idx = 1

    for field, value in update_data.items():
        updates.append(f"{field} = ${idx}")
        values.append(value)
        idx += 1

    values.append(conference_id)
    query = f"""
        UPDATE conferences SET {', '.join(updates)}
        WHERE id = ${idx}
        RETURNING id, customer_id, name, room_number,
                  pin IS NOT NULL AS has_pin,
                  moderator_pin IS NOT NULL AS has_moderator_pin,
                  max_members, recording_enabled, video_enabled,
                  created_by, status, created_at
    """
    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="Conference not found")
    return dict(row)


@router.delete("/{conference_id}", status_code=200)
async def delete_conference(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Soft-delete a conference by setting status to 'disabled'."""
    conf = await _get_conference(conference_id, customer_filter)
    if conf["status"] == "disabled":
        return {"status": "already_disabled", "conference_id": conference_id}

    await db.execute(
        "UPDATE conferences SET status = 'disabled' WHERE id = $1",
        conference_id,
    )
    return {"status": "disabled", "conference_id": conference_id}


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------

@router.post("/{conference_id}/schedule", status_code=201)
async def create_schedule(
    conference_id: int,
    body: ScheduleCreate,
    user: dict = Depends(get_current_user),
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Create a scheduled session for a conference."""
    await _get_conference_active(conference_id, customer_filter)
    user_id = int(user["sub"])

    row = await db.fetch_one(
        """INSERT INTO conference_schedules
               (conference_id, title, description, start_time, end_time,
                recurrence_rule, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           RETURNING id, conference_id, title, description, start_time,
                     end_time, recurrence_rule, created_by, created_at""",
        conference_id,
        body.title,
        body.description,
        body.start_time,
        body.end_time,
        body.recurrence_rule,
        user_id,
    )
    return dict(row)


@router.get("/{conference_id}/schedule")
async def list_schedules(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List upcoming scheduled sessions for a conference."""
    await _get_conference(conference_id, customer_filter)
    now = datetime.now(timezone.utc)

    rows = await db.fetch_all(
        """
        SELECT cs.id, cs.conference_id, cs.title, cs.description,
               cs.start_time, cs.end_time, cs.recurrence_rule,
               cs.created_by, cs.created_at,
               u.name AS creator_name
        FROM conference_schedules cs
        LEFT JOIN users u ON cs.created_by = u.id
        WHERE cs.conference_id = $1 AND cs.end_time > $2
        ORDER BY cs.start_time ASC
        """,
        conference_id, now,
    )
    return [dict(r) for r in rows]


@router.delete("/{conference_id}/schedule/{schedule_id}", status_code=200)
async def delete_schedule(
    conference_id: int,
    schedule_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Cancel a scheduled session."""
    await _get_conference(conference_id, customer_filter)

    result = await db.execute(
        "DELETE FROM conference_schedules WHERE id = $1 AND conference_id = $2",
        schedule_id, conference_id,
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"status": "deleted", "schedule_id": schedule_id}


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------

@router.post("/{conference_id}/participants", status_code=201)
async def invite_participants(
    conference_id: int,
    body: ParticipantInvite,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Invite users to a conference."""
    conf = await _get_conference_active(conference_id, customer_filter)
    customer_id = conf["customer_id"]

    # Validate all users exist and belong to the same customer
    user_rows = await db.fetch_all(
        "SELECT id, customer_id FROM users WHERE id = ANY($1)",
        body.user_ids,
    )
    found_ids = {r["id"] for r in user_rows}
    for uid in body.user_ids:
        if uid not in found_ids:
            raise HTTPException(status_code=400, detail=f"User {uid} not found")

    for r in user_rows:
        if r["customer_id"] != customer_id:
            raise HTTPException(
                status_code=403,
                detail=f"User {r['id']} does not belong to this customer",
            )

    # Also look up each user's extension for convenience
    ext_rows = await db.fetch_all(
        "SELECT user_id, extension FROM extensions "
        "WHERE customer_id = $1 AND user_id = ANY($2) AND status = 'active'",
        customer_id, body.user_ids,
    )
    ext_by_user = {r["user_id"]: r["extension"] for r in ext_rows}

    invited = []
    for uid in body.user_ids:
        ext = ext_by_user.get(uid)
        row = await db.fetch_one(
            """INSERT INTO conference_participants
                   (conference_id, user_id, extension, role)
               VALUES ($1, $2, $3, $4)
               ON CONFLICT (conference_id, user_id)
               DO UPDATE SET role = $4
               RETURNING id, conference_id, user_id, extension, role, invited_at""",
            conference_id, uid, ext, body.role,
        )
        invited.append(dict(row))

    return {"invited": invited, "count": len(invited)}


@router.get("/{conference_id}/participants")
async def list_participants(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List invited participants with presence status."""
    await _get_conference(conference_id, customer_filter)

    rows = await db.fetch_all(
        """
        SELECT cp.id, cp.user_id, cp.extension, cp.role, cp.invited_at,
               u.name AS user_name, u.email AS user_email,
               COALESCE(ps.status, 'offline') AS presence_status,
               ps.status_message AS presence_message
        FROM conference_participants cp
        LEFT JOIN users u ON cp.user_id = u.id
        LEFT JOIN presence_status ps ON cp.user_id = ps.user_id
        WHERE cp.conference_id = $1
        ORDER BY cp.role ASC, cp.invited_at ASC
        """,
        conference_id,
    )
    return [dict(r) for r in rows]


@router.delete("/{conference_id}/participants/{user_id}", status_code=200)
async def remove_participant(
    conference_id: int,
    user_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Remove a user from a conference's invite list."""
    await _get_conference(conference_id, customer_filter)

    result = await db.execute(
        "DELETE FROM conference_participants WHERE conference_id = $1 AND user_id = $2",
        conference_id, user_id,
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Participant not found")
    return {"status": "removed", "user_id": user_id}


# ---------------------------------------------------------------------------
# Conference join info
# ---------------------------------------------------------------------------

@router.get("/{conference_id}/join")
async def get_join_info(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Return the information needed to join a conference: dial code, PIN,
    and WebRTC join URL."""
    conf = await _get_conference_active(conference_id, customer_filter)
    customer_id = conf["customer_id"]
    room_number = conf["room_number"]

    return {
        "conference_id": conf["id"],
        "name": conf["name"],
        "room_number": room_number,
        "dial_code": f"*88{room_number}",
        "has_pin": conf["pin"] is not None,
        "has_moderator_pin": conf["moderator_pin"] is not None,
        "max_members": effective_max_members(conf["max_members"]),
        "video_enabled": conf["video_enabled"],
        "fs_room_name": _fs_room_name(customer_id, room_number),
        "webrtc_join_url": f"/webrtc/conference/{conference_id}",
    }


# ---------------------------------------------------------------------------
# Live controls (via ESL)
# ---------------------------------------------------------------------------

# The video layout of a meeting room (docker/freeswitch/conf/autoload_configs/
# conference_layouts.conf.xml): the grid group normally, "share" while a
# participant shares a screen.
GRID_LAYOUT = "group:grid"
SHARE_LAYOUT = "share"


def _esl_ok(response: Optional[str]) -> bool:
    return bool(response) and "-ERR" not in response


async def _live_room(fs_name: str) -> Optional[dict]:
    """The running room's state, or None when it is not running (or FreeSWITCH
    cannot be asked). A screen share whose sharer has left is ended here, so
    the picture never stays on an empty "share" layout."""
    if not is_safe_room_name(fs_name):
        return None
    room = parse_live_room(
        await _send_esl_command(f"conference {fs_name} json_list compact"), fs_name
    )
    if room is not None and room["stale_screen_share"]:
        await _end_screen_share(fs_name)
    return room


async def _end_screen_share(fs_name: str) -> None:
    """Back to the grid: release the pinned video floor, restore the layout
    group, forget the sharer. Safe to repeat."""
    await _send_esl_command(f"conference {fs_name} clear-vid-floor")
    await _send_esl_command(f"conference {fs_name} vid-layout {GRID_LAYOUT}")
    await _send_esl_command(f"conference {fs_name} setvar {SCREEN_SHARE_VAR} 0")


async def _may_moderate(conf: dict, user: dict, room: Optional[dict], call_id: Optional[str]) -> bool:
    """Who may mute or remove OTHER participants: a platform administrator, the
    room's creator, a user invited as moderator, or a participant who joined
    with the moderator PIN (their own member carries the moderator flag)."""
    if await _is_moderator(conf, user):
        return True
    me = find_member_by_call(room, call_id)
    return bool(me and me["moderator"])


@router.get("/{conference_id}/live")
async def get_live_status(
    conference_id: int,
    call_id: Optional[str] = Query(None, max_length=64),
    customer_filter: int | None = Depends(get_customer_filter),
    current_user: dict = Depends(get_current_user),
):
    """Live state of a meeting room, as its participants see it.

    One ESL command: ``conference room_{customer_id}_{room_number} json_list``.

    ``call_id`` (optional) is the caller's own call into the room; the member
    it belongs to is marked ``is_self``. Member entries carry no channel uuid
    and no network address.
    """
    conf = await _get_conference_active(conference_id, customer_filter)
    fs_name = _fs_room_name(conf["customer_id"], conf["room_number"])
    if call_id is not None and not is_call_id(call_id):
        raise HTTPException(status_code=400, detail="call_id must be a call uuid")

    room = await _live_room(fs_name)
    viewer_is_moderator = await _may_moderate(conf, current_user, room, call_id)
    max_members = effective_max_members(conf.get("max_members"))

    if room is None or not room["members"]:
        # Conference not currently active in FS
        return {
            "conference_id": conference_id,
            "fs_room_name": fs_name,
            "is_active": False,
            "active": False,
            "member_count": 0,
            "max_members": max_members,
            "is_full": False,
            "members": [],
            "recording": False,
            "has_canvas": False,
            "screen_share_member_id": None,
            "viewer_is_moderator": viewer_is_moderator,
        }

    # The real recording state: an open session row with a recording path is
    # what record/start writes and record/stop closes.
    rec_row = await db.fetch_one(
        """SELECT 1 FROM conference_sessions
           WHERE conference_id = $1::int AND ended_at IS NULL
             AND recording_path IS NOT NULL
           LIMIT 1""",
        conference_id,
    )

    me = find_member_by_call(room, call_id)
    self_id = me["id"] if me else None
    members = [live_member_view(m, room, self_id) for m in room["members"]]
    return {
        "conference_id": conference_id,
        "fs_room_name": fs_name,
        "is_active": True,
        "active": True,
        "member_count": len(members),
        # The room takes nobody new once it holds max_members (FreeSWITCH
        # refuses the join); the lobby says so instead of dialling.
        "max_members": max_members,
        "is_full": len(members) >= max_members,
        "members": members,
        "recording": rec_row is not None,
        "has_canvas": room["has_canvas"],
        "screen_share_member_id": room["screen_share_member_id"],
        "viewer_is_moderator": viewer_is_moderator,
    }


@router.post("/{conference_id}/me")
async def control_self(
    conference_id: int,
    body: SelfControl,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """A participant's own controls: microphone, camera, screen share.

    The caller is identified by ``call_id``, the id of their own softphone call
    into this room; nobody else is given that id. Everything is done quietly:
    no prompt is played to anyone.

    * ``audio_muted``  mutes / unmutes the member in the mix. The browser has
      already silenced (or re-opened) its own microphone; this makes the state
      true on the server and visible to the other participants.
    * ``camera_off``   takes the member out of / puts them back into the
      composited picture.
    * ``screen_share`` true: the picture becomes that member's video alone,
      full size, until it is set false (or the member leaves). One sharer at a
      time: 409 ``screen_share_in_use`` while somebody else is sharing.
    """
    conf = await _get_conference_active(conference_id, customer_filter)
    fs_name = _fs_room_name(conf["customer_id"], conf["room_number"])
    room = await _live_room(fs_name)
    me = find_member_by_call(room, body.call_id)
    if room is None or me is None:
        raise HTTPException(status_code=404, detail="You are not in this meeting")
    mid = me["id"]
    sharer = room["screen_share_member_id"]

    async def run(command: str) -> None:
        if not _esl_ok(await _send_esl_command(f"conference {fs_name} {command}")):
            raise HTTPException(status_code=503, detail="The meeting could not be updated. Try again.")

    audio_muted = me["muted"]
    camera_off = me["camera_off"]
    sharing = sharer == mid

    if body.audio_muted is not None and body.audio_muted != audio_muted:
        await run(f"{'mute' if body.audio_muted else 'unmute'} {mid} quiet")
        audio_muted = body.audio_muted

    if body.screen_share is True and not sharing:
        if sharer is not None:
            raise HTTPException(
                status_code=409,
                detail={"code": "screen_share_in_use",
                        "message": "Someone else is already sharing their screen."},
            )
        if not me["video"] or not room["has_canvas"]:
            raise HTTPException(
                status_code=409,
                detail={"code": "no_video",
                        "message": "Screen sharing needs a video call into the meeting."},
            )
        # The shared screen travels on the member's video stream: make sure it
        # is drawn even when their camera was off, then give it the picture.
        await run(f"unvmute {mid} quiet")
        await run(f"vid-layout {SHARE_LAYOUT}")
        await run(f"vid-floor {mid} force")
        await run(f"setvar {SCREEN_SHARE_VAR} {mid}")
        sharing = True
    elif body.screen_share is False and sharing:
        await _end_screen_share(fs_name)
        sharing = False
        if camera_off:
            await run(f"vmute {mid} quiet")

    if body.camera_off is not None and body.camera_off != camera_off:
        camera_off = body.camera_off
        await run(f"setvar {CAMERA_OFF_VAR_PREFIX}{mid} {'true' if camera_off else 'false'}")
        # While sharing, the stream is the screen and stays in the picture;
        # the camera choice is applied when the share ends.
        if not sharing and me["video"]:
            await run(f"{'vmute' if camera_off else 'unvmute'} {mid} quiet")

    return {
        "member_id": mid,
        "audio_muted": audio_muted,
        "camera_off": camera_off,
        "screen_sharing": sharing,
    }


@router.post("/{conference_id}/kick/{member_id}")
async def kick_member(
    conference_id: int,
    member_id: str,
    call_id: Optional[str] = Query(None, max_length=64),
    customer_filter: int | None = Depends(get_customer_filter),
    current_user: dict = Depends(get_current_user),
):
    """Remove a participant from a live meeting (moderators only).

    member_id is the FreeSWITCH conference member ID (from /live endpoint).
    """
    _require_member_id(member_id)
    conf = await _get_conference_active(conference_id, customer_filter)
    fs_name = _fs_room_name(conf["customer_id"], conf["room_number"])
    if not is_safe_room_name(fs_name):
        raise HTTPException(status_code=404, detail="Conference not found")
    if not await _may_moderate(conf, current_user, await _live_room(fs_name), call_id):
        raise HTTPException(status_code=403, detail="Only a moderator can remove a participant")

    response = await _send_esl_command(f"conference {fs_name} kick {member_id}")

    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to kick member: {response or 'ESL timeout'}",
        )

    return {"status": "kicked", "member_id": member_id}


@router.post("/{conference_id}/mute/{member_id}")
async def mute_member(
    conference_id: int,
    member_id: str,
    body: MuteAction = MuteAction(),
    call_id: Optional[str] = Query(None, max_length=64),
    customer_filter: int | None = Depends(get_customer_filter),
    current_user: dict = Depends(get_current_user),
):
    """Mute or unmute ANOTHER participant in a live meeting (moderators only).
    A participant's own microphone goes through ``POST /{conference_id}/me``.

    body.mute = true (default) mutes, false unmutes. Quiet: no prompt is
    played into the meeting.
    """
    _require_member_id(member_id)
    conf = await _get_conference_active(conference_id, customer_filter)
    fs_name = _fs_room_name(conf["customer_id"], conf["room_number"])
    if not is_safe_room_name(fs_name):
        raise HTTPException(status_code=404, detail="Conference not found")
    if not await _may_moderate(conf, current_user, await _live_room(fs_name), call_id):
        raise HTTPException(status_code=403, detail="Only a moderator can mute a participant")

    action = "mute" if body.mute else "unmute"
    response = await _send_esl_command(f"conference {fs_name} {action} {member_id} quiet")

    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to {action} member: {response or 'ESL timeout'}",
        )

    return {"status": action + "d", "member_id": member_id}


@router.post("/{conference_id}/record/start")
async def start_recording(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Start recording a live conference via ESL.

    FreeSWITCH writes the WAV to the shared spool volume
    (/media/spool/recordings/conferences/{customer_id}/...) which the API reads
    back on stop and uploads to object storage.
    """
    conf = await _get_conference_active(conference_id, customer_filter)
    customer_id = conf["customer_id"]
    fs_name = _fs_room_name(customer_id, conf["room_number"])

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    recording_path = os.path.join(
        SPOOL_ROOT, "recordings", "conferences", str(customer_id),
        f"{fs_name}_{timestamp}.wav",
    )

    response = await _send_esl_command(f"conference {fs_name} record {recording_path}")

    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to start recording: {response or 'ESL timeout'}",
        )

    # Create a session record to track the recording
    session = await db.fetch_one(
        """INSERT INTO conference_sessions (conference_id, recording_path)
           VALUES ($1, $2)
           RETURNING id, conference_id, started_at, recording_path""",
        conference_id, recording_path,
    )

    return {
        "status": "recording_started",
        "recording_path": recording_path,
        "session_id": session["id"],
    }


@router.post("/{conference_id}/record/stop")
async def stop_recording(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Stop recording a live conference via ESL."""
    conf = await _get_conference_active(conference_id, customer_filter)
    fs_name = _fs_room_name(conf["customer_id"], conf["room_number"])

    customer_id = conf["customer_id"]

    # The 'norecord' command stops all recordings for the conference
    response = await _send_esl_command(f"conference {fs_name} norecord all")

    if not response or "-ERR" in response:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to stop recording: {response or 'ESL timeout'}",
        )

    now = datetime.now(timezone.utc)

    # Find the most recent open session and upload its (FS-written) WAV from the
    # shared spool to the voip-recordings bucket under a tenant-scoped key.
    session = await db.fetch_one(
        """SELECT id, recording_path FROM conference_sessions
           WHERE conference_id = $1 AND ended_at IS NULL
           ORDER BY started_at DESC LIMIT 1""",
        conference_id,
    )

    object_key = None
    if session and session["recording_path"]:
        local_path = session["recording_path"]
        if os.path.isfile(local_path):
            try:
                basename = os.path.basename(local_path)
                object_key = storage.tenant_key(
                    int(customer_id), "conferences", str(conference_id), basename
                )
                # boto3 is blocking: run the upload in a thread.
                await asyncio.to_thread(
                    storage.put_file,
                    storage.BUCKET_RECORDINGS, object_key, local_path, "audio/wav",
                )
                try:
                    os.remove(local_path)
                except OSError:
                    pass
            except Exception:
                logger.exception(
                    "Conference %s: recording upload failed for %s",
                    conference_id, local_path,
                )
                object_key = None

    # Close the session, persisting the object key in recording_path when we
    # uploaded it (otherwise leave the local path as a fallback).
    if session:
        if object_key:
            await db.execute(
                "UPDATE conference_sessions SET ended_at = $1, recording_path = $2 WHERE id = $3",
                now, object_key, session["id"],
            )
        else:
            await db.execute(
                "UPDATE conference_sessions SET ended_at = $1 WHERE id = $2",
                now, session["id"],
            )
    else:
        # No tracked session row — still close any stragglers defensively.
        await db.execute(
            """UPDATE conference_sessions SET ended_at = $1
               WHERE conference_id = $2 AND ended_at IS NULL""",
            now, conference_id,
        )

    return {
        "status": "recording_stopped",
        "session_id": session["id"] if session else None,
        "recording_key": object_key,
    }


@router.get("/{conference_id}/recordings")
async def list_recordings(
    conference_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List recorded sessions for a conference (tenant-scoped)."""
    await _get_conference(conference_id, customer_filter)
    rows = await db.fetch_all(
        """SELECT id, conference_id, started_at, ended_at, recording_path,
                  participant_count
           FROM conference_sessions
           WHERE conference_id = $1 AND recording_path IS NOT NULL
           ORDER BY started_at DESC""",
        conference_id,
    )
    return [dict(r) for r in rows]


@router.get("/{conference_id}/recordings/{session_id}/url")
async def get_recording_url(
    conference_id: int,
    session_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Return a short-lived presigned URL for a conference recording."""
    await _get_conference(conference_id, customer_filter)

    session = await db.fetch_one(
        "SELECT id, recording_path FROM conference_sessions WHERE id = $1 AND conference_id = $2",
        session_id, conference_id,
    )
    if not session or not session["recording_path"]:
        raise HTTPException(status_code=404, detail="Recording not found")

    key = session["recording_path"]
    if key.startswith("/"):
        raise HTTPException(
            status_code=409, detail="Recording is not in object storage",
        )

    try:
        url = storage.presigned_get_url(
            storage.BUCKET_RECORDINGS, key, ttl=RECORDING_URL_TTL
        )
    except storage.StorageError:
        logger.exception("Failed to presign recording %s", session_id)
        raise HTTPException(status_code=503, detail="Storage temporarily unavailable")

    return {"url": url, "expires_in": RECORDING_URL_TTL}
