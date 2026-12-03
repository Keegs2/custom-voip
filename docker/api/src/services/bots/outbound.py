"""Operations Worker jobs and the outbound dialler (contract B7).

A job is a list of contacts to call for one purpose. The worker dials them:

* only inside the job's calling window (its time zone, days and hours);
* at most ``BOTS_OUTBOUND_CONCURRENCY`` calls at once per customer;
* retrying ``no_answer`` / ``busy`` after ``retry_minutes``, up to
  ``max_attempts``;
* never a number on the customer's do-not-call list (``skipped_do_not_call``).

**No double dial.** A contact is claimed in one transaction (``queued`` ->
``calling``, attempts + 1) under a per-customer advisory lock and
``FOR UPDATE SKIP LOCKED``, so two API workers (or a restarted one) can never
claim the same contact twice. The ESL request is sent only after the claim
commits. If ESL refuses it, the claim is undone (nothing was dialled). If the
API dies between the claim and the request, the contact stays ``calling`` and
is closed as ``failed`` after :data:`STALE_CALLING_MINUTES` — it is never
re-dialled, because nobody can know whether the call went out.

The API never builds a dial string: it asks FreeSWITCH to run
``bab_originate.lua <outbound_call_id>``, which reads the row from
``bab_fs_outbound_call`` and validates everything itself.
"""
from __future__ import annotations

import datetime as _dt
import logging
import zoneinfo
from typing import Any, Callable, Optional

from fastapi import HTTPException

from db import database as db
from services import number_ownership
from services.bots import molds, settings
from services.bots.store import BotIssuesError, Caller, customer_context, fetch_row, jsonb
from services.bots.validation import (
    CustomerContext, IssueCollector, check_text, check_time, check_time_zone,
    classify_destination,
)

logger = logging.getLogger(__name__)

MAX_CONTACTS = 500
MAX_JOB_NAME = 80
MAX_PURPOSE = 600
MAX_NOTES = 300
MAX_CONTACT_NAME = 80
STALE_CALLING_MINUTES = 60
ESL_RETRY_SECONDS = 60

CALL_STATUSES = ("queued", "calling", "done", "no_answer", "busy", "failed",
                 "skipped_do_not_call", "cancelled")


# ---------------------------------------------------------------------------
# Calling window (pure)
# ---------------------------------------------------------------------------
def in_window(window: dict, now_utc: _dt.datetime) -> bool:
    """True when ``now_utc`` falls inside ``{time_zone, start, end, days}``."""
    try:
        local = now_utc.astimezone(zoneinfo.ZoneInfo(window["time_zone"]))
    except (KeyError, zoneinfo.ZoneInfoNotFoundError, ValueError):
        return False
    if local.isoweekday() not in set(window.get("days") or []):
        return False
    minute = local.hour * 60 + local.minute
    start = _hhmm(window["start"])
    end = _hhmm(window["end"])
    return start <= minute < end


def _hhmm(value: str) -> int:
    if value == "24:00":
        return 24 * 60
    h, m = value.split(":")
    return int(h) * 60 + int(m)


