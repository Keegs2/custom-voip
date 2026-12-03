"""Bots, published versions and number bindings (PostgreSQL).

Every function takes a :class:`Caller` and scopes by tenant: a tenant only
ever sees and changes its own customer's bots (another customer's bot is a
404, never a 403, so existence does not leak); a platform admin acts on any
customer and passes ``customer_id`` where a customer must be named.

The draft plan is compiled on EVERY save (``draft_plan`` / ``draft_ok``), so
FreeSWITCH's test code always runs exactly what the builder shows.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from fastapi import HTTPException

from db import database as db
from services import number_ownership
from services.bots import compiler, instructions, molds, voices
from services.bots.validation import BotDraft, CustomerContext, blocks_save, validate_bot

logger = logging.getLogger(__name__)

E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}\Z")

#: The star code a softphone dials to run a bot's draft (B5).
TEST_CODE_PREFIX = "*268"


# ---------------------------------------------------------------------------
# Who is asking
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Caller:
    user_id: Optional[int]
    role: str
    customer_id: Optional[int]

    @classmethod
    def from_claims(cls, claims: dict) -> "Caller":
        try:
            uid = int(claims.get("sub"))
        except (TypeError, ValueError):
            uid = None
        cid = claims.get("customer_id")
        return cls(uid, str(claims.get("role") or ""), int(cid) if cid is not None else None)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def scope(self, requested: Optional[int] = None) -> Optional[int]:
        """The customer to filter by: a tenant's own (whatever it asked for);
        for an admin the requested customer, or None for all customers."""
        if self.is_admin:
            return int(requested) if requested is not None else None
        if self.customer_id is None:
            raise HTTPException(status_code=403, detail="Token is missing a customer scope")
        return self.customer_id

    def target_customer(self, requested: Optional[int]) -> int:
        """The customer a new object belongs to: a tenant's own; an admin must
        name one."""
        scoped = self.scope(requested)
        if scoped is None:
            raise HTTPException(status_code=422, detail="customer_id is required")
        return scoped


def jsonb(value: Any) -> Any:
    """asyncpg returns jsonb as text (no codec is registered): decode it."""
    if isinstance(value, (str, bytes)):
        return json.loads(value)
    return value


def dumps(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, separators=(",", ":"))


class BotIssuesError(Exception):
    """A save or publish refused for these issues. The router answers 422
    ``{"detail": "validation_failed", "issues": [...]}`` (B4)."""

    def __init__(self, issues):
        super().__init__(f"{len(issues)} issue(s)")
        self.issues = list(issues)

    def body(self) -> dict:
        return {"detail": "validation_failed", "issues": [i.as_dict() for i in self.issues]}


def issues_response(issues) -> BotIssuesError:
    return BotIssuesError(issues)


# ---------------------------------------------------------------------------
# Customer facts for validation / compilation
# ---------------------------------------------------------------------------
async def customer_context(customer_id: int, conn=None) -> CustomerContext:
    q_cust = ("SELECT id, name, COALESCE(international_calling_enabled, false) AS intl "
              "FROM customers WHERE id = $1::int")
    q_ext = ("SELECT extension FROM extensions "
             "WHERE customer_id = $1::int AND COALESCE(status, 'active') = 'active'")
    if conn is not None:
        cust = await conn.fetchrow(q_cust, int(customer_id))
        exts = await conn.fetch(q_ext, int(customer_id))
    else:
        cust = await db.fetch_one(q_cust, int(customer_id))
        exts = await db.fetch_all(q_ext, int(customer_id))
    if cust is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    return CustomerContext(
        customer_id=int(cust["id"]), name=cust["name"] or "",
        international_calling_enabled=bool(cust["intl"]),
        extensions=frozenset(str(r["extension"]) for r in exts),
    )


def draft_of(row) -> BotDraft:
    return BotDraft(
        mold=row["mold"], mode=row["mode"], name=row["name"], voice=row["voice"],
        answers=jsonb(row["answers"]) or {}, developer=jsonb(row["developer"]),
        include_transcript=bool(row["include_transcript"]), language=row["language"],
    )


# ---------------------------------------------------------------------------
# Serialisation (B3)
# ---------------------------------------------------------------------------
_BOT_SELECT = """
    SELECT b.*, n.did AS number
      FROM bots b
      LEFT JOIN bot_numbers n ON n.bot_id = b.id
