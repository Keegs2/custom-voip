"""Collection emails to the platform administrators (contract B8).

One email per conversation that produced collections or an unanswered on-call
incident, queued by the ingest in ``bot_outbox`` and sent here by the worker.
Sending uses the standard library (``smtplib``) in a worker thread, so the
event loop never blocks; a failure is retried with back-off and ends as
``failed``. With ``SMTP_HOST`` unset nothing is sent and the collections are
``not_configured`` — they are always fully visible in the product anyway.

The email carries the collected fields, the outcome, the time and a link path
to the conversation. Never the transcript.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Callable, Optional

from db import database as db
from services.bots import outbox, settings, speech
from services.bots.store import jsonb

logger = logging.getLogger(__name__)

UNANSWERED_LABEL = "Unanswered on-call incident"


# ---------------------------------------------------------------------------
# Transport (a test replaces ``transport``)
# ---------------------------------------------------------------------------
def smtp_transport(cfg: settings.SmtpSettings, message: EmailMessage) -> None:
    """Blocking SMTP send (run in a thread). Port 465 = implicit TLS; otherwise
    STARTTLS unless ``SMTP_STARTTLS=false``."""
    context = ssl.create_default_context()
    if cfg.port == 465:
        server = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(cfg.host, cfg.port, timeout=20)
    with server:
        if cfg.port != 465 and cfg.starttls:
            server.starttls(context=context)
        if cfg.username:
            server.login(cfg.username, cfg.password)
        server.send_message(message)


transport: Callable[[settings.SmtpSettings, EmailMessage], None] = smtp_transport


# ---------------------------------------------------------------------------
# Message (pure)
# ---------------------------------------------------------------------------
_HEADER_UNSAFE = re.compile(r"[\r\n\x00-\x1f\x7f]+")


def _header_safe(text: str) -> str:
    return _HEADER_UNSAFE.sub(" ", text or "").strip()


def conversation_path(bot_id: Optional[int], conversation_id: int) -> str:
    return f"/bots/{bot_id}/conversations/{conversation_id}" if bot_id else \
        f"/bots/conversations/{conversation_id}"


def _value(value) -> str:
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    if value is None or value == "":
        return "(not given)"
    return str(value)


def build_message(*, sender: str, recipients: list[str], bot_name: str, conversation: dict,
                  collections: list[dict], field_labels: dict) -> EmailMessage:
    """The email for one conversation (plain text + simple HTML)."""
    who = conversation.get("caller") if conversation.get("direction") != "outbound" \
        else conversation.get("called")
    who_text = speech.written_phone(who) if who else "an unknown caller"
    first_label = collections[0]["label"] if collections else UNANSWERED_LABEL
    subject = _header_safe(f"[Build-a-Bot] {bot_name}: {first_label} from {who_text}")
    when = conversation["started_at"].strftime("%Y-%m-%d %H:%M UTC")
    path = conversation_path(conversation.get("bot_id"), conversation["id"])

    text_lines = [f"{bot_name} {'collected details on a call' if collections else 'could not reach anyone on call'}.", ""]
    html_parts = [f"<p><strong>{html.escape(bot_name)}</strong> "
                  f"{'collected details on a call' if collections else 'could not reach anyone on call'}.</p>"]
    for item in collections:
        labels = field_labels.get(item["collect_id"], {})
        text_lines.append(item["label"])
        rows = []
        for fid, value in (item.get("fields") or {}).items():
            label = labels.get(fid, fid)
            text_lines.append(f"  {label}: {_value(value)}")
            rows.append(f"<tr><td>{html.escape(label)}</td><td>{html.escape(_value(value))}</td></tr>")
        text_lines.append("")
        html_parts.append(f"<h3>{html.escape(item['label'])}</h3><table>{''.join(rows)}</table>")
    facts = [("Outcome", conversation.get("outcome") or ""), ("Time", when),
             ("Caller" if conversation.get("direction") != "outbound" else "Called", who_text),
             ("Conversation", path)]
    if conversation.get("test"):
        facts.insert(0, ("Test call", "Yes"))
    text_lines += [f"{k}: {v}" for k, v in facts]
    html_parts.append("<table>" + "".join(
        f"<tr><td>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>" for k, v in facts)
        + "</table>")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content("\n".join(text_lines) + "\n")
    message.add_alternative("<html><body>" + "".join(html_parts) + "</body></html>",
                            subtype="html")
    return message


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
async def recipients(conn) -> list[str]:
    """B8: ``BOTS_COLLECTIONS_EMAIL_TO`` when set, else every active platform
    administrator (role ``admin`` with no customer)."""
    explicit = settings.collections_email_to()
    if explicit:
        return explicit
    rows = await conn.fetch(
        "SELECT email FROM users WHERE role = 'admin' AND customer_id IS NULL "
        "AND status = 'active' ORDER BY id")
    return [r["email"] for r in rows if r["email"]]


async def _load(conn, conversation_id: int) -> tuple[dict, str, list[dict], dict]:
    conv = dict(await conn.fetchrow(
        "SELECT id, bot_id, bot_version, direction, test, caller, called, started_at, outcome "
        "FROM bot_conversations WHERE id = $1::bigint", conversation_id))
    bot = await conn.fetchrow("SELECT name, draft_plan FROM bots WHERE id = $1::int",
                              conv["bot_id"]) if conv["bot_id"] else None
    plan = {}
    if bot is not None:
        plan = jsonb(bot["draft_plan"]) or {}
        if conv["bot_version"]:
            published = await conn.fetchval(
                "SELECT plan FROM bot_versions WHERE bot_id = $1::int AND version = $2::int",
                conv["bot_id"], conv["bot_version"])
            plan = jsonb(published) or plan
    labels = {g["id"]: {f["id"]: f["label"] for f in g.get("fields") or []}
              for g in plan.get("collect") or [] if isinstance(g, dict)}
    kept = [{"collect_id": r["collect_id"], "label": r["label"], "fields": jsonb(r["fields"]) or {}}
            for r in await conn.fetch(
                "SELECT collect_id, label, fields FROM bot_collections "
                "WHERE conversation_id = $1::bigint ORDER BY id", conversation_id)]
    return conv, (bot["name"] if bot is not None else "A bot"), kept, labels


async def _set_collection_state(conn, conversation_id: int, state: str) -> None:
    await conn.execute(
        "UPDATE bot_collections SET email_state = $2::text WHERE conversation_id = $1::bigint",
        conversation_id, state)


async def drain(limit: int = 10) -> int:
    """Send due emails. Returns how many were sent."""
    pool = await db.get_pool()
    sent = 0
    async with pool.acquire() as conn:
        await outbox.release_stale(conn)
        for row in await outbox.claim(conn, "email", limit):
            cfg = settings.smtp_settings()
            to = await recipients(conn)
            if cfg is None or not to:
                await outbox.finish(conn, row, ok=False, final_status="not_configured")
                await _set_collection_state(conn, row["conversation_id"], "not_configured")
                continue
            try:
                conv, bot_name, kept, labels = await _load(conn, row["conversation_id"])
                message = build_message(sender=cfg.sender, recipients=to,
                                        bot_name=bot_name, conversation=conv,
                                        collections=kept, field_labels=labels)
                await asyncio.to_thread(transport, cfg, message)
                ok, error = True, None
            except Exception as exc:  # noqa: BLE001 — retried; never fails the ingest
                ok, error = False, f"{type(exc).__name__}: {str(exc)[:300]}"
                logger.warning("bot email for conversation %s failed: %s",
                               row["conversation_id"], error)
            status = await outbox.finish(conn, row, ok=ok, error=error)
            await _set_collection_state(conn, row["conversation_id"],
                                        status if status != "sending" else "pending")
            sent += 1 if ok else 0
    return sent
