"""The call resource and its state machine (contract K2, K3, K6).

``pv_calls`` has ONE writer of ``status``: :func:`apply_event`. Everything
that knows something about a call (the engine's ``pv::event`` events, the
channel events the API derives for calls it places, the dispatcher, the CDR
ingest, the reconciler, a hang-up of a call that never left the queue) says
it as an event, and the event is applied here.

The state machine is monotonic:

    queued -> initiated -> ringing -> in-progress -> (terminal)
    terminal = completed | busy | no-answer | failed | canceled

* An event moves a call forward only; an event for a state the call has
  already passed changes nothing.
* A terminal status never changes (the database refuses it as well).
* Events are keyed by ``event_id``: the same event applied twice, by one
  worker or by four, is applied once.
* Events of one call are applied one at a time (the call's row lock, or an
  advisory lock while the call has no row yet), so two workers cannot
  interleave them.
* An event that arrives before the event that creates its call is kept, and
  applied when the call appears.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence

import orjson

from db import database as db
from pv import delivery, hello, ids, limits, policy, urls
from pv.errors import PVError
from pv.flows import store as flow_store, urls as flow_urls

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"completed", "busy", "no-answer", "failed", "canceled"})
LIVE_STATUSES = ("queued", "initiated", "ringing", "in-progress")
STATUSES = LIVE_STATUSES + ("completed", "busy", "no-answer", "failed", "canceled")
DIRECTIONS = ("inbound", "outbound-api", "outbound-dial")
CALLBACK_EVENTS = ("initiated", "ringing", "answered", "completed")

_RANK = {"queued": 0, "initiated": 1, "ringing": 2, "in-progress": 3}

#: Events that move the state machine, and the status callback each sends.
_CALL_EVENTS = {
    "call.initiated": "initiated",
    "call.ringing": "ringing",
    "call.answered": "answered",
    "call.completed": "completed",
}

#: Every event type the timeline holds: the engine's (K3) and the API's own.
EVENT_TYPES = frozenset(_CALL_EVENTS) | {
    "fetch", "verb", "verb.done", "recording", "refused",
    "call.queued", "command", "callback", "unrated",
}

#: The longest a call may last (seconds), whatever the balance allows.
MAX_CALL_SECONDS = 14400
MIN_RING_TIMEOUT, MAX_RING_TIMEOUT, DEFAULT_RING_TIMEOUT = 5, 120, 60

_MAX_DETAIL_BYTES = 8 * 1024


# ---------------------------------------------------------------------------
# The state machine
# ---------------------------------------------------------------------------

def parse_time(value: Any) -> datetime:
    """An event's time: a datetime, or ISO 8601 text (``Z`` accepted). A time
    without a zone is UTC. Raises ValueError."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    raise ValueError("event has no time")


def _int_or_none(value: Any, *, low: int = 0, high: int = 10**9) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def _text(value: Any, max_len: int) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    return value[:max_len]


def transition(call: Mapping, event_type: str, at: datetime, detail: Mapping) -> Optional[dict]:
    """The columns ``event_type`` changes on ``call``, or None when it changes
    nothing. Pure: the whole rule of the state machine is here."""
    status = call["status"]
    if status in TERMINAL_STATUSES:
        return None
    rank = _RANK[status]
    started_at = call.get("started_at") or at

    if event_type == "call.initiated":
        if rank >= _RANK["initiated"]:
            return None
        return {"status": "initiated", "started_at": started_at,
                "node": _text(detail.get("node"), 64) or call.get("node")}
    if event_type == "call.ringing":
        if rank >= _RANK["ringing"]:
            return None
        return {"status": "ringing", "started_at": started_at}
    if event_type == "call.answered":
        if rank >= _RANK["in-progress"]:
            return None
        return {"status": "in-progress", "started_at": started_at, "answered_at": at}
    if event_type == "call.completed":
        answered_at = call.get("answered_at")
        final = detail.get("status")
        if final not in TERMINAL_STATUSES:
            final = "completed" if answered_at else "failed"
        duration = _int_or_none(detail.get("duration_seconds"), high=7 * 86400)
        if duration is None:
            duration = max(0, int((at - answered_at).total_seconds())) if answered_at else 0
        changes = {
            "status": final,
            "ended_at": at,
            "duration_seconds": duration,
            "hangup_cause": _text(detail.get("hangup_cause"), 64),
            "sip_code": _int_or_none(detail.get("sip_code"), low=100, high=699),
        }
        if final == "failed":
            changes["failure_reason"] = (_text(detail.get("failure_reason"), 64)
                                         or call.get("failure_reason") or "call_failed")
        return changes
    return None