"""


def record(row, *, full: bool = True) -> dict:
    """The B3 bot record. ``full=False`` is the list form (no answers/developer)."""
    out = {
        "id": row["id"], "customer_id": row["customer_id"], "name": row["name"],
        "mold": row["mold"], "mode": row["mode"], "status": row["status"],
        "voice": row["voice"], "language": row["language"],
        "number": row["number"], "published_version": row["published_version"],
        "has_unpublished_changes": row["published_hash"] != row["draft_hash"],
        "include_transcript": bool(row["include_transcript"]),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if full:
        out["answers"] = jsonb(row["answers"]) or {}
        out["developer"] = jsonb(row["developer"])
    return out


async def fetch_row(conn, bot_id: int, scope: Optional[int], *, lock: bool = False):
    """The bot (any status, not deleted) within ``scope``; 404 otherwise."""
    q = (_BOT_SELECT + " WHERE b.id = $1::int AND b.deleted_at IS NULL"
         " AND ($2::int IS NULL OR b.customer_id = $2::int)")
    if lock:
        q += " FOR UPDATE OF b"
    row = await conn.fetchrow(q, int(bot_id), scope)
    if row is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    return row


async def get_bot(caller: Caller, bot_id: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        return record(await fetch_row(conn, bot_id, caller.scope()))


async def list_bots(caller: Caller, customer_id: Optional[int]) -> list[dict]:
    """B3 records without answers/developer, plus each bot's last 7 days
    (``last_7_days: {conversations, talk_seconds}``) for the home cards."""
    rows = await db.fetch_all(
        """
        SELECT b.*, n.did AS number, s.conversations, s.talk_seconds
          FROM bots b
          LEFT JOIN bot_numbers n ON n.bot_id = b.id
          CROSS JOIN LATERAL (
              SELECT COUNT(*)::int AS conversations,
                     COALESCE(SUM(c.talk_seconds), 0)::bigint AS talk_seconds
                FROM bot_conversations c
               WHERE c.bot_id = b.id AND c.started_at >= NOW() - INTERVAL '7 days'
          ) s
         WHERE b.deleted_at IS NULL AND ($1::int IS NULL OR b.customer_id = $1::int)
         ORDER BY b.updated_at DESC, b.id DESC
        """,
        caller.scope(customer_id),
    )
    out = []
    for r in rows:
        item = record(r, full=False)
        item["last_7_days"] = {"conversations": r["conversations"],
                               "talk_seconds": int(r["talk_seconds"])}
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Create / update / delete
# ---------------------------------------------------------------------------
async def _store_draft(conn, bot_id: int, draft: BotDraft, ctx: CustomerContext) -> None:
    """Recompile the draft (version 0) and store plan, ok flag and hash."""
    plan, _issues = compiler.try_compile(draft, ctx, bot_id=bot_id, version=0)
    await conn.execute(
        """UPDATE bots SET draft_plan = $2::jsonb, draft_ok = $3::bool, draft_hash = $4::text
            WHERE id = $1::int""",
        int(bot_id), dumps(plan), plan is not None, compiler.content_hash(draft),
    )


async def create_bot(caller: Caller, *, customer_id: Optional[int], name: str, mold: str,
                     mode: str) -> dict:
    target = caller.target_customer(customer_id)
    if mode not in molds.MODES:
        raise HTTPException(status_code=422, detail="mode must be guided or developer")
    if mode == "developer":
        if mold != molds.CUSTOM_MOLD:
            raise HTTPException(status_code=422, detail="A developer bot uses the custom mold")
        answers, developer = {}, {"instructions": "", "greeting": None, "routes": [],
                                  "collect": [], "confirm_before_routing": True,
                                  "allow_interrupt": True, "hand_off_phrases": [],
                                  "temperature": None, "completion_webhook_url": None}
        voice = voices.DEFAULT_VOICE
    else:
        if mold not in molds.MOLDS:
            raise HTTPException(status_code=422, detail="Unknown mold")
        answers, developer, voice = molds.default_answers(mold), None, molds.default_voice(mold)
    draft = BotDraft(mold=mold, mode=mode, name=name, voice=voice, answers=answers,
                     developer=developer)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            ctx = await customer_context(target, conn)
            bad = [i for i in validate_bot(draft, ctx) if i.field == "name"]
            if bad:
                raise issues_response(bad)
            bot_id = await conn.fetchval(
                """INSERT INTO bots (customer_id, name, mold, mode, voice, answers, developer,
                                     created_by)
                   VALUES ($1::int, $2::text, $3::text, $4::text, $5::text, $6::jsonb,
                           $7::jsonb, (SELECT id FROM users WHERE id = $8::int))
                   RETURNING id""",
                target, name.strip(), mold, mode, voice, dumps(answers), dumps(developer),
                caller.user_id,
            )
            await _store_draft(conn, bot_id, draft, ctx)
            return record(await fetch_row(conn, bot_id, None))


async def update_bot(caller: Caller, bot_id: int, changes: dict) -> dict:
    """``PUT /bots/{id}``: ``changes`` holds only the fields the request sent
    (``name, voice, answers, developer, include_transcript``). Refused (422)
    on any save-blocking issue; otherwise stored, and the draft recompiled."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await fetch_row(conn, bot_id, caller.scope(), lock=True)
            draft = draft_of(row)
            for key in ("name", "voice", "answers", "developer", "include_transcript"):
                if key in changes:
                    setattr(draft, key, changes[key])
            if draft.mode == "guided" and isinstance(draft.answers, dict) and "answers" in changes:
                # Fields the request left out keep their defaults, so a partial
                # autosave never drops a question.
                merged = molds.default_answers(draft.mold)
                merged.update(draft.answers)
                draft.answers = merged
            ctx = await customer_context(row["customer_id"], conn)
            issues = validate_bot(draft, ctx)
            # A bot always keeps a name: an empty one is refused at save too.
            bad = blocks_save(issues) + [i for i in issues
                                         if i.field == "name" and i.code == "required"]
            if bad:
                raise issues_response(bad)
            await conn.execute(
                """UPDATE bots SET name = $2::text, voice = $3::text, answers = $4::jsonb,
                                   developer = $5::jsonb, include_transcript = $6::bool,
                                   updated_at = NOW()
                    WHERE id = $1::int""",
                int(bot_id), (draft.name or "").strip(), draft.voice,
                dumps(draft.answers or {}), dumps(draft.developer), draft.include_transcript,
            )
            await _store_draft(conn, bot_id, draft, ctx)
            return record(await fetch_row(conn, bot_id, None))


