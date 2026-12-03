"""JSON shapes of the HTTP API (contract C3 and C5)."""
from __future__ import annotations

import json
from typing import Any

from .contracts import ChannelState
from .settings import atomic_to_usd
from .store import Row


def money(name: str, amount: int | None) -> dict[str, str | None]:
    """Every amount appears twice: atomic units and dollars."""
    if amount is None:
        return {f"{name}_atomic": None, f"{name}_usd": None}
    return {f"{name}_atomic": str(amount), f"{name}_usd": atomic_to_usd(amount)}


def call_view(row: Row) -> dict[str, Any]:
    """The call record. Never carries the control token or its hash."""
    return {
        "id": row["id"],
        "mode": row["mode"],
        "state": row["state"],
        "to": row["to_number"],
        "driver": row["driver"],
        "payer": row["payer"],
        "scheme": row["scheme"],
        "channel_id": row["channel_id"],
        "created_at": row["created_at"],
        "answered_at": row["answered_at"],
        "ended_at": row["ended_at"],
        "billsec": row["billsec"],
        "hangup_cause": row["hangup_cause"],
        "hangup_by": row["hangup_by"],
        "max_seconds": row["max_seconds"],
        "paid_through": row["paid_through"],
        **money("authorized", row["authorized"]),
        **money("charged", row["charged"]),
        **money("rated", row["rated"]),
        **money("credited", row["credited"]),
        "rating": {
            "prefix": row["rate_prefix"],
            "label": row["rate_label"],
            "rate_per_minute_usd": atomic_to_usd(row["rate_per_minute"]),
            "connect_fee_usd": atomic_to_usd(row["connect_fee"]),
            "increment_seconds": row["increment_seconds"],
            "increments": row["increments"],
        },
        "settlement": {
            "status": row["settlement_status"],
            "transaction": row["settlement_transaction"],
            "billing_run_id": row["billing_run_id"],
            "settled_at": row["settled_at"],
            "error": row["settlement_error"],
        },
    }


def channel_view(channel: ChannelState, active_call_id: str | None) -> dict[str, Any]:
    return {
        "channel_id": channel.channel_id,
        "payer": channel.payer,
        **money("deposit", channel.deposit),
        **money("charged", channel.charged),
        **money("claimed", channel.claimed),
        **money("unclaimed", channel.unclaimed),
        **money("remaining", channel.remaining),
        "closed": channel.closed,
        "active_call_id": active_call_id,
    }


def billing_run_view(row: Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "at": row["at"],
        "trigger": row["trigger"],
        **money("total", row["total"]),
        "claim_transaction": row["claim_transaction"],
        "settle_transaction": row["settle_transaction"],
        "claims": json.loads(row["claims"]),
        "skipped": json.loads(row["skipped"]),
        "error": row["error"],
    }
