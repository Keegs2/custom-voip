"""What FreeSWITCH tells the API about Programmable Voice calls (contract K3).

Every API worker has an ESL connection and receives every event. This module
turns two kinds of event into call events and applies them through
``pv.calls.apply_event``:

* ``CUSTOM`` / ``pv::event`` — one per fact, fired by the engine, with its
  own ``PV-Event-Id``;
* the standard channel events of calls the API placed (``pv_origin=rest``),
  from which ``call.initiated`` / ``ringing`` / ``answered`` / ``completed``
  are derived, so the status of an API call never depends on Lua running.
  Their event id is derived from the call and the fact, so the four workers
  derive the SAME id.

Each worker applies its events one at a time, in the order it received them;
the insert keyed by event id makes whichever worker comes first the only one
whose copy counts.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Mapping, Optional

import orjson

from db import database as db
from pv import calls, dispatcher, ids

logger = logging.getLogger(__name__)

PV_SUBCLASS = "pv::event"

#: Engine event types the API accepts from FreeSWITCH (contract K3).
ENGINE_EVENT_TYPES = frozenset({
    "call.initiated", "call.ringing", "call.answered", "call.completed",
    "fetch", "verb", "verb.done", "recording", "refused",
})

_DERIVED = {
    "CHANNEL_CREATE": "call.initiated",
    "CHANNEL_PROGRESS": "call.ringing",
    "CHANNEL_PROGRESS_MEDIA": "call.ringing",
    "CHANNEL_ANSWER": "call.answered",
    "CHANNEL_HANGUP_COMPLETE": "call.completed",
}

_MAX_BODY_BYTES = 8 * 1024
_QUEUE_SIZE = 20000

_queue: Optional[asyncio.Queue] = None


def _event_time(headers: Mapping[str, str]) -> datetime:
    stamp = headers.get("Event-Date-Timestamp", "")
    if stamp.isdigit():
        return datetime.fromtimestamp(int(stamp) / 1_000_000, tz=timezone.utc)
    return datetime.now(timezone.utc)


def _int(value: Optional[str]) -> Optional[int]:
    return int(value) if value is not None and value.isascii() and value.isdigit() else None


def engine_event(headers: Mapping[str, str], body: str) -> Optional[dict]:
    """The call event inside a ``pv::event``, or None when it is not one this
    API accepts (wrong shape, unknown type, a body that is not a JSON object
    of at most 8 KiB)."""
    if headers.get("Event-Name") != "CUSTOM" or headers.get("Event-Subclass") != PV_SUBCLASS:
        return None
    event_id = headers.get("PV-Event-Id", "")
    call_sid = headers.get("PV-Call-Sid", "")
    customer_id = _int(headers.get("PV-Customer-Id"))
    event_type = headers.get("PV-Type", "")
    if (not event_id or len(event_id) > 64 or not ids.is_call_sid(call_sid)
            or not customer_id or event_type not in ENGINE_EVENT_TYPES):
        return None
    detail: object = {}
    if body:
        if len(body.encode("utf-8")) > _MAX_BODY_BYTES:
            return None
        try:
            detail = orjson.loads(body)
        except orjson.JSONDecodeError:
            return None
    if not isinstance(detail, dict):
        return None
    try:
        at = calls.parse_time(headers.get("PV-At"))
    except ValueError:
        at = _event_time(headers)
    return {"event_id": event_id, "call_sid": call_sid, "customer_id": customer_id,
            "at": at, "type": event_type, "detail": detail}


def derived_event(headers: Mapping[str, str]) -> Optional[dict]:
    """The call event a standard channel event of an API-placed call stands
    for, or None. Only the leg the API created counts: the channel's UUID
    must be the call SID's UUID (a leg that merely inherited the variables is
    not the call)."""
    event_type = _DERIVED.get(headers.get("Event-Name", ""))
    if event_type is None or headers.get("variable_pv_origin") != "rest":
        return None
    call_sid = headers.get("variable_pv_call_sid", "")
    customer_id = _int(headers.get("variable_pv_customer_id"))
    if not ids.is_call_sid(call_sid) or not customer_id:
        return None
    if headers.get("Unique-ID") != ids.call_uuid_from_sid(call_sid):
        return None

    detail: dict = {}
    if event_type == "call.initiated":
        detail = {"node": headers.get("FreeSWITCH-Switchname")}
    elif event_type == "call.completed":
        cause = headers.get("Hangup-Cause") or headers.get("variable_hangup_cause") or ""
        billsec = _int(headers.get("variable_billsec")) or 0
        answered = billsec > 0 or (_int(headers.get("variable_answer_epoch")) or 0) > 0
        status = dispatcher.status_for_cause(cause, answered)
        disposition = headers.get("variable_sip_hangup_disposition", "")
        if status == "failed":
            ended_by = "error"
        elif cause == "ALLOTTED_TIMEOUT" and answered:
            ended_by = "limit"
        elif disposition.startswith("recv_"):
            ended_by = "callee"
        else:
            ended_by = "caller"
        detail = {
            "status": status,
            "hangup_cause": cause or None,
            "sip_code": _sip_code(headers),
            "duration_seconds": billsec,
            "billsec": billsec,
            "ended_by": ended_by,
        }
    return {
        "event_id": ids.derived_event_id(call_sid, event_type),
        "call_sid": call_sid,
        "customer_id": customer_id,
        "at": _event_time(headers),
        "type": event_type,
        "detail": detail,
    }


def _sip_code(headers: Mapping[str, str]) -> Optional[int]:
    for name in ("variable_sip_term_status", "variable_sip_invite_failure_status"):
        code = _int(headers.get(name))
        if code:
            return code
    specific = headers.get("variable_proto_specific_hangup_cause", "")
    return _int(specific[4:]) if specific.startswith("sip:") else None


def on_esl_event(headers: Mapping[str, str], body: str) -> None:
    """The ESL listener. Runs in the reader loop: it only queues."""
    event = engine_event(headers, body) or derived_event(headers)
    if event is None or _queue is None:
        return
    try:
        _queue.put_nowait(event)
    except asyncio.QueueFull:
        # The other workers hold the same event; the CDR closes the call.
        logger.error("Programmable Voice event queue is full; dropping %s of %s",
                     event["type"], event["call_sid"])


async def handle(event: Mapping) -> None:
    """Apply one event. A call the API hung up is ``ended_by: api``."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            detail = event["detail"]
            if (event["type"] == "call.completed" and detail.get("ended_by") == "caller"
                    and await conn.fetchval(
                        """SELECT 1 FROM pv_call_events
                            WHERE call_sid = $1::text AND type = 'command'
                              AND detail->>'action' = 'hangup' LIMIT 1""",
                        event["call_sid"])):
                event = {**event, "detail": {**detail, "ended_by": "api"}}
            await calls.apply_event(conn, event)


async def consume() -> None:
    """Apply queued events, in order, until cancelled."""
    global _queue
    _queue = asyncio.Queue(maxsize=_QUEUE_SIZE)
    try:
        while True:
            event = await _queue.get()
            try:
                await handle(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — one bad event must not stop the rest
                logger.warning("Could not apply %s of call %s", event.get("type"),
                               event.get("call_sid"), exc_info=True)
    finally:
        _queue = None