async def delete_bot(caller: Caller, bot_id: int) -> None:
    """Soft delete: the bot disappears, its number is released, its active jobs
    are cancelled; conversations, collections and versions stay for the
    record (and for usage)."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await fetch_row(conn, bot_id, caller.scope(), lock=True)
            await conn.execute("DELETE FROM bot_numbers WHERE bot_id = $1::int", int(bot_id))
            await conn.execute(
                "UPDATE bot_outbound_calls SET status = 'cancelled', updated_at = NOW() "
                "WHERE bot_id = $1::int AND status = 'queued'", int(bot_id))
            await conn.execute(
                "UPDATE bot_jobs SET status = 'cancelled', cancelled_at = NOW(), "
                "updated_at = NOW() WHERE bot_id = $1::int AND status = 'active'", int(bot_id))
            await conn.execute(
                "UPDATE bots SET deleted_at = NOW(), status = 'paused', updated_at = NOW() "
                "WHERE id = $1::int", int(bot_id))


# ---------------------------------------------------------------------------
# Validate / publish / pause / resume / versions
# ---------------------------------------------------------------------------
async def validate(caller: Caller, bot_id: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        row = await fetch_row(conn, bot_id, caller.scope())
        ctx = await customer_context(row["customer_id"], conn)
        issues = validate_bot(draft_of(row), ctx)
    return {"ok": not issues, "issues": [i.as_dict() for i in issues]}


def _goes_live(row) -> bool:
    """A published bot is live when callers can reach it: an inbound bot needs
    a number; an outbound (Operations Worker) bot never has one."""
    return molds.mold_direction(row["mold"]) == "outbound" or row["number"] is not None


async def publish(caller: Caller, bot_id: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await fetch_row(conn, bot_id, caller.scope(), lock=True)
            draft = draft_of(row)
            ctx = await customer_context(row["customer_id"], conn)
            digest = compiler.content_hash(draft)
            version = row["published_version"]
            if version is None or row["published_hash"] != digest:
                version = int(await conn.fetchval(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM bot_versions WHERE bot_id = $1::int",
                    int(bot_id)))
                plan, issues = compiler.try_compile(draft, ctx, bot_id=bot_id, version=version)
                if plan is None:
                    raise issues_response(issues)
                await conn.execute(
                    """INSERT INTO bot_versions (bot_id, version, plan, template_version,
                                                 content_hash, answers, developer,
                                                 include_transcript, published_by)
                       VALUES ($1::int, $2::int, $3::jsonb, $4::text, $5::text, $6::jsonb,
                               $7::jsonb, $8::bool, (SELECT id FROM users WHERE id = $9::int))""",
                    int(bot_id), version, dumps(plan), instructions.TEMPLATE_VERSION, digest,
                    dumps(draft.answers or {}), dumps(draft.developer),
                    draft.include_transcript, caller.user_id,
                )
            else:
                # Nothing changed since the last publish: no new version, but the
                # draft must still be valid today (an extension may have gone).
                plan, issues = compiler.try_compile(draft, ctx, bot_id=bot_id, version=version)
                if plan is None:
                    raise issues_response(issues)
            status = "live" if _goes_live(row) else "draft"
            await conn.execute(
                """UPDATE bots SET published_version = $2::int, published_hash = $3::text,
                                   status = $4::text, updated_at = NOW()
                    WHERE id = $1::int""",
                int(bot_id), version, digest, status,
            )
            return record(await fetch_row(conn, bot_id, None))


async def set_paused(caller: Caller, bot_id: int, paused: bool) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await fetch_row(conn, bot_id, caller.scope(), lock=True)
            if paused:
                if row["status"] != "live":
                    raise HTTPException(status_code=409, detail="Only a live bot can be paused")
                new = "paused"
            else:
                if row["status"] != "paused":
                    raise HTTPException(status_code=409, detail="Only a paused bot can be resumed")
                if row["published_version"] is None:
                    raise HTTPException(status_code=409, detail="Publish the bot first")
                if not _goes_live(row):
                    raise HTTPException(status_code=409, detail="Choose a number for the bot first")
                new = "live"
            await conn.execute(
                "UPDATE bots SET status = $2::text, updated_at = NOW() WHERE id = $1::int",
                int(bot_id), new)
            return record(await fetch_row(conn, bot_id, None))


async def list_versions(caller: Caller, bot_id: int) -> list[dict]:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await fetch_row(conn, bot_id, caller.scope())
        rows = await conn.fetch(
            """SELECT v.version, v.published_at, COALESCE(u.name, u.email) AS published_by
                 FROM bot_versions v LEFT JOIN users u ON u.id = v.published_by
                WHERE v.bot_id = $1::int ORDER BY v.version DESC""", int(bot_id))
    return [{"version": r["version"], "published_at": r["published_at"],
             "published_by": r["published_by"]} for r in rows]


def test_dial(bot_id: int) -> dict:
    return {"dial": f"{TEST_CODE_PREFIX}{int(bot_id)}", "requires_softphone": True}


async def test_info(caller: Caller, bot_id: int) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await fetch_row(conn, bot_id, caller.scope())
    return test_dial(bot_id)


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
_FREE_NUMBER = """
       NOT EXISTS (SELECT 1 FROM bot_numbers bn WHERE bn.did = i.did)
   AND NOT EXISTS (SELECT 1 FROM rcf_numbers r WHERE r.did = i.did)
   AND NOT EXISTS (SELECT 1 FROM api_dids a WHERE a.did = i.did)
   AND NOT EXISTS (SELECT 1 FROM trunk_dids t WHERE t.did = i.did)
   AND NOT EXISTS (SELECT 1 FROM voicemail_box_bindings vb
                    WHERE vb.binding_type = 'dedicated_did' AND vb.did = i.did)
   AND NOT EXISTS (SELECT 1 FROM extensions e WHERE e.assigned_did = i.did)