# ---------------------------------------------------------------------------
# Job validation (pure)
# ---------------------------------------------------------------------------
def validate_job(body: dict, ctx: CustomerContext) -> tuple[list, list[dict]]:
    """``(issues, contacts)``: every problem with a job request, and the
    contacts normalised (duplicates by number dropped, first one kept)."""
    out = IssueCollector()
    check_text(out, body.get("name"), "name", "Job name", max_len=MAX_JOB_NAME, required=True)
    check_text(out, body.get("purpose"), "purpose", "Purpose", max_len=MAX_PURPOSE,
               required=True, multiline=True)
    if not isinstance(body.get("caller_id"), str) or not body.get("caller_id"):
        out.add("caller_id", "required", "Choose the number the calls come from.")
    window = body.get("window")
    if not isinstance(window, dict):
        out.add("window", "required", "Set the calling window.")
    else:
        check_time_zone(out, window.get("time_zone"), "window.time_zone")
        start = check_time(out, window.get("start"), "window.start", "Start time")
        end = check_time(out, window.get("end"), "window.end", "End time", allow_24=True)
        if start is not None and end is not None and end <= start:
            out.add("window.end", "invalid_time", "The window must end after it starts.")
        days = window.get("days")
        if (not isinstance(days, list) or not days
                or not all(isinstance(d, int) and not isinstance(d, bool) and 1 <= d <= 7
                           for d in days)):
            out.add("window.days", "invalid_value", "Choose the days to call (1 = Monday … 7 = Sunday).")
    for key, lo, hi, label in (("max_attempts", 1, 5, "Attempts"),
                               ("retry_minutes", 5, 1440, "Minutes between attempts")):
        value = body.get(key)
        if not (isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi):
            out.add(key, "invalid_value", f"{label} must be {lo} to {hi}.")
    if not isinstance(body.get("leave_voicemail"), bool):
        out.add("leave_voicemail", "invalid_type", "Must be true or false.")

    contacts = body.get("contacts")
    clean: list[dict] = []
    if not isinstance(contacts, list) or not contacts:
        out.add("contacts", "required", "Add at least one contact.")
        contacts = contacts if isinstance(contacts, list) else []
    if len(contacts) > MAX_CONTACTS:
        out.add("contacts", "too_many", f"At most {MAX_CONTACTS} contacts in one job.")
        contacts = contacts[:MAX_CONTACTS]
    seen: set[str] = set()
    for i, contact in enumerate(contacts):
        path = f"contacts[{i}]"
        if not isinstance(contact, dict):
            out.add(path, "invalid_type", "Each contact must be an object.")
            continue
        name = check_text(out, contact.get("name"), f"{path}.name", "Name",
                          max_len=MAX_CONTACT_NAME, required=True)
        notes = check_text(out, contact.get("notes"), f"{path}.notes", "Notes",
                           max_len=MAX_NOTES)
        number = contact.get("number")
        if not isinstance(number, str) or not number:
            out.add(f"{path}.number", "required", "Enter the number to call.")
            continue
        normal = number_ownership.normalize_did(number)
        problem = classify_destination(normal, international=ctx.international_calling_enabled)
        if problem:
            out.add(f"{path}.number", *problem)
            continue
        if normal in seen:
            continue
        seen.add(normal)
        clean.append({"name": (name or "").strip(), "number": normal,
                      "notes": (notes or "").strip() or None})
    return out.items, clean


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------
async def _outbound_bot(conn, caller: Caller, bot_id: int, *, lock: bool = False):
    row = await fetch_row(conn, bot_id, caller.scope(), lock=lock)
    if molds.mold_direction(row["mold"]) != "outbound":
        raise HTTPException(status_code=409, detail="Only an Operations Worker bot places calls")
    return row


async def create_job(caller: Caller, bot_id: int, body: dict) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            bot = await _outbound_bot(conn, caller, bot_id, lock=True)
            if bot["status"] != "live" or bot["published_version"] is None:
                raise HTTPException(status_code=409,
                                    detail="Publish the bot (and resume it if paused) first")
            ctx = await customer_context(bot["customer_id"], conn)
            issues, contacts = validate_job(body, ctx)
            if issues:
                raise BotIssuesError(issues)
            caller_id = number_ownership.normalize_did(body["caller_id"])
            inv = await number_ownership.inventory_row(caller_id, conn)
            if not number_ownership.is_assigned_to(inv, bot["customer_id"]):
                raise HTTPException(status_code=422,
                                    detail="caller_id must be a number assigned to the account")
            dnc = {r["number"] for r in await conn.fetch(
                "SELECT number FROM bot_do_not_call WHERE customer_id = $1::int",
                bot["customer_id"])}
            window = {k: body["window"][k] for k in ("time_zone", "start", "end")}
            window["days"] = sorted(set(body["window"]["days"]))
            job_id = await conn.fetchval(
                """INSERT INTO bot_jobs (bot_id, customer_id, name, purpose, caller_id,
                                         call_window, max_attempts, retry_minutes,
                                         leave_voicemail, created_by)
                   VALUES ($1::int, $2::int, $3::text, $4::text, $5::text, $6::jsonb,
                           $7::int, $8::int, $9::bool,
                           (SELECT id FROM users WHERE id = $10::int))
                   RETURNING id""",
                int(bot_id), bot["customer_id"], body["name"].strip(), body["purpose"].strip(),
                caller_id, _json(window), body["max_attempts"], body["retry_minutes"],
                body["leave_voicemail"], caller.user_id)
            await conn.executemany(
                """INSERT INTO bot_outbound_calls (job_id, bot_id, customer_id, position,
                                                   contact_name, destination, notes, status)
                   VALUES ($1::int, $2::int, $3::int, $4::int, $5::text, $6::text, $7::text,
                           $8::text)""",
                [(job_id, int(bot_id), bot["customer_id"], i, c["name"], c["number"], c["notes"],
                  "skipped_do_not_call" if c["number"] in dnc else "queued")
                 for i, c in enumerate(contacts)])
            from services.bots.conversations import complete_job_if_done
            await complete_job_if_done(conn, job_id)
            return await _job_detail(conn, job_id)