async def apply_event(conn, event: Mapping) -> Optional[Mapping]:
    """Record one event of a call and apply it to the call.

    ``event``: ``event_id`` (unique), ``call_sid``, ``customer_id``, ``at``
    (datetime or ISO 8601), ``type`` (one of :data:`EVENT_TYPES`) and
    ``detail`` (a JSON object, at most 8 KiB).

    Returns the call (the ``pv_calls`` row after the change) when its STATUS
    changed, else None: a duplicate event, an event for a state the call has
    already passed, an event of a finished call, a timeline-only event.

    ``call.initiated`` creates the call when it has no row (an inbound leg, a
    ``<Dial>`` leg, a leg only its CDR reported); ``detail`` then carries
    ``direction``, ``from``, ``to`` and optionally ``number_did``,
    ``parent_call_sid``, ``voice_url``, ``node``.

    Runs in ``conn``'s transaction (it opens one when there is none) and, when
    a status changes, queues the status callback in that same transaction.
    Raises ValueError for an event that is not well formed.
    """
    event_id = str(event.get("event_id") or "")
    call_sid = event.get("call_sid")
    event_type = event.get("type")
    detail = event.get("detail") or {}
    if not event_id or len(event_id) > 64:
        raise ValueError("event_id must be 1 to 64 characters")
    if not ids.is_call_sid(call_sid):
        raise ValueError("call_sid is not a call SID")
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {event_type!r}")
    if not isinstance(detail, Mapping):
        raise ValueError("detail must be an object")
    detail_json = orjson.dumps(dict(detail)).decode()
    if len(detail_json) > _MAX_DETAIL_BYTES:
        raise ValueError("detail is larger than 8 KiB")
    at = parse_time(event.get("at"))

    async with conn.transaction():
        call = await _lock_call(conn, call_sid)
        if call is None:
            # No row to lock: serialise this call's events on an advisory lock
            # and look again (another worker may just have created the call).
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('pv_call'), hashtext($1::text))", call_sid)
            call = await _lock_call(conn, call_sid)

        customer_id = call["customer_id"] if call else _int_or_none(event.get("customer_id"), low=1)
        if customer_id is None:
            raise ValueError("customer_id is missing")
        if call is None and not await conn.fetchval(
                "SELECT 1 FROM customers WHERE id = $1::int", customer_id):
            raise ValueError("customer does not exist")

        inserted = await conn.fetchval(
            """INSERT INTO pv_call_events (event_id, call_sid, customer_id, at, type, detail)
               VALUES ($1::text, $2::text, $3::int, $4::timestamptz, $5::text, $6::jsonb)
               ON CONFLICT (event_id) DO NOTHING
               RETURNING seq""",
            event_id, call_sid, customer_id, at, event_type, detail_json,
        )
        if inserted is None:
            return None

        if call is None:
            if event_type != "call.initiated":
                return None  # kept; applied when the call appears
            call = await _create_call_from_event(conn, call_sid, customer_id, detail)
            pending = await conn.fetch(
                """SELECT type, at, detail::text AS detail FROM pv_call_events
                    WHERE call_sid = $1::text AND type = ANY($2::text[])
                    ORDER BY at, seq""",
                call_sid, list(_CALL_EVENTS),
            )
            steps = [(r["type"], r["at"], orjson.loads(r["detail"])) for r in pending]
        elif event_type == "refused":
            await _note_refusal(conn, call, detail)
            return None
        elif event_type in _CALL_EVENTS:
            steps = [(event_type, at, detail)]
        else:
            return None

        changed: Optional[Mapping] = None
        for step_type, step_at, step_detail in steps:
            changes = transition(call, step_type, step_at, step_detail)
            if changes is None:
                continue
            call = await _update_call(conn, call_sid, changes)
            changed = call
            await delivery.enqueue_status_callback(conn, call, _CALL_EVENTS[step_type])
        return changed


