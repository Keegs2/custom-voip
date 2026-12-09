"""Usage of Programmable Voice (contract K6 ``GET /v2/usage``, K8).

Calls, billed seconds and the amount charged, per UTC day and in total, from
``pv_calls``. A call counts on the day its row was created. ``amount`` is the
sum of the calls' ``price``: exactly what the rating step posted to the ledger
(``pv_rate_call`` writes both in one transaction), so the total equals the
customer's Programmable Voice ledger entries for the same calls.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

CURRENCY = "USD"


async def daily_usage(conn, customer_id: int, start: datetime, end: datetime) -> dict[str, Any]:
    """Usage of calls created in ``[start, end)``."""
    rows = await conn.fetch(
        """SELECT (created_at AT TIME ZONE 'UTC')::date AS day,
                  count(*)                         AS calls,
                  COALESCE(sum(billed_seconds), 0) AS billed_seconds,
                  COALESCE(sum(price), 0)          AS amount
             FROM pv_calls
            WHERE customer_id = $1::int
              AND created_at >= $2::timestamptz AND created_at < $3::timestamptz
            GROUP BY day
            ORDER BY day""",
        customer_id, start, end)
    data = [{"date": r["day"].isoformat(), "calls": r["calls"],
             "billed_seconds": int(r["billed_seconds"]), "amount": r["amount"]} for r in rows]
    return {
        "data": data,
        "totals": {
            "calls": sum(d["calls"] for d in data),
            "billed_seconds": sum(d["billed_seconds"] for d in data),
            "amount": sum((d["amount"] for d in data), Decimal(0)),
        },
        "currency": CURRENCY,
    }
