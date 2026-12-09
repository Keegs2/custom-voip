"""Recordings of Programmable Voice calls (contract K6 ``/v2/recordings``, K7).

A recording belongs here when its ``call_uuid`` is a call in ``pv_calls`` of
the same customer. Its public id is the recording SID: ``RE`` + the recording
UUID without dashes. Storage, encryption, the playback token and the erase
stay in ``routers/recordings.py``; this module is the customer-scoped lookup
and the recording callback.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Mapping, Optional

from pv import delivery

RECORDING_SID_RE = re.compile(r"^RE[0-9a-f]{32}\Z")

_SELECT = """
    SELECT r.*, p.call_sid
      FROM recordings r
      JOIN pv_calls p
        ON p.call_sid = 'CA' || replace(lower(r.call_uuid), '-', '')
       AND p.customer_id = r.customer_id
"""


def _call_sid(call_uuid: Optional[str]) -> Optional[str]:
    try:
        return "CA" + uuid.UUID(str(call_uuid)).hex
    except ValueError:
        return None


def public(row: Mapping) -> dict[str, Any]:
    """The recording resource. No storage key, bucket or key material."""
    if row.get("encryption_status") == "crypto_erased":
        status = "deleted"
    elif row.get("object_key"):
        status = "available"
    else:
        status = "unavailable"
    duration_ms = row.get("duration_ms")
    return {
        "id": delivery.recording_sid(row["recording_uuid"]),
        "call_sid": row["call_sid"],
        "status": status,
        "duration_seconds": None if duration_ms is None else -(-int(duration_ms) // 1000),
        "created_at": row["created_at"],
    }


async def list_recordings(conn, customer_id: int, *, call_sid: Optional[str],
                          before: Optional[int], limit: int) -> list:
    """Newest first; ``before`` is the keyset cursor (the row id). Returns up
    to ``limit + 1`` rows."""
    return await conn.fetch(
        _SELECT + """
         WHERE r.customer_id = $1::int
           AND ($2::text IS NULL OR p.call_sid = $2::text)
           AND ($3::int IS NULL OR r.id < $3::int)
         ORDER BY r.id DESC
         LIMIT $4::int""",
        customer_id, call_sid, before, limit + 1)


async def get_recording(conn, customer_id: int, recording_sid: str) -> Optional[dict]:
    """The full row (plus ``call_sid``) of one of the customer's recordings."""
    if not RECORDING_SID_RE.match(recording_sid):
        return None
    row = await conn.fetchrow(
        _SELECT + """
         WHERE r.customer_id = $1::int
           AND replace(lower(r.recording_uuid), '-', '') = $2::text""",
        customer_id, recording_sid[2:])
    return dict(row) if row else None


async def queue_callback(conn, *, customer_id: int, call_uuid: Optional[str],
                         recording_uuid: str, duration_ms: Optional[int],
                         channels: Optional[int]) -> None:
    """Queue the recording callback when the recording belongs to a
    Programmable Voice call of this customer (the recording ingest calls this
    in the transaction that stores the row)."""
    call_sid = _call_sid(call_uuid)
    if call_sid is None:
        return
    call = await conn.fetchrow(
        "SELECT * FROM pv_calls WHERE call_sid = $1::text AND customer_id = $2::int",
        call_sid, customer_id)
    if call is None:
        return
    await delivery.enqueue_recording_callback(conn, call, {
        "recording_uuid": recording_uuid, "duration_ms": duration_ms, "channels": channels})