async def _lock_call(conn, call_sid: str) -> Optional[dict]:
    row = await conn.fetchrow(
        "SELECT * FROM pv_calls WHERE call_sid = $1::text FOR UPDATE", call_sid)
    return dict(row) if row else None


async def _update_call(conn, call_sid: str, changes: Mapping) -> dict:
    columns = list(changes)
    assignments = ", ".join(f"{column} = ${i + 2}" for i, column in enumerate(columns))
    row = await conn.fetchrow(
        f"UPDATE pv_calls SET {assignments}, updated_at = NOW() "
        "WHERE call_sid = $1::text RETURNING *",
        call_sid, *[changes[c] for c in columns],
    )
    return dict(row)


async def _create_call_from_event(conn, call_sid: str, customer_id: int,
                                  detail: Mapping) -> dict:
    """The row of a call the engine (or its CDR) announced. It is created
    ``queued`` and moved at once by the events that follow in ``apply_event``."""
    direction = detail.get("direction")
    if direction not in DIRECTIONS:
        raise ValueError("call.initiated needs a direction")
    parent = detail.get("parent_call_sid")
    number_did = _text(detail.get("number_did"), 20)
    number = None
    if direction == "inbound" and number_did:
        number = await conn.fetchrow(
            """SELECT a.voice_method, a.fallback_url, a.status_callback,
                      a.status_callback_events, a.flow_id, f.live_version
                 FROM api_dids a
                 LEFT JOIN pv_flows f ON f.flow_id = a.flow_id
                WHERE a.did = $1::text AND a.customer_id = $2::int""",
            number_did, customer_id,
        )
    # A call to a number that runs a flow: the flow, and the version that was
    # live when the call arrived (the documents pin the same one).
    flow_id = number["flow_id"] if number else None
    row = await conn.fetchrow(
        """INSERT INTO pv_calls
               (call_sid, customer_id, parent_call_sid, direction, from_number, to_number,
                status, number_did, voice_url, voice_method, fallback_url, status_callback,
                status_callback_events, node, flow_id, flow_version)
           VALUES ($1::text, $2::int, $3::text, $4::text, $5::text, $6::text, 'queued',
                   $7::text, $8::text, $9::text, $10::text, $11::text, $12::text[],
                   $13::text, $14::text, $15::int)
           RETURNING *""",
        call_sid, customer_id, parent if ids.is_call_sid(parent) else None, direction,
        _text(detail.get("from"), 32) or "", _text(detail.get("to"), 32) or "",
        number_did, _text(detail.get("voice_url"), 2048),
        (number["voice_method"] if number and number["voice_method"] in ("GET", "POST") else "POST"),
        number["fallback_url"] if number else None,
        number["status_callback"] if number else None,
        list(number["status_callback_events"]) if number else ["completed"],
        _text(detail.get("node"), 64),
        flow_id, number["live_version"] if flow_id else None,
    )
    return dict(row)


async def _note_refusal(conn, call: Mapping, detail: Mapping) -> None:
    """The engine refused the call: remember why, for the failure that follows."""
    if call["status"] in TERMINAL_STATUSES or call.get("failure_reason"):
        return
    reason = _text(detail.get("code"), 64) or _text(detail.get("what"), 64)
    if reason:
        await conn.execute(
            "UPDATE pv_calls SET failure_reason = $2::text, updated_at = NOW() "
            "WHERE call_sid = $1::text",
            call["call_sid"], reason,
        )