"""


async def available_numbers(caller: Caller, customer_id: Optional[int]) -> list[dict]:
    """Numbers assigned to the customer that no product or bot uses."""
    target = caller.target_customer(customer_id)
    rows = await db.fetch_all(
        f"""SELECT i.did, i.city, i.state FROM did_inventory i
             WHERE i.customer_id = $1::int AND i.status = 'assigned' AND {_FREE_NUMBER}
             ORDER BY i.did""",
        target,
    )
    return [{"did": r["did"], "label": _number_label(r["did"], r["city"], r["state"])}
            for r in rows]


def _number_label(did: str, city: Optional[str], state: Optional[str]) -> str:
    from services.bots.speech import written_phone
    place = ", ".join(p for p in ((city or "").title(), state or "") if p)
    return f"{written_phone(did)} ({place})" if place else written_phone(did)


async def set_number(caller: Caller, bot_id: int, did: Optional[str]) -> dict:
    """Bind ``did`` to the bot (or unbind with None). 409 ``number_in_use``
    when another bot or product uses the number."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await fetch_row(conn, bot_id, caller.scope(), lock=True)
            if did is None:
                await conn.execute("DELETE FROM bot_numbers WHERE bot_id = $1::int", int(bot_id))
                if row["status"] == "live":
                    await conn.execute(
                        "UPDATE bots SET status = 'draft', updated_at = NOW() WHERE id = $1::int",
                        int(bot_id))
                return record(await fetch_row(conn, bot_id, None))
            if molds.mold_direction(row["mold"]) == "outbound":
                raise HTTPException(status_code=422,
                                    detail="An Operations Worker places calls; it has no number")
            number = number_ownership.normalize_did(did)
            if not E164_RE.match(number):
                raise HTTPException(status_code=422, detail="Enter a number like +16175550100")
            if number == row["number"]:
                return record(row)
            # One transaction-scoped lock per number: two binds of the same
            # number cannot interleave (the unique index is the backstop).
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('bab_number'), "
                               "hashtext($1::text))", number)
            await number_ownership.require_assigned(
                number, row["customer_id"], is_admin=caller.is_admin, conn=conn, for_bot=True)
            other_bot = await number_ownership.bound_bot_id(number, conn)
            if other_bot is not None and other_bot != int(bot_id):
                raise HTTPException(status_code=409, detail=number_ownership.NUMBER_IN_USE)
            if await number_ownership.product_using(number, conn):
                raise HTTPException(status_code=409, detail=number_ownership.NUMBER_IN_USE)
            await conn.execute("DELETE FROM bot_numbers WHERE bot_id = $1::int", int(bot_id))
            try:
                async with conn.transaction():
                    await conn.execute(
                        """INSERT INTO bot_numbers (bot_id, customer_id, did, bound_by)
                           VALUES ($1::int, $2::int, $3::text,
                                   (SELECT id FROM users WHERE id = $4::int))""",
                        int(bot_id), row["customer_id"], number, caller.user_id)
            except Exception as exc:  # noqa: BLE001 — unique_violation under a race
                if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                    raise HTTPException(status_code=409, detail=number_ownership.NUMBER_IN_USE)
                raise
            await conn.execute("UPDATE bots SET updated_at = NOW() WHERE id = $1::int", int(bot_id))
            return record(await fetch_row(conn, bot_id, None))
