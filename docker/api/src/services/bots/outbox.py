"""The delivery queue behind email (B8) and the completion webhook.

Rows are claimed with ``FOR UPDATE SKIP LOCKED`` (any number of API workers),
delivered outside the transaction, then finished. A row left ``sending`` by a
worker that died is released after :data:`STALE_SENDING_MINUTES`.
"""
from __future__ import annotations

from typing import Optional

#: attempts before a delivery is given up (``failed``)
MAX_ATTEMPTS = 5
#: wait before attempt n+1 (minutes), by attempts so far
BACKOFF_MINUTES = (1, 5, 15, 60, 240)
STALE_SENDING_MINUTES = 10


def backoff_minutes(attempts: int) -> int:
    return BACKOFF_MINUTES[min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1]


async def release_stale(conn) -> None:
    await conn.execute(
        """UPDATE bot_outbox SET status = 'pending', claimed_at = NULL
            WHERE status = 'sending'
              AND claimed_at < NOW() - make_interval(mins => $1::int)""",
        STALE_SENDING_MINUTES)


async def claim(conn, kind: str, limit: int = 10) -> list:
    async with conn.transaction():
        return await conn.fetch(
            """UPDATE bot_outbox o
                  SET status = 'sending', claimed_at = NOW(), attempts = o.attempts + 1
                WHERE o.id IN (SELECT id FROM bot_outbox
                                WHERE kind = $1::text AND status = 'pending'
                                  AND next_attempt_at <= NOW()
                                ORDER BY id
                                FOR UPDATE SKIP LOCKED
                                LIMIT $2::int)
            RETURNING o.id, o.conversation_id, o.customer_id, o.payload, o.attempts""",
            kind, limit)


async def finish(conn, row, *, ok: bool, error: Optional[str] = None,
                 final_status: Optional[str] = None) -> str:
    """Record one delivery. Returns the row's new status: ``sent``, ``pending``
    (another attempt later), ``failed`` or ``final_status`` when given."""
    if final_status:
        status = final_status
    elif ok:
        status = "sent"
    elif int(row["attempts"]) >= MAX_ATTEMPTS:
        status = "failed"
    else:
        status = "pending"
    await conn.execute(
        """UPDATE bot_outbox
              SET status = $2::text, claimed_at = NULL, last_error = $3::text,
                  sent_at = CASE WHEN $2::text = 'sent' THEN NOW() ELSE sent_at END,
                  next_attempt_at = CASE WHEN $2::text = 'pending'
                                         THEN NOW() + make_interval(mins => $4::int)
                                         ELSE next_attempt_at END
            WHERE id = $1::bigint""",
        row["id"], status, (error or None) and error[:500], backoff_minutes(int(row["attempts"])))
    return status
