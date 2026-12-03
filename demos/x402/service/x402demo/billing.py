"""Billing runs: one batch claim for every finished open-ended call, and the
payer's cooperative channel close.

Both hold the billing lock from the moment they decide which channels are
busy until the calls are marked, and a new open call is only recorded under
the same lock, so a claim never reaches a channel with a live call.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Any, Mapping

from .clock import Clock, sleep, to_wire
from .contracts import (
    BillingRun,
    CaptureFailed,
    ChannelBusy,
    GateUnavailable,
    PaymentGate,
    PaymentRequired,
)
from .errors import ApiError, ChallengeError, Reply, unavailable
from .lifecycle import CallManager
from .settings import Settings
from .store import Store
from .views import billing_run_view, money

log = logging.getLogger("x402demo.billing")

RUN_LIMIT = 100
_MARK_SETTLED = (
    "UPDATE calls SET settlement_status = 'settled', settlement_transaction = ?, billing_run_id = ?, settled_at = ?"
    " WHERE id = ? AND settlement_status = 'pending'"
)


class Billing:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        gate: PaymentGate,
        clock: Clock,
        calls: CallManager,
        lock: asyncio.Lock,
    ):
        self._settings = settings
        self._store = store
        self._gate = gate
        self._clock = clock
        self._calls = calls
        self._lock = lock
        self._scheduler: asyncio.Task[None] | None = None

    async def _pending_by_channel(self) -> dict[str, list[str]]:
        rows = await self._store.query(
            "SELECT id, channel_id FROM calls WHERE mode = 'open' AND state = 'ended'"
            " AND settlement_status = 'pending' AND channel_id IS NOT NULL ORDER BY created_at"
        )
        pending: dict[str, list[str]] = {}
        for row in rows:
            pending.setdefault(row["channel_id"], []).append(row["id"])
        return pending

    async def run(self, trigger: str) -> dict[str, Any] | None:
        """Claim every channel without a live call. A scheduled run that found
        nothing to do leaves no record."""
        async with self._lock:
            busy = await self._calls.busy_channels()
            pending = await self._pending_by_channel()
            try:
                result = await self._gate.run_billing(skip_channels=busy)
            except Exception:
                log.exception("the payment gate failed during a billing run")
                result = BillingRun([], 0, None, None, sorted(busy), error="The payment gate failed unexpectedly.")

            # A failed run still counts for the channels whose claim went on-chain.
            claimed = result.claims if result.error is None or result.claim_transaction else []
            claimed_channels = {c.channel_id for c in claimed}
            # Calls whose channel was claimed earlier without the mark reaching
            # the store (a crash in mid-run): nothing is left to claim for them.
            caught_up: list[str] = []
            for channel_id, call_ids in pending.items():
                if channel_id in claimed_channels or channel_id in busy:
                    continue
                state = await self._gate.channel_state(channel_id)
                if state is not None and state.unclaimed <= 0:
                    caught_up.extend(call_ids)

            if trigger == "schedule" and not result.claims and result.error is None and not caught_up:
                return None

            at = to_wire(self._clock.now())
            transaction = result.settle_transaction or result.claim_transaction
            claims = [
                {
                    "channel_id": c.channel_id,
                    "payer": c.payer,
                    **money("amount", c.amount),
                    "call_ids": pending.get(c.channel_id, []) if c.channel_id in claimed_channels else [],
                }
                for c in result.claims
            ]

            def work(db: sqlite3.Connection) -> int:
                run_id = db.execute(
                    "INSERT INTO billing_runs (at, trigger, total, claim_transaction, settle_transaction,"
                    " claims, skipped, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        at,
                        trigger,
                        result.total,
                        result.claim_transaction,
                        result.settle_transaction,
                        json.dumps(claims),
                        json.dumps(list(result.skipped)),
                        result.error[:300] if result.error else None,
                    ),
                ).lastrowid
                for channel_id in claimed_channels:
                    for call_id in pending.get(channel_id, []):
                        db.execute(_MARK_SETTLED, (transaction, run_id, at, call_id))
                for call_id in caught_up:
                    db.execute(_MARK_SETTLED, (None, None, at, call_id))
                return run_id

            run_id = await self._store.transact(work)
            row = await self._store.one("SELECT * FROM billing_runs WHERE id = ?", (run_id,))
            # The gate reports the run on the timeline itself (billing_run).
            return billing_run_view(row)

    async def list(self) -> list[dict[str, Any]]:
        rows = await self._store.query("SELECT * FROM billing_runs ORDER BY id DESC LIMIT ?", (RUN_LIMIT,))
        return [billing_run_view(r) for r in rows]

    async def close_channel(self, headers: Mapping[str, str]) -> Reply:
        resource = f"{self._settings.public_url}/v1/channels/close"
        async with self._lock:
            busy = await self._calls.busy_channels()
            try:
                closed = await self._gate.close_channel(headers, resource, busy_channels=busy)
            except PaymentRequired as e:
                raise ChallengeError(e.challenge) from None
            except ChannelBusy:
                raise ApiError(
                    409, "channel_busy", "The channel has a call in progress. Close it after the call."
                ) from None
            except GateUnavailable:
                raise unavailable(
                    "payment_unavailable", "The payment network cannot be reached right now. The channel is unchanged."
                ) from None
            except CaptureFailed:
                raise ApiError(502, "payment_failed", "The channel could not be closed. Try again.") from None
            # Closing claims what the channel owed, so its calls are now paid.
            channel_id = closed.channel.channel_id
            at = to_wire(self._clock.now())
            await self._store.write(
                (
                    "UPDATE calls SET settlement_status = 'settled', settlement_transaction = ?, settled_at = ?"
                    " WHERE channel_id = ? AND mode = 'open' AND settlement_status = 'pending'",
                    (closed.transaction, at, channel_id),
                )
            )
        body = {"channel_id": channel_id, **money("refunded", closed.refunded), "transaction": closed.transaction}
        return Reply(200, body, dict(closed.response_headers))

    # -- the schedule -------------------------------------------------------------
    def start(self) -> None:
        if self._settings.billing_run_seconds > 0:
            self._scheduler = asyncio.get_running_loop().create_task(self._schedule())

    async def _schedule(self) -> None:
        while True:
            await sleep(self._clock, self._settings.billing_run_seconds)
            try:
                await self.run("schedule")
            except Exception:
                log.exception("a scheduled billing run failed")

    async def stop(self) -> None:
        if self._scheduler is not None:
            self._scheduler.cancel()
            await asyncio.gather(self._scheduler, return_exceptions=True)
            self._scheduler = None
