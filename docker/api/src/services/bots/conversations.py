"""Conversation results (B6 ingest) and the conversation / collection / usage /
do-not-call reads (B4).

Ingest rules:

* **Idempotent** on ``call_uuid``: the conversation row is inserted with
  ``ON CONFLICT DO NOTHING``, and every side effect (transcript, collections,
  email, do-not-call, outbound call, usage, webhook) happens in the SAME
  transaction, only when the row was new. A repeat POST changes nothing.
* **Never loses a result**: anything parseable answers 200. If the database
  write fails, the raw result is parked in Redis and replayed by the worker;
  only when Redis is unreachable too does the API answer 503, so FreeSWITCH's
  own retries get another chance.
* Email and the completion webhook are queued in ``bot_outbox`` and delivered
  by the worker: the ingest never waits on SMTP or a customer's server.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import HTTPException

from db import database as db
from services.bots import settings
from services.bots.store import Caller, dumps, fetch_row, jsonb

logger = logging.getLogger(__name__)

OUTCOMES = frozenset({"routed", "collected", "completed", "caller_hangup", "fallback", "failed",
                      "no_answer", "busy", "do_not_call", "voicemail"})
ROUTE_RESULTS = frozenset({"answered", "no_answer", "busy", "failed"})
MOODS = frozenset({"positive", "neutral", "negative", "frustrated"})

#: Redis list the worker replays when the database refused an ingest.
SPILL_KEY = "bab:ingest:spill"

_UUID_RE = re.compile(r"^[A-Za-z0-9\-]{1,64}\Z")
_ID_RE = re.compile(r"^[a-z0-9_]{1,24}\Z")
_E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}\Z")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

MAX_TRANSCRIPT_ENTRIES = 5000
MAX_TRANSCRIPT_TEXT = 4000
MAX_COLLECTIONS = 50
MAX_FIELD_VALUE = 2000


# ---------------------------------------------------------------------------
# Parsing (pure)
# ---------------------------------------------------------------------------
@dataclass
class Result:
    call_uuid: str
    bot_id: int
    customer_id: int
    bot_version: int = 0
    direction: str = "inbound"
    test: bool = False
    outbound_call_id: Optional[int] = None
    caller: Optional[str] = None
    called: Optional[str] = None
    started_at: _dt.datetime = field(default_factory=lambda: _dt.datetime.now(_dt.timezone.utc))
    ended_at: Optional[_dt.datetime] = None
    talk_seconds: int = 0
    segments: int = 1
    outcome: str = "failed"
    routed_to: Optional[str] = None
    route_result: Optional[str] = None
    caller_mood: Optional[str] = None
    collections: list = field(default_factory=list)
    transcript: list = field(default_factory=list)
    model: Optional[str] = None
    error: Optional[str] = None

    def public(self, *, include_transcript: bool) -> dict:
        """The B6 shape (for the developer completion webhook)."""
        out = {
            "call_uuid": self.call_uuid, "bot_id": self.bot_id, "bot_version": self.bot_version,
            "customer_id": self.customer_id, "direction": self.direction, "test": self.test,
            "outbound_call_id": self.outbound_call_id, "caller": self.caller,
            "called": self.called, "started_at": _iso(self.started_at),
            "ended_at": _iso(self.ended_at), "talk_seconds": self.talk_seconds,
            "segments": self.segments, "outcome": self.outcome, "routed_to": self.routed_to,
            "route_result": self.route_result, "caller_mood": self.caller_mood,
            "collections": self.collections, "model": self.model, "error": self.error,
        }
        if include_transcript:
            out["transcript"] = self.transcript
        return out


def _iso(value: Optional[_dt.datetime]) -> Optional[str]:
    return value.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def _short(value: Any, max_len: int) -> Optional[str]:
    if value is None:
        return None
    text = _CONTROL_RE.sub("", str(value)).strip()
    return text[:max_len] or None


def _when(value: Any) -> Optional[_dt.datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.timezone.utc)


def _enum(value: Any, allowed: frozenset) -> Optional[str]:
    return value if isinstance(value, str) and value in allowed else None


def _field_value(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    return _short(value, MAX_FIELD_VALUE)


def _collections(value: Any) -> list[dict]:
    out = []
    for item in (value if isinstance(value, list) else [])[:MAX_COLLECTIONS]:
        if not isinstance(item, dict) or not isinstance(item.get("collect_id"), str):
            continue
        cid = item["collect_id"]
        if not _ID_RE.match(cid):
            continue
        fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
        clean = {k: _field_value(v) for k, v in list(fields.items())[:50]
                 if isinstance(k, str) and _ID_RE.match(k)}
        out.append({"collect_id": cid, "fields": clean})
    return out


def _transcript(value: Any) -> list[dict]:
    out = []
    for item in (value if isinstance(value, list) else [])[:MAX_TRANSCRIPT_ENTRIES]:
        if not isinstance(item, dict):
            continue
        text = _short(item.get("text"), MAX_TRANSCRIPT_TEXT)
        if not text:
            continue
        out.append({"at_ms": max(0, _int(item.get("at_ms"), 0) or 0),
                    "speaker": _short(item.get("speaker"), 16) or "unknown", "text": text})
    return out


def parse_result(body: Any) -> Optional[Result]:
    """A B6 result, or None when the body cannot be used at all (no call id, no
    bot, no customer). Anything else is coerced to the contract's values."""
    if not isinstance(body, dict):
        return None
    call_uuid = body.get("call_uuid")
    bot_id, customer_id = _int(body.get("bot_id")), _int(body.get("customer_id"))
    if not isinstance(call_uuid, str) or not _UUID_RE.match(call_uuid):
        return None
    if bot_id is None or customer_id is None or bot_id <= 0 or customer_id <= 0:
        return None
    outbound_id = _int(body.get("outbound_call_id"))
    direction = body.get("direction")
    if direction not in ("inbound", "outbound"):
        direction = "outbound" if outbound_id else "inbound"
    outcome = _enum(body.get("outcome"), OUTCOMES)
    if outcome is None:
        logger.warning("bot result %s: unknown outcome %r stored as failed",
                       call_uuid, str(body.get("outcome"))[:40])
        outcome = "failed"
    routed = body.get("routed_to")
    return Result(
        call_uuid=call_uuid, bot_id=bot_id, customer_id=customer_id,
        bot_version=max(0, _int(body.get("bot_version"), 0) or 0),
        direction=direction, test=body.get("test") is True,
        outbound_call_id=outbound_id if outbound_id and outbound_id > 0 else None,
        caller=_short(body.get("caller"), 32), called=_short(body.get("called"), 32),
        started_at=_when(body.get("started_at")) or _dt.datetime.now(_dt.timezone.utc),
        ended_at=_when(body.get("ended_at")),
        talk_seconds=min(max(0, _int(body.get("talk_seconds"), 0) or 0), 7 * 86400),
        segments=min(max(1, _int(body.get("segments"), 1) or 1), 100),
        outcome=outcome,
        routed_to=routed if isinstance(routed, str) and (_ID_RE.match(routed)) else None,
        route_result=_enum(body.get("route_result"), ROUTE_RESULTS),
        caller_mood=_enum(body.get("caller_mood"), MOODS),
        collections=_collections(body.get("collections")),
        transcript=_transcript(body.get("transcript")),
        model=_short(body.get("model"), 80), error=_short(body.get("error"), 2000),
    )


