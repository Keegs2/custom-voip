"""Closing and rating a Programmable Voice leg from its CDR (contract K3, K8).

The CDR ingest calls :func:`finalize_call_from_cdr` for every
``product_type=api`` leg, inside one transaction. The CDR is the authority for
completion and billing, so this works even when no event of the call was ever
seen:

1. the call exists in ``pv_calls`` (created through ``pv.calls.apply_event``
   when it does not);
2. it is rated exactly once by the SQL function ``pv_rate_call`` (script 50):
   the price on ``pv_calls``, the time-bounded update of ``cdrs`` and one
   ``usage`` ledger entry keyed by the call, all in this transaction;
3. it is closed through ``pv.calls.apply_event`` (the one writer of a call's
   status), which also queues the ``completed`` status callback.

Calling it again for the same CDR changes nothing: the events are keyed, a
terminal status never changes, and ``pv_rate_call`` finds the call rated.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Mapping, Optional

from pv import calls, ids

logger = logging.getLogger(__name__)

_BUSY_CAUSES = frozenset({"USER_BUSY"})
_NO_ANSWER_CAUSES = frozenset({"NO_ANSWER", "NO_USER_RESPONSE", "ALLOTTED_TIMEOUT",
                               "PROGRESS_TIMEOUT"})
#: LOSE_RACE: a leg of a ring-all dial that stopped ringing because another
#: one answered.
_CANCEL_CAUSES = frozenset({"ORIGINATOR_CANCEL", "LOSE_RACE"})


def status_from_cdr(cdr: Mapping) -> str:
    """The terminal status (K2) a CDR describes."""
    if int(cdr.get("billsec") or 0) > 0 or cdr.get("answer_time") is not None:
        return "completed"
    cause = str(cdr.get("hangup_cause") or "").upper()
    if cause in _BUSY_CAUSES:
        return "busy"
    if cause in _NO_ANSWER_CAUSES:
        return "no-answer"
    if cause in _CANCEL_CAUSES:
        return "canceled"
    return "failed"


def direction_from_cdr(cdr: Mapping) -> str:
    """The direction (K2) of a leg no event announced."""
    variables = cdr.get("variables") or {}
    if variables.get("pv_origin") == "rest":
        return "outbound-api"
    return "outbound-dial" if cdr.get("direction") == "outbound" else "inbound"


def _event(call_sid: str, cdr: Mapping, fact: str, event_type: str, at: datetime,
           detail: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": ids.derived_event_id(call_sid, f"cdr:{fact}"),
        "call_sid": call_sid,
        "customer_id": int(cdr["customer_id"]),
        "at": at,
        "type": event_type,
        "detail": detail,
    }


async def finalize_call_from_cdr(conn, cdr: Mapping) -> None:
    """Close and rate the leg a CDR describes. ``conn`` is inside the caller's
    transaction.

    ``cdr`` carries what the ingest extracted: ``uuid``, ``customer_id``,
    ``direction``, ``caller_id``, ``destination``, ``start_time``,
    ``answer_time``, ``end_time``, ``duration_seconds``, ``billsec``,
    ``hangup_cause``, ``sip_code``, ``node`` and the CDR's ``variables``.
    """
    try:
        call_sid = ids.call_sid_from_uuid(cdr["uuid"])
    except ValueError:
        logger.warning("Programmable Voice CDR with a uuid that is not a UUID; not rated")
        return

    status: Optional[str] = await conn.fetchval(
        "SELECT status FROM pv_calls WHERE call_sid = $1::text FOR UPDATE", call_sid)
    if status is None:
        direction = direction_from_cdr(cdr)
        await calls.apply_event(conn, _event(
            call_sid, cdr, "initiated", "call.initiated", cdr["start_time"], {
                "direction": direction,
                "from": cdr.get("caller_id") or "",
                "to": cdr["destination"],
                "number_did": cdr["destination"] if direction == "inbound" else None,
                "node": cdr.get("node"),
            }))

    await conn.fetchval(
        "SELECT pv_rate_call($1::varchar, $2::timestamptz)", str(cdr["uuid"]), cdr["start_time"])

    if status not in calls.TERMINAL_STATUSES:
        if cdr.get("answer_time") is not None:
            # The answer may never have been seen live (events lost); without
            # it the call would read as completed but never answered.
            await calls.apply_event(conn, _event(
                call_sid, cdr, "answered", "call.answered", cdr["answer_time"], {}))
        await calls.apply_event(conn, _event(
            call_sid, cdr, "completed", "call.completed", cdr["end_time"], {
                "status": status_from_cdr(cdr),
                "hangup_cause": cdr.get("hangup_cause"),
                "sip_code": cdr.get("sip_code"),
                "duration_seconds": int(cdr.get("billsec") or 0),
                "billsec": int(cdr.get("billsec") or 0),
            }))
