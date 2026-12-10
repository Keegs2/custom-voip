"""Placing queued calls (contract K4, K6).

``POST /v2/calls`` only inserts a ``queued`` call. This module hands it to
FreeSWITCH (``bgapi originate``, no waiting for the answer) and gives up on
it when it cannot be placed. Every API worker runs it.

Two promises:

**A call is never placed twice.** A worker claims a call by setting
``dispatched_at`` (one atomic UPDATE, ``SKIP LOCKED``): of any number of
workers exactly one gets it, and only that worker sends the originate. A
claimed call is not sent again, with one exception below.

**A call is not lost across a restart.** The queue is the table: a call that
no worker had claimed is picked up by whichever worker runs next. A call that
WAS claimed but never moved on (the worker died between the claim and the
send, or the reply was lost) is looked at again after
:data:`RECHECK_AFTER_SECONDS`: FreeSWITCH is asked whether a channel with the
call's UUID exists (the API chose that UUID).

* It exists: the call is live; it is marked initiated.
* It does not, and nothing of the call was ever seen (no engine event): the
  originate never ran. The claim is renewed and the call is sent once more.
* FreeSWITCH cannot be asked: nothing is decided.

A call still queued :data:`MAX_QUEUE_SECONDS` after it was created is failed
(``failure_reason``), never placed late.

Failure reasons this module writes: ``switch_unavailable`` (FreeSWITCH was
not reachable in time), ``originate_rejected`` (FreeSWITCH refused the
command), ``invalid_call`` (a stored value is not what the command needs),
``dispatch_lost`` (handed over, but the call never appeared), and
``originate_failed`` (the originate ended with an error before any channel
event was seen; ``hangup_cause`` holds FreeSWITCH's cause).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Mapping, Optional

from db import database as db
from pv import calls, ids, policy
from services import esl_client

logger = logging.getLogger(__name__)

BATCH_SIZE = 20
RECHECK_AFTER_SECONDS = 15
MAX_QUEUE_SECONDS = 60
#: The originate's own result is applied this long after it arrives, so that
#: the channel's hang-up event (which says more) is normally applied first.
_JOB_RESULT_DELAY_SECONDS = 2.0

_wake: Optional[asyncio.Event] = None
_watchers: set[asyncio.Task] = set()

_BUSY_CAUSES = frozenset({"USER_BUSY"})
_NO_ANSWER_CAUSES = frozenset({"NO_ANSWER", "NO_USER_RESPONSE", "ALLOTTED_TIMEOUT"})
#: LOSE_RACE: a leg of a ring-all dial that stopped ringing because another
#: one answered.
_CANCEL_CAUSES = frozenset({"ORIGINATOR_CANCEL", "LOSE_RACE"})


def status_for_cause(cause: str, answered: bool) -> str:
    """The terminal status (K2) of a leg that ended with ``cause``."""
    if answered:
        return "completed"
    if cause in _BUSY_CAUSES:
        return "busy"
    if cause in _NO_ANSWER_CAUSES:
        return "no-answer"
    if cause in _CANCEL_CAUSES:
        return "canceled"
    return "failed"


def wake_event() -> asyncio.Event:
    global _wake
    if _wake is None:
        _wake = asyncio.Event()
    return _wake


def kick() -> None:
    """A call was queued in this worker: place it now, not at the next tick."""
    wake_event().set()


async def _fail(call: Mapping, reason: str, *, hangup_cause: Optional[str] = None,
                status: str = "failed") -> None:
    await calls.emit(calls.new_event(
        call["call_sid"], call["customer_id"], "call.completed",
        {"status": status, "failure_reason": reason, "hangup_cause": hangup_cause,
         "duration_seconds": 0, "ended_by": "error"},
        fact="call.completed"))


async def run_once() -> int:
    """Claim queued calls and hand them to FreeSWITCH. Returns how many were
    handed over. Claims nothing while FreeSWITCH is not connected."""
    if not esl_client.get_esl_client().connected:
        return 0
    claimed = await db.fetch_all(
        """UPDATE pv_calls p
              SET dispatched_at = NOW(), updated_at = NOW()
             FROM customers c
            WHERE c.id = p.customer_id
              AND p.call_sid IN (
                    SELECT call_sid FROM pv_calls
                     WHERE status = 'queued' AND direction = 'outbound-api'
                       AND dispatched_at IS NULL
                       AND queued_at >= NOW() - make_interval(secs => $2::int)
                     ORDER BY queued_at
                     LIMIT $1::int
                       FOR UPDATE SKIP LOCKED)
        RETURNING p.call_sid, p.customer_id, p.from_number, p.to_number,
                  p.ring_timeout_seconds, c.traffic_grade""",
        BATCH_SIZE, MAX_QUEUE_SECONDS,
    )
    sent = 0
    for call in claimed:
        if await _send(dict(call)):
            sent += 1
    return sent


async def _send(call: Mapping) -> bool:
    call_sid = call["call_sid"]
    command = esl_client.build_pv_originate(
        call_uuid=ids.call_uuid_from_sid(call_sid),
        call_sid=call_sid,
        customer_id=call["customer_id"],
        caller_id_digits=_dial_digits(call["from_number"]),
        to_digits=_dial_digits(call["to_number"]),
        ring_timeout=call["ring_timeout_seconds"] or calls.DEFAULT_RING_TIMEOUT,
        traffic_grade=call.get("traffic_grade") or "standard",
    )
    if command is None:
        await _fail(call, "invalid_call")
        return False
    outcome, job = await esl_client.submit_originate(command)
    if outcome == esl_client.SUBMIT_ACCEPTED:
        task = asyncio.create_task(_watch_job(call, job))
        _watchers.add(task)
        task.add_done_callback(_watchers.discard)
        return True
    if outcome == esl_client.SUBMIT_NOT_SENT:
        # Nothing was written: give the call back to the queue.
        await db.execute(
            "UPDATE pv_calls SET dispatched_at = NULL "
            "WHERE call_sid = $1::text AND status = 'queued'", call_sid)
    elif outcome == esl_client.SUBMIT_REJECTED:
        await _fail(call, "originate_rejected")
    # SUBMIT_UNKNOWN: it may be running. recover() asks FreeSWITCH later.
    return False


def _dial_digits(number: str) -> str:
    """A number as it goes in the request URI and the caller id: ten digits
    for NANP, country code + number otherwise (``lib/outbound_policy`` dial)."""
    return policy.to_nanp(number) or (policy.digits_of(number) or "")


async def _watch_job(call: Mapping, job: "asyncio.Future") -> None:
    """Wait for the originate's own result. ``-ERR <CAUSE>`` means the call
    did not connect; it ends the call here in case no channel event does."""
    timeout = float(call["ring_timeout_seconds"] or calls.DEFAULT_RING_TIMEOUT) + 30.0
    try:
        result = await asyncio.wait_for(job, timeout=timeout)
    except (asyncio.TimeoutError, ConnectionError):
        return
    if not isinstance(result, str) or not result.startswith("-ERR"):
        return
    cause = result[4:].strip().split()[0] if result[4:].strip() else "UNSPECIFIED"
    await asyncio.sleep(_JOB_RESULT_DELAY_SECONDS)
    status = status_for_cause(cause, answered=False)
    try:
        await _fail(call, "originate_failed", hangup_cause=cause[:64], status=status)
    except Exception:  # noqa: BLE001 — the reconciler closes the call otherwise
        logger.warning("Could not record the failed originate of %s", call["call_sid"],
                       exc_info=True)


async def recover() -> None:
    """Look again at queued calls that did not move: fail the ones that are too
    old, and settle the claimed ones by asking FreeSWITCH (see the module
    text)."""
    stale = await db.fetch_all(
        """SELECT p.call_sid, p.customer_id, p.from_number, p.to_number,
                  p.ring_timeout_seconds, p.dispatched_at, c.traffic_grade,
                  (p.queued_at < NOW() - make_interval(secs => $1::int)) AS too_old,
                  EXISTS (SELECT 1 FROM pv_call_events e
                           WHERE e.call_sid = p.call_sid
                             AND e.type NOT IN ('call.queued', 'command')) AS seen
             FROM pv_calls p
             JOIN customers c ON c.id = p.customer_id
            WHERE p.status = 'queued' AND p.direction = 'outbound-api'
              AND ((p.dispatched_at IS NULL
                    AND p.queued_at < NOW() - make_interval(secs => $1::int))
                OR p.dispatched_at < NOW() - make_interval(secs => $2::int))
            ORDER BY p.queued_at
            LIMIT $3::int""",
        MAX_QUEUE_SECONDS, RECHECK_AFTER_SECONDS, BATCH_SIZE,
    )
    for row in stale:
        call = dict(row)
        try:
            await _settle(call)
        except Exception:  # noqa: BLE001 — one call must not stop the others
            logger.warning("Could not settle queued call %s", call["call_sid"], exc_info=True)


async def _settle(call: Mapping) -> None:
    """Decide one stale call. Every decision first takes the call with a
    conditional UPDATE of ``dispatched_at``, so that of several workers looking
    at the same call only one acts."""
    call_sid = call["call_sid"]
    if call["dispatched_at"] is None:
        taken = await db.fetch_one(
            """UPDATE pv_calls SET dispatched_at = NOW(), updated_at = NOW()
                WHERE call_sid = $1::text AND status = 'queued' AND dispatched_at IS NULL
            RETURNING call_sid""",
            call_sid,
        )
        if taken is not None:
            await _fail(call, "switch_unavailable")
        return
    exists = await esl_client.channel_exists(ids.call_uuid_from_sid(call_sid))
    if exists is None:
        return
    if exists:
        await calls.emit(calls.new_event(
            call_sid, call["customer_id"], "call.initiated", {}, fact="call.initiated"))
        return
    renewed = await db.fetch_one(
        """UPDATE pv_calls SET dispatched_at = NOW(), updated_at = NOW()
            WHERE call_sid = $1::text AND status = 'queued'
              AND dispatched_at = $2::timestamptz
        RETURNING call_sid""",
        call_sid, call["dispatched_at"],
    )
    if renewed is None:
        return
    if call["seen"] or call["too_old"]:
        await _fail(call, "dispatch_lost")
    else:
        # The originate never ran: send it once more.
        await _send(call)


async def reconcile() -> int:
    """Close calls left non-terminal for longer than their maximum duration
    plus 5 minutes as ``failed`` / ``unknown`` (contract K3). Returns how many."""
    rows = await db.fetch_all(
        """SELECT call_sid, customer_id FROM pv_calls
            WHERE status = ANY($1::text[])
              AND COALESCE(started_at, queued_at, created_at)
                  + make_interval(secs => COALESCE(max_duration_seconds, $2::int) + 300) < NOW()
            ORDER BY created_at
            LIMIT 200""",
        list(calls.LIVE_STATUSES), calls.MAX_CALL_SECONDS,
    )
    closed = 0
    for row in rows:
        result = await calls.emit(calls.new_event(
            row["call_sid"], row["customer_id"], "call.completed",
            {"status": "failed", "failure_reason": "unknown", "ended_by": "error"},
            fact="reconciled"))
        closed += 1 if result is not None else 0
    if closed:
        logger.warning("Reconciler closed %d call(s) that never reported their end", closed)
    return closed


async def drain_watchers() -> None:
    for task in list(_watchers):
        task.cancel()
    await asyncio.gather(*_watchers, return_exceptions=True)