def new_event(call_sid: str, customer_id: int, event_type: str, detail: Mapping, *,
              fact: Optional[str] = None, at: Optional[datetime] = None) -> dict:
    """An event the API emits itself. With ``fact`` the id is derived from the
    call and the fact, so every worker that reaches the same conclusion emits
    the same event."""
    return {
        "event_id": ids.derived_event_id(call_sid, fact) if fact else ids.new_event_id(),
        "call_sid": call_sid,
        "customer_id": customer_id,
        "at": at or datetime.now(timezone.utc),
        "type": event_type,
        "detail": dict(detail),
    }


async def emit(event: Mapping) -> Optional[Mapping]:
    """Apply an event on a connection of its own."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        return await apply_event(conn, event)


# ---------------------------------------------------------------------------
# Reading calls
# ---------------------------------------------------------------------------

_CALL_SELECT = """
    SELECT p.*, c.account_sid, fl.name AS flow_name
      FROM pv_calls p
      JOIN customers c ON c.id = p.customer_id
      LEFT JOIN pv_flows fl ON fl.flow_id = p.flow_id
"""


async def get_call(conn, call_sid: str, customer_id: Optional[int]) -> Optional[Mapping]:
    """The call (``pv_calls`` row plus ``account_sid``), or None. With a
    ``customer_id`` only that customer's call is found; None reads any
    customer's (internal callers)."""
    if not ids.is_call_sid(call_sid):
        return None
    row = await conn.fetchrow(
        _CALL_SELECT + " WHERE p.call_sid = $1::text AND ($2::int IS NULL OR p.customer_id = $2::int)",
        call_sid, customer_id,
    )
    return dict(row) if row else None


async def find_call(call_sid: str, customer_id: int) -> Mapping:
    """A customer's call, or 404 ``call_not_found`` (also for another
    customer's call: its existence is not disclosed)."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        call = await get_call(conn, call_sid, customer_id)
    if call is None:
        raise PVError("call_not_found")
    return call


async def list_calls(customer_id: int, *, status: Optional[str], direction: Optional[str],
                     from_number: Optional[str], to_number: Optional[str],
                     number: Optional[Sequence[str]], parent_call_sid: Optional[str],
                     started_after: Optional[datetime], started_before: Optional[datetime],
                     limit: int, position: Optional[Sequence]) -> list[dict]:
    """The customer's calls, newest first, ``limit + 1`` rows."""
    where = ["p.customer_id = $1::int"]
    args: list[Any] = [customer_id]

    def add(clause: str, value: Any) -> None:
        args.append(value)
        where.append(clause.format(n=len(args)))

    if status is not None:
        add("p.status = ${n}::text", status)
    if direction is not None:
        add("p.direction = ${n}::text", direction)
    if from_number is not None:
        add("p.from_number = ${n}::text", from_number)
    if to_number is not None:
        add("p.to_number = ${n}::text", to_number)
    if number is not None:
        add("p.number_did = ANY(${n}::text[])", list(number))
    if parent_call_sid is not None:
        add("p.parent_call_sid = ${n}::text", parent_call_sid)
    if started_after is not None:
        add("COALESCE(p.started_at, p.created_at) >= ${n}::timestamptz", started_after)
    if started_before is not None:
        add("COALESCE(p.started_at, p.created_at) < ${n}::timestamptz", started_before)
    if position is not None:
        try:
            created_at = datetime.fromisoformat(str(position[0]))
            last_sid = str(position[1])
        except (ValueError, IndexError):
            raise PVError("invalid_cursor") from None
        args.extend([created_at, last_sid])
        where.append(f"(p.created_at, p.call_sid) < (${len(args) - 1}::timestamptz, ${len(args)}::text)")
    args.append(limit + 1)
    rows = await db.fetch_all(
        _CALL_SELECT + " WHERE " + " AND ".join(where)
        + f" ORDER BY p.created_at DESC, p.call_sid DESC LIMIT ${len(args)}::int",
        *args,
    )
    return [dict(r) for r in rows]