def _json(value: Any) -> str:
    import json
    return json.dumps(value, separators=(",", ":"))


_JOB_COLUMNS = """
    j.id, j.bot_id, j.name, j.purpose, j.caller_id, j.call_window, j.max_attempts,
    j.retry_minutes, j.leave_voicemail, j.status, j.created_at, j.completed_at, j.cancelled_at
"""


def _job(row, counts: dict) -> dict:
    return {"id": row["id"], "bot_id": row["bot_id"], "name": row["name"],
            "purpose": row["purpose"], "caller_id": row["caller_id"],
            "window": jsonb(row["call_window"]), "max_attempts": row["max_attempts"],
            "retry_minutes": row["retry_minutes"], "leave_voicemail": row["leave_voicemail"],
            "status": row["status"], "created_at": row["created_at"],
            "completed_at": row["completed_at"], "cancelled_at": row["cancelled_at"],
            "counts": counts}


async def _counts(conn, job_ids: list[int]) -> dict[int, dict]:
    rows = await conn.fetch(
        "SELECT job_id, status, COUNT(*)::int AS n FROM bot_outbound_calls "
        "WHERE job_id = ANY($1::int[]) GROUP BY job_id, status", job_ids)
    out = {jid: dict({s: 0 for s in CALL_STATUSES}, total=0) for jid in job_ids}
    for r in rows:
        out[r["job_id"]][r["status"]] = r["n"]
        out[r["job_id"]]["total"] += r["n"]
    return out


async def list_jobs(caller: Caller, bot_id: int) -> list[dict]:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await _outbound_bot(conn, caller, bot_id)
        rows = await conn.fetch(
            f"SELECT {_JOB_COLUMNS} FROM bot_jobs j WHERE j.bot_id = $1::int "
            "ORDER BY j.created_at DESC, j.id DESC", int(bot_id))
        counts = await _counts(conn, [r["id"] for r in rows])
    return [_job(r, counts[r["id"]]) for r in rows]


async def _job_detail(conn, job_id: int) -> dict:
    row = await conn.fetchrow(f"SELECT {_JOB_COLUMNS} FROM bot_jobs j WHERE j.id = $1::int", job_id)
    counts = await _counts(conn, [job_id])
    calls = await conn.fetch(
        """SELECT id, contact_name, destination, notes, status, attempts, outcome, caller_mood,
                  conversation_id, last_attempt_at, next_attempt_at
             FROM bot_outbound_calls WHERE job_id = $1::int ORDER BY position""", job_id)
    conv_ids = [c["conversation_id"] for c in calls if c["conversation_id"]]
    kept: dict[int, list] = {}
    if conv_ids:
        for k in await conn.fetch(
                "SELECT conversation_id, collect_id, label, fields FROM bot_collections "
                "WHERE conversation_id = ANY($1::bigint[]) ORDER BY id", conv_ids):
            kept.setdefault(k["conversation_id"], []).append(
                {"collect_id": k["collect_id"], "label": k["label"],
                 "fields": jsonb(k["fields"]) or {}})
    out = _job(row, counts[job_id])
    out["contacts"] = [{
        "id": c["id"], "name": c["contact_name"], "number": c["destination"],
        "notes": c["notes"], "status": c["status"], "attempts": c["attempts"],
        "outcome": c["outcome"], "caller_mood": c["caller_mood"],
        "collections": kept.get(c["conversation_id"], []),
        "conversation_id": c["conversation_id"], "last_attempt_at": c["last_attempt_at"],
        "next_attempt_at": c["next_attempt_at"] if c["status"] == "queued" else None,
    } for c in calls]
    return out


