"""Presence status endpoints for UCaaS.

Tracks real-time user availability (available, busy, away, dnd, offline).
Presence changes are also published to Redis pub/sub so that connected
WebSocket clients receive instant updates.
"""
import logging
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import datetime, timezone

from db import database as db
from db import redis_client
from auth.dependencies import get_current_user, get_customer_filter

logger = logging.getLogger(__name__)

router = APIRouter()

VALID_STATUSES = {"available", "busy", "away", "dnd", "offline"}
PRESENCE_CHANNEL = "presence:updates"


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class PresenceUpdate(BaseModel):
    status: str
    status_message: Optional[str] = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in VALID_STATUSES:
            raise ValueError(
                f"Invalid status. Must be one of: {', '.join(sorted(VALID_STATUSES))}"
            )
        return v

    @field_validator("status_message")
    @classmethod
    def validate_message(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) > 200:
            raise ValueError("Status message must be 200 characters or fewer")
        return v


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

class PresenceHeartbeat(BaseModel):
    """Optional heartbeat body: the status the client is showing right now."""
    status: Optional[str] = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in VALID_STATUSES:
            raise ValueError(
                f"Invalid status. Must be one of: {', '.join(sorted(VALID_STATUSES))}"
            )
        return v


async def _publish_presence(user: dict, user_id: int, status: str,
                            status_message: Optional[str], updated_at: datetime) -> None:
    """Fan a presence change out to the caller's customer (best effort: the
    database is the source of truth)."""
    try:
        rc = await redis_client.get_client()
        import orjson
        payload = orjson.dumps({
            "user_id": user_id,
            "status": status,
            "status_message": status_message,
            "updated_at": updated_at.isoformat(),
            "customer_id": user.get("customer_id"),
        }).decode()
        await rc.publish(PRESENCE_CHANNEL, payload)
    except Exception:
        logger.warning("Failed to publish presence update to Redis", exc_info=True)


@router.put("/heartbeat")
async def heartbeat(
    body: Optional[PresenceHeartbeat] = None,
    user: dict = Depends(get_current_user),
):
    """Refresh the calling user's presence timestamp.

    Called every 30 seconds from the frontend. If heartbeats stop for 60
    seconds the user is treated as offline by all presence queries, and
    the background cleanup task will flip the DB row to 'offline'.

    The body may carry ``status``, the status the softphone is showing. It is
    what brings a user BACK: once the cleanup task has stored 'offline' (a
    throttled background tab, a laptop that slept, a short API outage), a
    timestamp-only heartbeat would refresh the row and leave it 'offline', so
    a signed-in user stayed offline in every contacts list until they signed
    in again. With ``status`` the row is restored (and created when missing),
    and the change is published. Without a body only the timestamp moves, as
    before.
    """
    user_id = int(user["sub"])
    status = body.status if body is not None else None
    if status is None:
        await db.execute(
            "UPDATE presence_status SET updated_at = NOW() WHERE user_id = $1",
            user_id,
        )
        return {"ok": True}

    now = datetime.now(timezone.utc)
    row = await db.fetch_one(
        """WITH prev AS (
               SELECT status FROM presence_status WHERE user_id = $1
           ), up AS (
               INSERT INTO presence_status (user_id, status, updated_at)
               VALUES ($1, $2, $3)
               ON CONFLICT (user_id)
               DO UPDATE SET status = EXCLUDED.status, updated_at = EXCLUDED.updated_at
               RETURNING status, status_message
           )
           SELECT up.status, up.status_message,
                  (SELECT status FROM prev) AS previous
           FROM up""",
        user_id, status, now,
    )
    if row and row["previous"] != row["status"]:
        await _publish_presence(user, user_id, row["status"], row["status_message"], now)
    return {"ok": True, "status": status}


@router.get("")
async def list_presence(
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get presence statuses for all users within scope.

    Admins see every user. Non-admins see only users in their customer.
    Presence is treated as 'offline' if the heartbeat is older than 60s.
    """
    query = """
        SELECT u.id AS user_id, u.name, u.email,
               COALESCE(
                   CASE WHEN p.updated_at > NOW() - INTERVAL '60 seconds'
                   THEN p.status ELSE 'offline' END,
                   'offline'
               ) AS status,
               p.status_message,
               p.updated_at
        FROM users u
        LEFT JOIN presence_status p ON u.id = p.user_id
        WHERE u.status = 'active'
    """
    values: list = []
    idx = 1

    if customer_filter is not None:
        query += f" AND u.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1

    query += " ORDER BY u.name ASC"

    rows = await db.fetch_all(query, *values)
    return [dict(r) for r in rows]


@router.get("/{user_id}")
async def get_presence(
    user_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get a specific user's presence status.

    Presence is treated as 'offline' if the heartbeat is older than 60s.
    """
    query = """
        SELECT u.id AS user_id, u.name, u.email,
               COALESCE(
                   CASE WHEN p.updated_at > NOW() - INTERVAL '60 seconds'
                   THEN p.status ELSE 'offline' END,
                   'offline'
               ) AS status,
               p.status_message,
               p.updated_at
        FROM users u
        LEFT JOIN presence_status p ON u.id = p.user_id
        WHERE u.id = $1 AND u.status = 'active'
    """
    values: list = [user_id]
    idx = 2

    if customer_filter is not None:
        query += f" AND u.customer_id = ${idx}"
        values.append(customer_filter)

    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    return dict(row)


@router.put("")
async def update_presence(
    body: PresenceUpdate,
    user: dict = Depends(get_current_user),
):
    """Update the calling user's own presence status.

    Uses UPSERT so the row is created on first update.
    Also publishes the change to Redis pub/sub for WebSocket fanout.
    """
    user_id = int(user["sub"])
    now = datetime.now(timezone.utc)

    row = await db.fetch_one(
        """INSERT INTO presence_status (user_id, status, status_message, updated_at)
           VALUES ($1, $2, $3, $4)
           ON CONFLICT (user_id)
           DO UPDATE SET status = EXCLUDED.status,
                         status_message = COALESCE(EXCLUDED.status_message, presence_status.status_message),
                         updated_at = EXCLUDED.updated_at
           RETURNING user_id, status, status_message, updated_at""",
        user_id,
        body.status,
        body.status_message,
        now,
    )

    # Publish to Redis for WebSocket fanout
    await _publish_presence(user, user_id, body.status, body.status_message, now)

    return dict(row)