def call_position(call: Mapping) -> list:
    return [call["created_at"].isoformat(), call["call_sid"]]


async def child_legs(call_sid: str, customer_id: int) -> list[str]:
    rows = await db.fetch_all(
        """SELECT call_sid FROM pv_calls
            WHERE parent_call_sid = $1::text AND customer_id = $2::int
            ORDER BY created_at, call_sid""",
        call_sid, customer_id,
    )
    return [r["call_sid"] for r in rows]


async def call_quality(call: Mapping) -> Optional[dict]:
    """Audio quality of the leg from its CDR, or None when there is no CDR yet
    or it has no figures. The CDR measures what the platform RECEIVED on this
    leg; nothing is measured for the direction it sent. The lookup is bounded
    by the call's own time (never a scan of every CDR chunk)."""
    started = call.get("started_at") or call.get("queued_at") or call.get("created_at")
    row = await db.fetch_one(
        """SELECT mos, packet_loss_pct, jitter_avg_ms
             FROM cdrs
            WHERE uuid = $1::text
              AND start_time >= $2::timestamptz - INTERVAL '1 hour'
              AND start_time <= $2::timestamptz + INTERVAL '6 hours'
            ORDER BY start_time DESC LIMIT 1""",
        ids.call_uuid_from_sid(call["call_sid"]), started,
    )
    if row is None or all(row[k] is None for k in ("mos", "packet_loss_pct", "jitter_avg_ms")):
        return None

    def number(value: Optional[Decimal]) -> Optional[float]:
        return float(value) if value is not None else None

    return {
        "inbound": {"mos": number(row["mos"]), "loss_percent": number(row["packet_loss_pct"]),
                    "jitter_ms": number(row["jitter_avg_ms"])},
        "outbound": None,
    }


async def list_events(call_sid: str, customer_id: int, limit: int,
                      after_seq: Optional[int]) -> list[dict]:
    """A call's timeline, oldest first, ``limit + 1`` rows."""
    rows = await db.fetch_all(
        """SELECT event_id, type, at, seq, detail::text AS detail
             FROM pv_call_events
            WHERE call_sid = $1::text AND customer_id = $2::int
              AND ($3::bigint IS NULL OR seq > $3::bigint)
            ORDER BY seq LIMIT $4::int""",
        call_sid, customer_id, after_seq, limit + 1,
    )
    return [{**dict(r), "detail": orjson.loads(r["detail"])} for r in rows]


def _without_flow_urls(value: Any, found: list) -> Any:
    if isinstance(value, str):
        flow_id = flow_urls.flow_id_in(value) if flow_urls.is_flow_document_url(value) else None
        if flow_urls.is_flow_document_url(value):
            found.append(flow_id)
            return None
        return value
    if isinstance(value, dict):
        return {k: _without_flow_urls(v, found) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_flow_urls(v, found) for v in value]
    return value


def event_out(event: Mapping) -> dict:
    """A timeline event as a customer reads it. A flow's documents are fetched
    from the platform's own address: such a URL is never shown; the event
    names the flow instead."""
    found: list = []
    detail = _without_flow_urls(event["detail"], found)
    if found and isinstance(detail, dict):
        named = next((f for f in found if f), None)
        if named:
            detail.setdefault("flow", {"id": named})
    return {**dict(event), "detail": detail}


# ---------------------------------------------------------------------------
# Placing a call
# ---------------------------------------------------------------------------