# ---------------------------------------------------------------------------
# Outbound call bookkeeping (pure)
# ---------------------------------------------------------------------------
RETRY_OUTCOMES = frozenset({"no_answer", "busy"})


def next_call_state(outcome: str, attempts: int, max_attempts: int) -> str:
    """The contact's status after one attempt ended with ``outcome``:
    ``queued`` again for a retryable outcome with attempts left, otherwise the
    final status (B7)."""
    if outcome in RETRY_OUTCOMES:
        return "queued" if attempts < max_attempts else outcome
    if outcome == "failed":
        return "failed"
    return "done"


def counts_as_conversation(result: Result) -> bool:
    """An outbound attempt that never connected is a call, not a conversation."""
    return not (result.direction == "outbound" and result.outcome in RETRY_OUTCOMES)


def unanswered_on_call(mold: Optional[str], result: Result) -> bool:
    return (mold == "on_call" and result.routed_to == "on_call"
            and result.route_result in ("no_answer", "busy", "failed"))


def do_not_call_number(result: Result) -> Optional[str]:
    """The number that asked not to be called: the contact we dialled, or the
    caller who rang in."""
    number = result.called if result.direction == "outbound" else result.caller
    return number if number and _E164_RE.match(number) else None


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------
async def ingest(body: Any) -> tuple[int, dict]:
    """``POST /bots/fs/conversations``. Returns ``(status_code, body)``."""
    result = parse_result(body)
    if result is None:
        logger.warning("bot result refused: not a usable B6 body")
        return 200, {"status": "ignored", "reason": "unparseable"}
    try:
        return 200, await store_result(result)
    except Exception:  # noqa: BLE001 — never lose a result
        logger.exception("bot result %s: database write failed; parking it", result.call_uuid)
        if await _spill(body):
            return 200, {"status": "queued"}
        return 503, {"status": "error", "detail": "result could not be stored; retry"}


