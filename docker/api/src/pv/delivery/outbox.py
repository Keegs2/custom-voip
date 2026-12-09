"""The callback queue (contract K7): ``pv_webhook_outbox`` (one row per
callback, the "delivery" a customer sees) and ``pv_webhook_deliveries`` (one
row per attempt).

Rules this module keeps:

* **Order per call.** Rows of one call are sent in ``seq`` order: a row is not
  claimed while an earlier row of the same call is ``pending`` or ``sending``.
  ``seq`` follows commit order because :func:`enqueue` holds a per-call
  advisory lock until its transaction ends.
* **Atomic claim.** ``FOR UPDATE SKIP LOCKED`` in one statement, so any number
  of API workers never claim the same row.
* **At least once.** A row left ``sending`` by a worker that died is released
  after :data:`STALE_SENDING_SECONDS` and sent again.
* **Bounded retries.** :data:`MAX_ATTEMPTS` attempts, then ``failed``.

Every function takes the time as an argument; nothing here reads a clock.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlencode

MAX_ATTEMPTS = 8
#: Wait after attempt n (seconds), n = 1..7: about 24 hours in total.
BACKOFF_SECONDS = (30, 120, 600, 1800, 7200, 21600, 54000)
#: Each wait is multiplied by a factor in [1 - JITTER, 1 + JITTER].
JITTER = 0.1
#: Far longer than one attempt can take (the transport's 5 s bound).
STALE_SENDING_SECONDS = 120
ERROR_MAX_CHARS = 200

_ROW_COLUMNS = (
    "id, seq, customer_id, call_sid, kind, event, sequence_number, url, method, body, "
    "status, attempts, next_attempt_at, last_status_code, last_latency_ms, last_error, "
    "last_response_body, replay_of, created_at, delivered_at"
)


def backoff_seconds(attempts: int, jitter_unit: float) -> float:
    """The wait before the next attempt after ``attempts`` failed ones.
    ``jitter_unit`` is a number in [0, 1) from the caller's random source."""
    base = BACKOFF_SECONDS[min(max(attempts, 1), len(BACKOFF_SECONDS)) - 1]
    return base * (1 - JITTER + 2 * JITTER * jitter_unit)


async def _lock_call(conn, call_sid: str) -> None:
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))", f"pv_cb:{call_sid}")


async def enqueue(conn, *, customer_id: int, call_sid: str, kind: str, event: str,
                  url: str, method: str, fields: Sequence[tuple[str, str]],
                  now: datetime) -> Mapping:
    """Queue one callback inside the caller's transaction.

    ``fields`` are the parameters in order, without ``SequenceNumber``: it is
    assigned here, under the call's lock, and appended."""
    await _lock_call(conn, call_sid)
    sequence_number = await conn.fetchval(
        """SELECT COALESCE(max(sequence_number), -1) + 1 FROM pv_webhook_outbox
            WHERE call_sid = $1::text AND replay_of IS NULL""",
        call_sid)
    body = urlencode([*fields, ("SequenceNumber", str(sequence_number))])
    return await conn.fetchrow(
        f"""INSERT INTO pv_webhook_outbox
                (customer_id, call_sid, kind, event, sequence_number, url, method, body,
                 next_attempt_at, created_at)
            VALUES ($1::int, $2::text, $3::text, $4::text, $5::int, $6::text, $7::text,
                    $8::text, $9::timestamptz, $9::timestamptz)
         RETURNING {_ROW_COLUMNS}""",
        customer_id, call_sid, kind, event, sequence_number, url, method, body, now)


async def replay(conn, customer_id: int, delivery_id: str, now: datetime) -> Optional[Mapping]:
    """Queue the same payload again as a new delivery (same URL, method and
    body, so the same ``SequenceNumber``). None when the customer has no such
    delivery."""
    async with conn.transaction():
        source = await conn.fetchrow(
            """SELECT id, call_sid FROM pv_webhook_outbox
                WHERE id = $1::uuid AND customer_id = $2::int""",
            delivery_id, customer_id)
        if source is None:
            return None
        await _lock_call(conn, source["call_sid"])
        return await conn.fetchrow(
            f"""INSERT INTO pv_webhook_outbox
                    (customer_id, call_sid, kind, event, sequence_number, url, method, body,
                     replay_of, next_attempt_at, created_at)
                SELECT customer_id, call_sid, kind, event, sequence_number, url, method, body,
                       id, $2::timestamptz, $2::timestamptz
                  FROM pv_webhook_outbox WHERE id = $1::uuid
             RETURNING {_ROW_COLUMNS}""",
            delivery_id, now)


async def release_stale(conn, now: datetime) -> None:
    await conn.execute(
        """UPDATE pv_webhook_outbox SET status = 'pending', claimed_at = NULL
            WHERE status = 'sending' AND claimed_at < $1::timestamptz""",
        now - timedelta(seconds=STALE_SENDING_SECONDS))


async def claim(conn, now: datetime, limit: int) -> list:
    """Claim due rows that are at the head of their call's queue."""
    return await conn.fetch(
        """UPDATE pv_webhook_outbox o
              SET status = 'sending', claimed_at = $1::timestamptz, attempts = o.attempts + 1
            WHERE o.id IN (
                  SELECT c.id FROM pv_webhook_outbox c
                   WHERE c.status = 'pending' AND c.next_attempt_at <= $1::timestamptz
                     AND NOT EXISTS (
                         SELECT 1 FROM pv_webhook_outbox e
                          WHERE e.call_sid = c.call_sid AND e.seq < c.seq
                            AND e.status IN ('pending', 'sending'))
                   ORDER BY c.seq
                     FOR UPDATE SKIP LOCKED
                   LIMIT $2::int)
        RETURNING o.id, o.seq, o.customer_id, o.call_sid, o.kind, o.event, o.url, o.method,
                  o.body, o.attempts""",
        now, limit)