async def _scoped_job(conn, caller: Caller, job_id: int, *, lock: bool = False):
    q = ("SELECT j.id, j.status FROM bot_jobs j JOIN bots b ON b.id = j.bot_id "
         "WHERE j.id = $1::int AND b.deleted_at IS NULL "
         "AND ($2::int IS NULL OR j.customer_id = $2::int)")
    row = await conn.fetchrow(q + (" FOR UPDATE OF j" if lock else ""), int(job_id),
                              caller.scope())
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return row


async def get_job(caller: Caller, job_id: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await _scoped_job(conn, caller, job_id)
        return await _job_detail(conn, int(job_id))


async def cancel_job(caller: Caller, job_id: int) -> dict:
    """Queued contacts are cancelled; a call already ringing finishes normally."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await _scoped_job(conn, caller, job_id, lock=True)
            if row["status"] == "active":
                await conn.execute(
                    "UPDATE bot_outbound_calls SET status = 'cancelled', updated_at = NOW() "
                    "WHERE job_id = $1::int AND status = 'queued'", int(job_id))
                await conn.execute(
                    "UPDATE bot_jobs SET status = 'cancelled', cancelled_at = NOW(), "
                    "updated_at = NOW() WHERE id = $1::int", int(job_id))
            return await _job_detail(conn, int(job_id))


# ---------------------------------------------------------------------------
# The dialler (worker)
# ---------------------------------------------------------------------------
async def _default_send(outbound_call_id: int) -> bool:
    """Ask FreeSWITCH to run the call script for one contact. True when
    FreeSWITCH accepted the job (``+OK``)."""
    from services.esl_client import get_esl_client
    from services.validators import assert_digits
    command = f"luarun bab_originate.lua {assert_digits(outbound_call_id, 'outbound_call_id')}"
    reply = await get_esl_client().bgapi(command, timeout=10.0)
    return bool(reply) and reply.strip().startswith("+OK")


#: Test seam: replaced by a fake in the tests (no FreeSWITCH there).
send_originate: Callable[[int], Any] = _default_send


async def close_stale_calls(conn) -> int:
    """Contacts left ``calling`` with no result for too long (the API died
    between claim and result, or the result was lost): closed as ``failed``,
    never re-dialled."""
    rows = await conn.fetch(
        """UPDATE bot_outbound_calls
              SET status = 'failed', error = 'no result from the call', claimed_at = NULL,
                  updated_at = NOW()
            WHERE status = 'calling'
              AND claimed_at < NOW() - make_interval(mins => $1::int)
        RETURNING job_id""", STALE_CALLING_MINUTES)
    from services.bots.conversations import complete_job_if_done
    for job_id in {r["job_id"] for r in rows}:
        await complete_job_if_done(conn, job_id)
    return len(rows)


async def _customers_with_due_calls(conn) -> list[int]:
    rows = await conn.fetch(
        """SELECT DISTINCT c.customer_id
             FROM bot_outbound_calls c
             JOIN bot_jobs j ON j.id = c.job_id AND j.status = 'active'
             JOIN bots b ON b.id = c.bot_id AND b.deleted_at IS NULL AND b.status = 'live'
             JOIN customers cu ON cu.id = c.customer_id AND cu.status = 'active'
                              AND cu.bots_enabled
            WHERE c.status = 'queued' AND c.next_attempt_at <= NOW()""")
    return [r["customer_id"] for r in rows]


async def claim_calls(conn, customer_id: int, now_utc: _dt.datetime) -> list[int]:
    """Claim up to the free concurrency of ``customer_id``: due, queued
    contacts of live bots whose window is open now. One transaction, one
    advisory lock per customer: exact under any number of API workers."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('bab_outbound'), $1::int)",
                           customer_id)
        calling = await conn.fetchval(
            "SELECT COUNT(*) FROM bot_outbound_calls WHERE customer_id = $1::int "
            "AND status = 'calling'", customer_id)
        free = settings.outbound_concurrency() - int(calling)
        if free <= 0:
            return []
        candidates = await conn.fetch(
            """SELECT c.id, c.destination, j.call_window
                 FROM bot_outbound_calls c
                 JOIN bot_jobs j ON j.id = c.job_id AND j.status = 'active'
                 JOIN bots b ON b.id = c.bot_id AND b.deleted_at IS NULL AND b.status = 'live'
                WHERE c.customer_id = $1::int AND c.status = 'queued'
                  AND c.next_attempt_at <= NOW()
                ORDER BY c.next_attempt_at, c.job_id, c.position
                FOR UPDATE OF c SKIP LOCKED
                LIMIT 200""", customer_id)
        dnc = {r["number"] for r in await conn.fetch(
            "SELECT number FROM bot_do_not_call WHERE customer_id = $1::int", customer_id)}
        claimed: list[int] = []
        for cand in candidates:
            if cand["destination"] in dnc:
                await conn.execute(
                    "UPDATE bot_outbound_calls SET status = 'skipped_do_not_call', "
                    "updated_at = NOW() WHERE id = $1::bigint", cand["id"])
                continue
            if len(claimed) >= free or not in_window(jsonb(cand["call_window"]), now_utc):
                continue
            await conn.execute(
                """UPDATE bot_outbound_calls
                      SET status = 'calling', attempts = attempts + 1, claimed_at = NOW(),
                          last_attempt_at = NOW(), updated_at = NOW()
                    WHERE id = $1::bigint AND status = 'queued'""", cand["id"])
            claimed.append(int(cand["id"]))
        return claimed