async def create_call(customer_id: int, is_admin: bool, *, from_number: str, to: str,
                      url: Optional[str] = None, flow_id: Optional[str] = None,
                      flow_draft: bool = False,
                      method: str = "POST", fallback_url: Optional[str] = None,
                      status_callback: Optional[str] = None,
                      status_callback_events: Sequence[str] = ("completed",),
                      timeout: int = DEFAULT_RING_TIMEOUT,
                      time_limit: Optional[int] = None) -> Mapping:
    """Queue an outbound call for ``customer_id`` and return it (``queued``).

    The checks run in the contract's order, each before anything is written:
    ``from`` is an enabled number of the customer -> destination policy ->
    URLs -> call rate and concurrency -> balance. The dispatcher places the
    call; this function never talks to FreeSWITCH.
    """
    number = await db.fetch_one(
        """SELECT a.did, a.enabled, c.status, c.account_sid, c.international_calling_enabled,
                  c.max_concurrent_calls, c.cpm_limit, t.cps_limit
             FROM api_dids a
             JOIN customers c ON c.id = a.customer_id
             LEFT JOIN cps_tiers t ON t.id = c.api_tier_id
            WHERE a.customer_id = $1::int AND a.did = ANY($2::text[])
            ORDER BY a.enabled DESC LIMIT 1""",
        customer_id, did_spellings(from_number),
    )
    if number is None or not number["enabled"]:
        raise PVError("invalid_from_number")
    if number["status"] != "active":
        raise PVError("account_not_active")

    destination = policy.check_destination(
        to, international_enabled=bool(number["international_calling_enabled"]))

    flow_version: Optional[int] = None
    if flow_id is not None:
        # A flow the customer built: the server writes the URL, pinned to the
        # live version (or the draft, for the builder's test call).
        flow = await flow_store.for_call(customer_id, flow_id, draft=flow_draft)
        flow_id, flow_version, url, method = flow["flow_id"], flow["version"], flow["voice_url"], "POST"
    elif url != hello.url_for(number["account_sid"]):
        url = await urls.check(url, "url", customer_id, is_admin, required=True)
    fallback_url = await urls.check(fallback_url, "fallback_url", customer_id, is_admin)
    status_callback = await urls.check(status_callback, "status_callback", customer_id, is_admin)

    await limits.check_call_rate(
        customer_id,
        int(number["cps_limit"] or limits.DEFAULT_CALLS_PER_SECOND),
        int(number["cpm_limit"] or limits.DEFAULT_CALLS_PER_MINUTE),
    )

    call_sid = ids.call_sid_from_uuid(ids.new_call_uuid())
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # One at a time per customer, so that two requests cannot both
            # take the last free call slot.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('pv_calls'), $1::int)", customer_id)
            live = await conn.fetchval(
                "SELECT COUNT(*) FROM pv_calls WHERE customer_id = $1::int AND status = ANY($2::text[])",
                customer_id, list(LIVE_STATUSES),
            )
            if live >= int(number["max_concurrent_calls"] or 0):
                raise PVError("concurrency_limit_reached")
            affordable = await conn.fetchval(
                "SELECT pv_max_call_seconds($1::int, $2::text)", customer_id, destination.e164)
            if not affordable or int(affordable) <= 0:
                raise PVError("insufficient_balance")
            await conn.execute(
                """INSERT INTO pv_calls
                       (call_sid, customer_id, direction, from_number, to_number, status,
                        number_did, voice_url, voice_method, fallback_url, status_callback,
                        status_callback_events, ring_timeout_seconds, max_duration_seconds,
                        queued_at, flow_id, flow_version)
                   VALUES ($1::text, $2::int, 'outbound-api', $3::text, $4::text, 'queued',
                           $5::text, $6::text, $7::text, $8::text, $9::text, $10::text[],
                           $11::int, $12::int, NOW(), $13::text, $14::int)""",
                call_sid, customer_id, e164_of(number["did"]), destination.e164, number["did"],
                url, method, fallback_url, status_callback, list(status_callback_events),
                timeout, min(time_limit or MAX_CALL_SECONDS, int(affordable), MAX_CALL_SECONDS),
                flow_id, flow_version,
            )
            await apply_event(conn, new_event(call_sid, customer_id, "call.queued", {
                "direction": "outbound-api", "to": destination.e164}))
            call = await get_call(conn, call_sid, customer_id)
    return call