async def _spill(body: Any) -> bool:
    try:
        from db.redis_client import get_client
        rc = await get_client()
        if rc is None:
            return False
        await rc.rpush(SPILL_KEY, json.dumps(body, default=str))
        return True
    except Exception:  # noqa: BLE001
        logger.exception("bot result spill to Redis failed")
        return False


async def replay_spill(limit: int = 50) -> int:
    """Worker: retry parked results (oldest first). Returns how many were stored."""
    try:
        from db.redis_client import get_client
        rc = await get_client()
    except Exception:  # noqa: BLE001
        return 0
    if rc is None:
        return 0
    stored = 0
    for _ in range(limit):
        raw = await rc.lpop(SPILL_KEY)
        if raw is None:
            break
        try:
            body = json.loads(raw)
            result = parse_result(body)
            if result is not None:
                await store_result(result)
                stored += 1
        except Exception:  # noqa: BLE001 — put it back and stop for this tick
            await rc.lpush(SPILL_KEY, raw)
            logger.warning("bot result replay failed; will retry", exc_info=True)
            break
    return stored


async def store_result(result: Result) -> dict:
    """Store one result and every side effect, once (idempotent on call_uuid)."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            bot = await conn.fetchrow(
                "SELECT id, customer_id, name, mold, draft_plan, developer, include_transcript "
                "FROM bots WHERE id = $1::int", result.bot_id)
            if bot is None:
                exists = await conn.fetchval("SELECT 1 FROM customers WHERE id = $1::int",
                                             result.customer_id)
                if not exists:
                    logger.warning("bot result %s: unknown bot %s and customer %s — ignored",
                                   result.call_uuid, result.bot_id, result.customer_id)
                    return {"status": "ignored", "reason": "unknown_bot"}
            elif int(bot["customer_id"]) != result.customer_id:
                logger.warning("bot result %s: customer %s does not own bot %s; using the owner",
                               result.call_uuid, result.customer_id, result.bot_id)
                result.customer_id = int(bot["customer_id"])

            call = None
            if result.outbound_call_id is not None:
                call = await conn.fetchrow(
                    """SELECT c.id, c.attempts, c.status, c.job_id, j.max_attempts, j.retry_minutes
                         FROM bot_outbound_calls c JOIN bot_jobs j ON j.id = c.job_id
                        WHERE c.id = $1::bigint AND c.bot_id = $2::int FOR UPDATE OF c""",
                    result.outbound_call_id, result.bot_id)
                if call is None:
                    result.outbound_call_id = None

            conv_id = await conn.fetchval(
                """INSERT INTO bot_conversations
                       (call_uuid, bot_id, customer_id, bot_version, direction, test,
                        outbound_call_id, caller, called, started_at, ended_at, talk_seconds,
                        segments, outcome, routed_to, route_result, caller_mood,
                        collections_count, model, error)
                   VALUES ($1::text, $2::int, $3::int, $4::int, $5::text, $6::bool, $7::bigint,
                           $8::text, $9::text, $10::timestamptz, $11::timestamptz, $12::int,
                           $13::int, $14::text, $15::text, $16::text, $17::text, $18::int,
                           $19::text, $20::text)
                   ON CONFLICT (call_uuid) DO NOTHING
                   RETURNING id""",
                result.call_uuid, result.bot_id if bot is not None else None, result.customer_id,
                result.bot_version, result.direction, result.test, result.outbound_call_id,
                result.caller, result.called, result.started_at, result.ended_at,
                result.talk_seconds, result.segments, result.outcome, result.routed_to,
                result.route_result, result.caller_mood, len(result.collections),
                result.model, result.error,
            )
            if conv_id is None:
                existing = await conn.fetchval(
                    "SELECT id FROM bot_conversations WHERE call_uuid = $1::text", result.call_uuid)
                return {"status": "duplicate", "conversation_id": existing}

            plan, developer, include_transcript = await _plan_for(conn, bot, result.bot_version)
            if result.transcript:
                await conn.execute(
                    "INSERT INTO bot_transcripts (conversation_id, customer_id, entries) "
                    "VALUES ($1::bigint, $2::int, $3::jsonb)",
                    conv_id, result.customer_id, dumps(result.transcript))

            email_state = await _queue_email(conn, conv_id, bot, result)
            await _store_collections(conn, conv_id, bot, result, plan, email_state)
            await _record_do_not_call(conn, conv_id, result)
            if call is not None:
                await _update_outbound_call(conn, call, conv_id, result)
            await _add_usage(conn, result)
            url = (developer or {}).get("completion_webhook_url")
            if url:
                await conn.execute(
                    """INSERT INTO bot_outbox (kind, conversation_id, customer_id, payload)
                       VALUES ('webhook', $1::bigint, $2::int, $3::jsonb)
                       ON CONFLICT (conversation_id, kind) DO NOTHING""",
                    conv_id, result.customer_id,
                    dumps({"url": url,
                           "body": result.public(include_transcript=include_transcript)}))
            return {"status": "stored", "conversation_id": conv_id}


async def _plan_for(conn, bot, version: int) -> tuple[dict, Optional[dict], bool]:
    """The plan the call ran (labels of the collect groups) and the developer
    settings that go with it: the published version's, or the draft's for a
    test (version 0)."""
    if bot is None:
        return {}, None, False
    if version > 0:
        row = await conn.fetchrow(
            "SELECT plan, developer, include_transcript FROM bot_versions "
            "WHERE bot_id = $1::int AND version = $2::int", bot["id"], version)
        if row is not None:
            return jsonb(row["plan"]) or {}, jsonb(row["developer"]), bool(row["include_transcript"])
    return (jsonb(bot["draft_plan"]) or {}, jsonb(bot["developer"]),
            bool(bot["include_transcript"]))


async def _queue_email(conn, conv_id: int, bot, result: Result) -> Optional[str]:
    """Queue the conversation's one email (B8) when it produced collections or
    an unanswered on-call incident. Returns the email state for its
    collections, or None when no email is due."""
    mold = bot["mold"] if bot is not None else None
    if not result.collections and not unanswered_on_call(mold, result):
        return None
    from services.bots.mailer import recipients
    configured = settings.email_configured() and bool(await recipients(conn))
    state = "pending" if configured else "not_configured"
    await conn.execute(
        """INSERT INTO bot_outbox (kind, conversation_id, customer_id, status)
           VALUES ('email', $1::bigint, $2::int, $3::text)
           ON CONFLICT (conversation_id, kind) DO NOTHING""",
        conv_id, result.customer_id, state)
    return state


async def _store_collections(conn, conv_id: int, bot, result: Result, plan: dict,
                             email_state: Optional[str]) -> None:
    labels = {g.get("id"): g.get("label") for g in plan.get("collect") or []
              if isinstance(g, dict)}
    for item in result.collections:
        await conn.execute(
            """INSERT INTO bot_collections (conversation_id, bot_id, customer_id, collect_id,
                                            label, fields, caller, email_state)
               VALUES ($1::bigint, $2::int, $3::int, $4::text, $5::text, $6::jsonb, $7::text,
                       $8::text)""",
            conv_id, bot["id"] if bot is not None else None, result.customer_id,
            item["collect_id"], (labels.get(item["collect_id"]) or item["collect_id"])[:80],
            dumps(item["fields"]), result.caller if result.direction == "inbound" else result.called,
            email_state or "not_configured",
        )


async def _record_do_not_call(conn, conv_id: int, result: Result) -> None:
    if result.outcome != "do_not_call":
        return
    number = do_not_call_number(result)
    if number:
        await conn.execute(
            """INSERT INTO bot_do_not_call (customer_id, number, bot_id, conversation_id)
               VALUES ($1::int, $2::text, $3::int, $4::bigint)
               ON CONFLICT (customer_id, number) DO NOTHING""",
            result.customer_id, number, result.bot_id, conv_id)


async def _update_outbound_call(conn, call, conv_id: int, result: Result) -> None:
    attempts = int(call["attempts"])
    if call["status"] == "cancelled":
        new_status = "cancelled"
    else:
        new_status = next_call_state(result.outcome, attempts, int(call["max_attempts"]))
    await conn.execute(
        """UPDATE bot_outbound_calls
              SET status = $2::text, outcome = $3::text, caller_mood = $4::text,
                  conversation_id = $5::bigint, claimed_at = NULL, updated_at = NOW(),
                  next_attempt_at = CASE WHEN $2::text = 'queued'
                                         THEN NOW() + make_interval(mins => $6::int)
                                         ELSE next_attempt_at END
            WHERE id = $1::bigint""",
        call["id"], new_status, result.outcome, result.caller_mood, conv_id,
        int(call["retry_minutes"]))
    await complete_job_if_done(conn, int(call["job_id"]))


async def complete_job_if_done(conn, job_id: int) -> None:
    await conn.execute(
        """UPDATE bot_jobs SET status = 'completed', completed_at = NOW(), updated_at = NOW()
            WHERE id = $1::int AND status = 'active'
              AND NOT EXISTS (SELECT 1 FROM bot_outbound_calls
                               WHERE job_id = $1::int AND status IN ('queued', 'calling'))""",
        job_id)


async def _add_usage(conn, result: Result) -> None:
    day = result.started_at.astimezone(_dt.timezone.utc).date()
    await conn.execute(
        """INSERT INTO bot_usage_daily (customer_id, day, conversations, talk_seconds, outbound_calls)
           VALUES ($1::int, $2::date, $3::int, $4::bigint, $5::int)
           ON CONFLICT (customer_id, day) DO UPDATE
              SET conversations = bot_usage_daily.conversations + EXCLUDED.conversations,
                  talk_seconds = bot_usage_daily.talk_seconds + EXCLUDED.talk_seconds,
                  outbound_calls = bot_usage_daily.outbound_calls + EXCLUDED.outbound_calls""",
        result.customer_id, day, 1 if counts_as_conversation(result) else 0,
        result.talk_seconds, 1 if result.direction == "outbound" else 0)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
_SUMMARY_COLUMNS = """
    c.id, c.bot_id, c.bot_version, c.direction, c.test, c.caller, c.called,
    c.started_at, c.ended_at, c.talk_seconds, c.outcome, c.routed_to, c.route_result,
    c.caller_mood, c.collections_count,
    EXISTS (SELECT 1 FROM bot_transcripts t WHERE t.conversation_id = c.id) AS has_transcript