async def _unclaim(conn, call_id: int) -> None:
    """ESL did not take the request: nothing was dialled, so undo the claim and
    try again a little later."""
    await conn.execute(
        """UPDATE bot_outbound_calls
              SET status = 'queued', attempts = GREATEST(attempts - 1, 0), claimed_at = NULL,
                  next_attempt_at = NOW() + make_interval(secs => $2::int), updated_at = NOW()
            WHERE id = $1::bigint AND status = 'calling'""", call_id, ESL_RETRY_SECONDS)


async def dial_tick(now_utc: Optional[_dt.datetime] = None) -> int:
    """One pass of the dialler. Returns how many calls were handed to FreeSWITCH."""
    if not settings.bots_enabled():
        return 0
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    pool = await db.get_pool()
    sent = 0
    async with pool.acquire() as conn:
        await close_stale_calls(conn)
        for customer_id in await _customers_with_due_calls(conn):
            for call_id in await claim_calls(conn, customer_id, now_utc):
                try:
                    accepted = await send_originate(call_id)
                except Exception:  # noqa: BLE001
                    logger.exception("bab originate %s: ESL request failed", call_id)
                    accepted = False
                if accepted:
                    sent += 1
                else:
                    await _unclaim(conn, call_id)
        # A job whose last contact was just skipped (do-not-call) is complete.
        await conn.execute(
            """UPDATE bot_jobs j SET status = 'completed', completed_at = NOW(), updated_at = NOW()
                WHERE j.status = 'active'
                  AND NOT EXISTS (SELECT 1 FROM bot_outbound_calls c
                                   WHERE c.job_id = j.id AND c.status IN ('queued', 'calling'))""")
    return sent