def did_spellings(value: str) -> list[str]:
    """The ways one number may be stored in ``api_dids.did``."""
    digits = policy.digits_of(value) or ""
    ten = policy.to_nanp(value)
    spellings = {value.strip(), digits, "+" + digits}
    if ten:
        spellings |= {ten, "1" + ten, "+1" + ten}
    return sorted(s for s in spellings if s and s != "+")


def e164_of(value: str) -> str:
    ten = policy.to_nanp(value)
    if ten:
        return "+1" + ten
    return "+" + (policy.digits_of(value) or "")


# ---------------------------------------------------------------------------
# Commands to a live call
# ---------------------------------------------------------------------------

async def hangup(call: Mapping) -> None:
    """End a call. One that is still in the queue is cancelled without ever
    reaching FreeSWITCH; any other is killed there (``uuid_kill``) and ends
    when the engine reports it."""
    from services import esl_client

    _require_active(call)
    call_sid, customer_id = call["call_sid"], call["customer_id"]
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT status, dispatched_at, answered_at FROM pv_calls "
                "WHERE call_sid = $1::text FOR UPDATE", call_sid)
            if row["status"] in TERMINAL_STATUSES:
                raise PVError("call_not_active")
            await apply_event(conn, new_event(call_sid, customer_id, "command", {"action": "hangup"}))
            if row["status"] == "queued" and row["dispatched_at"] is None:
                await apply_event(conn, new_event(
                    call_sid, customer_id, "call.completed",
                    {"status": "canceled", "ended_by": "api", "duration_seconds": 0},
                    fact="call.completed"))
                return
            answered = row["answered_at"] is not None
    cause = "NORMAL_CLEARING" if answered else "ORIGINATOR_CANCEL"
    outcome = await esl_client.kill_channel(ids.call_uuid_from_sid(call_sid), cause)
    if outcome is None:
        raise PVError("switch_unavailable")
    if outcome is False:
        # FreeSWITCH has no such channel: the call ended (or never started)
        # and its last event is on its way.
        raise PVError("call_not_active")


async def redirect(call: Mapping, is_admin: bool, url: str, method: str) -> None:
    """Point a live call at a new instruction document (K4): store the
    command, then send the call back into the engine, which takes it."""
    from services import esl_client

    _require_in_progress(call)
    call_sid, customer_id = call["call_sid"], call["customer_id"]
    url = await urls.check(url, "url", customer_id, is_admin, required=True)
    command_id = await db.fetch_one(
        """INSERT INTO pv_call_commands (call_sid, customer_id, command, args)
           VALUES ($1::text, $2::int, 'redirect', $3::jsonb) RETURNING id""",
        call_sid, customer_id, orjson.dumps({"url": url, "method": method}).decode(),
    )
    outcome = await esl_client.reenter_call(ids.call_uuid_from_sid(call_sid))
    if outcome is not True:
        # Not delivered: the command must not wait for a later re-entry.
        await db.execute(
            "DELETE FROM pv_call_commands WHERE id = $1::bigint AND taken_at IS NULL",
            command_id["id"])
        raise PVError("switch_unavailable" if outcome is None else "call_not_active")
    await emit(new_event(call_sid, customer_id, "command",
                         {"action": "redirect", "url": urls.for_timeline(url), "method": method}))


async def send_digits(call: Mapping, digits: str) -> None:
    from services import esl_client

    _require_in_progress(call)
    outcome = await esl_client.send_digits(ids.call_uuid_from_sid(call["call_sid"]), digits)
    if outcome is not True:
        raise PVError("switch_unavailable" if outcome is None else "call_not_active")
    await emit(new_event(call["call_sid"], call["customer_id"], "command",
                         {"action": "send_digits", "digits": digits}))


def _require_active(call: Mapping) -> None:
    if call["status"] in TERMINAL_STATUSES:
        raise PVError("call_not_active")


def _require_in_progress(call: Mapping) -> None:
    _require_active(call)
    if call["status"] != "in-progress":
        raise PVError("call_not_in_progress")