async def finish(conn, row: Mapping, *, status_code: Optional[int], latency_ms: int,
                 error: Optional[str], response_excerpt: Optional[str], final: bool,
                 now: datetime, jitter_unit: float) -> Optional[str]:
    """Record one attempt and move the row on. Returns the row's new status
    (``delivered``, ``pending`` or ``failed``), or None when this claim was
    released as stale and the row has moved on without us."""
    delivered = status_code is not None and 200 <= status_code < 300
    if delivered:
        status = "delivered"
    elif final or int(row["attempts"]) >= MAX_ATTEMPTS:
        status = "failed"
    else:
        status = "pending"
    next_attempt_at = now + timedelta(seconds=backoff_seconds(int(row["attempts"]), jitter_unit))
    error = error[:ERROR_MAX_CHARS] if error else None
    async with conn.transaction():
        updated = await conn.fetchval(
            """UPDATE pv_webhook_outbox
                  SET status = $3::text, claimed_at = NULL,
                      last_status_code = $4::int, last_latency_ms = $5::int,
                      last_error = $6::text, last_response_body = $7::text,
                      next_attempt_at = CASE WHEN $3::text = 'pending'
                                             THEN $8::timestamptz ELSE next_attempt_at END,
                      delivered_at = CASE WHEN $3::text = 'delivered'
                                          THEN $9::timestamptz ELSE delivered_at END,
                      finished_at = CASE WHEN $3::text IN ('delivered', 'failed')
                                         THEN $9::timestamptz ELSE finished_at END
                WHERE id = $1::uuid AND status = 'sending' AND attempts = $2::int
            RETURNING id""",
            row["id"], int(row["attempts"]), status, status_code, latency_ms, error,
            response_excerpt, next_attempt_at, now)
        if updated is None:
            return None
        await conn.execute(
            """INSERT INTO pv_webhook_deliveries
                   (outbox_id, attempt, at, status_code, latency_ms, error, response_body)
               VALUES ($1::uuid, $2::int, $3::timestamptz, $4::int, $5::int, $6::text, $7::text)""",
            row["id"], int(row["attempts"]), now, status_code, latency_ms, error,
            response_excerpt)
        if status != "pending":
            # The call's timeline shows each callback with its final result.
            await conn.execute(
                """INSERT INTO pv_call_events (event_id, call_sid, customer_id, at, type, detail)
                   VALUES ($1::text, $2::text, $3::int, $4::timestamptz, 'callback',
                           jsonb_build_object('delivery_id', $1::text, 'kind', $5::text,
                                              'event', $6::text, 'status', $7::text,
                                              'attempts', $8::int, 'status_code', $9::int,
                                              'error', $10::text))
                   ON CONFLICT (event_id) DO NOTHING""",
                str(row["id"]), row["call_sid"], row["customer_id"], now, row["kind"],
                row["event"], status, int(row["attempts"]), status_code, error)
    return status


# ---------------------------------------------------------------------------
# Reads for /v2/webhooks/deliveries
# ---------------------------------------------------------------------------

def public(row: Mapping, *, detail: bool = False) -> dict[str, Any]:
    """The delivery a customer sees. ``sending`` is shown as ``pending``."""
    out = {
        "id": str(row["id"]),
        "kind": row["kind"],
        "call_sid": row["call_sid"],
        "url": row["url"],
        "event": row["event"],
        "status": "pending" if row["status"] == "sending" else row["status"],
        "attempts": row["attempts"],
        "last_status_code": row["last_status_code"],
        "last_latency_ms": row["last_latency_ms"],
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "next_attempt_at": row["next_attempt_at"] if row["status"] == "pending" else None,
        "delivered_at": row["delivered_at"],
    }
    if detail:
        out["method"] = row["method"]
        out["request_body"] = row["body"]
        out["last_response_body"] = row["last_response_body"]
        out["replay_of"] = str(row["replay_of"]) if row["replay_of"] else None
    return out


async def list_deliveries(conn, customer_id: int, *, call_sid: Optional[str],
                          status: Optional[str], kind: Optional[str],
                          before_seq: Optional[int], limit: int) -> list:
    """Newest first; ``before_seq`` is the keyset cursor. Returns up to
    ``limit + 1`` rows so the caller can tell whether another page exists."""
    statuses = None
    if status is not None:
        statuses = ["pending", "sending"] if status == "pending" else [status]
    return await conn.fetch(
        f"""SELECT {_ROW_COLUMNS} FROM pv_webhook_outbox
             WHERE customer_id = $1::int
               AND ($2::text IS NULL OR call_sid = $2::text)
               AND ($3::text[] IS NULL OR status = ANY($3::text[]))
               AND ($4::text IS NULL OR kind = $4::text)
               AND ($5::bigint IS NULL OR seq < $5::bigint)
             ORDER BY seq DESC
             LIMIT $6::int""",
        customer_id, call_sid, statuses, kind, before_seq, limit + 1)


async def get_delivery(conn, customer_id: int, delivery_id: str) -> Optional[dict]:
    row = await conn.fetchrow(
        f"""SELECT {_ROW_COLUMNS} FROM pv_webhook_outbox
             WHERE id = $1::uuid AND customer_id = $2::int""",
        delivery_id, customer_id)
    if row is None:
        return None
    attempts = await conn.fetch(
        """SELECT attempt, at, status_code, latency_ms, error
             FROM pv_webhook_deliveries WHERE outbox_id = $1::uuid ORDER BY attempt, id""",
        delivery_id)
    return {**public(row, detail=True), "attempt_log": [dict(a) for a in attempts]}