"""

_SUMMARY_KEYS = ("id", "bot_id", "bot_version", "direction", "test", "caller", "called",
                 "started_at", "ended_at", "talk_seconds", "outcome", "routed_to",
                 "route_result", "caller_mood", "collections_count", "has_transcript")


def summary(row) -> dict:
    return {k: row[k] for k in _SUMMARY_KEYS}


def parse_when(value: Optional[str], name: str, *, end: bool = False) -> Optional[_dt.datetime]:
    """A ``from`` / ``to`` query value: an ISO date or date-time. A bare date
    used as ``to`` covers that whole day."""
    if value in (None, ""):
        return None
    try:
        if len(value) == 10:
            day = _dt.date.fromisoformat(value)
            moment = _dt.datetime.combine(day, _dt.time.min, tzinfo=_dt.timezone.utc)
            return moment + _dt.timedelta(days=1) if end else moment
        parsed = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} must be a date or date-time")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.timezone.utc)


async def list_conversations(caller: Caller, bot_id: int, *, date_from: Optional[str],
                             date_to: Optional[str], outcome: Optional[str], limit: int,
                             offset: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await fetch_row(conn, bot_id, caller.scope())
        start = parse_when(date_from, "from")
        end = parse_when(date_to, "to", end=True)
        if outcome is not None and outcome not in OUTCOMES:
            raise HTTPException(status_code=422, detail="Unknown outcome")
        where = ("c.bot_id = $1::int AND ($2::timestamptz IS NULL OR c.started_at >= $2::timestamptz)"
                 " AND ($3::timestamptz IS NULL OR c.started_at < $3::timestamptz)"
                 " AND ($4::text IS NULL OR c.outcome = $4::text)")
        args = (int(bot_id), start, end, outcome)
        total = await conn.fetchval(f"SELECT COUNT(*) FROM bot_conversations c WHERE {where}", *args)
        rows = await conn.fetch(
            f"SELECT {_SUMMARY_COLUMNS} FROM bot_conversations c WHERE {where} "
            "ORDER BY c.started_at DESC, c.id DESC LIMIT $5::int OFFSET $6::int",
            *args, limit, offset)
    return {"items": [summary(r) for r in rows], "total": int(total)}


_COLLECTION_SELECT = """
    SELECT k.id, k.bot_id, b.name AS bot_name, k.conversation_id, k.collect_id, k.label,
           k.fields, k.caller, k.created_at, k.email_state
      FROM bot_collections k
      LEFT JOIN bots b ON b.id = k.bot_id
"""


def collection(row) -> dict:
    return {"id": row["id"], "bot_id": row["bot_id"], "bot_name": row["bot_name"],
            "conversation_id": row["conversation_id"], "collect_id": row["collect_id"],
            "label": row["label"], "fields": jsonb(row["fields"]) or {},
            "caller": row["caller"], "created_at": row["created_at"],
            "emailed": row["email_state"]}


async def get_conversation(caller: Caller, conversation_id: int) -> dict:
    scope = caller.scope()
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {_SUMMARY_COLUMNS} FROM bot_conversations c "
            "WHERE c.id = $1::bigint AND ($2::int IS NULL OR c.customer_id = $2::int)",
            int(conversation_id), scope)
        if row is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        kept = await conn.fetch(_COLLECTION_SELECT + " WHERE k.conversation_id = $1::bigint "
                                "ORDER BY k.id", int(conversation_id))
        transcript = await conn.fetchval(
            "SELECT entries FROM bot_transcripts WHERE conversation_id = $1::bigint",
            int(conversation_id))
    out = summary(row)
    out["collections"] = [collection(r) for r in kept]
    out["transcript"] = jsonb(transcript) if transcript is not None else None
    return out


async def list_collections(caller: Caller, *, customer_id: Optional[int], bot_id: Optional[int],
                           limit: int, offset: int) -> dict:
    scope = caller.scope(customer_id)
    where = ("($1::int IS NULL OR k.customer_id = $1::int)"
             " AND ($2::int IS NULL OR k.bot_id = $2::int)")
    total = (await db.fetch_one(f"SELECT COUNT(*) AS n FROM bot_collections k WHERE {where}",
                                scope, bot_id))["n"]
    rows = await db.fetch_all(
        _COLLECTION_SELECT + f" WHERE {where} ORDER BY k.created_at DESC, k.id DESC "
        "LIMIT $3::int OFFSET $4::int", scope, bot_id, limit, offset)
    return {"items": [collection(r) for r in rows], "total": int(total)}


MAX_USAGE_DAYS = 366


async def usage(caller: Caller, *, customer_id: Optional[int], date_from: Optional[str],
                date_to: Optional[str]) -> dict:
    """Per-day counters (UTC days) with every day of the range present, and
    totals. Default range: the last 30 days. Admins without ``customer_id``
    get the whole platform."""
    scope = caller.scope(customer_id)
    today = _dt.datetime.now(_dt.timezone.utc).date()
    try:
        end = _dt.date.fromisoformat(date_to) if date_to else today
        start = _dt.date.fromisoformat(date_from) if date_from else end - _dt.timedelta(days=29)
    except ValueError:
        raise HTTPException(status_code=422, detail="from and to must be dates like 2026-12-03")
    if start > end:
        raise HTTPException(status_code=422, detail="from must not be after to")
    if (end - start).days >= MAX_USAGE_DAYS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_USAGE_DAYS} days at a time")
    rows = await db.fetch_all(
        """SELECT day, SUM(conversations)::int AS conversations,
                  SUM(talk_seconds)::bigint AS talk_seconds,
                  SUM(outbound_calls)::int AS outbound_calls
             FROM bot_usage_daily
            WHERE ($1::int IS NULL OR customer_id = $1::int)
              AND day BETWEEN $2::date AND $3::date
            GROUP BY day""", scope, start, end)
    by_day = {r["day"]: r for r in rows}
    days, totals = [], {"conversations": 0, "talk_seconds": 0, "outbound_calls": 0}
    cursor = start
    while cursor <= end:
        r = by_day.get(cursor)
        entry = {"day": cursor.isoformat(),
                 "conversations": int(r["conversations"]) if r else 0,
                 "talk_seconds": int(r["talk_seconds"]) if r else 0,
                 "outbound_calls": int(r["outbound_calls"]) if r else 0}
        for key in totals:
            totals[key] += entry[key]
        days.append(entry)
        cursor += _dt.timedelta(days=1)
    return {"days": days, "totals": totals}


async def list_do_not_call(caller: Caller, *, customer_id: Optional[int], limit: int,
                           offset: int) -> dict:
    scope = caller.scope(customer_id)
    total = (await db.fetch_one(
        "SELECT COUNT(*) AS n FROM bot_do_not_call WHERE ($1::int IS NULL OR customer_id = $1::int)",
        scope))["n"]
    rows = await db.fetch_all(
        """SELECT d.id, d.customer_id, d.number, d.bot_id, b.name AS bot_name,
                  d.conversation_id, d.created_at
             FROM bot_do_not_call d LEFT JOIN bots b ON b.id = d.bot_id
            WHERE ($1::int IS NULL OR d.customer_id = $1::int)
            ORDER BY d.created_at DESC, d.id DESC LIMIT $2::int OFFSET $3::int""",
        scope, limit, offset)
    return {"items": [dict(r) for r in rows], "total": int(total)}


async def delete_do_not_call(caller: Caller, entry_id: int) -> None:
    row = await db.fetch_one(
        "DELETE FROM bot_do_not_call WHERE id = $1::int "
        "AND ($2::int IS NULL OR customer_id = $2::int) RETURNING id",
        int(entry_id), caller.scope())
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
