"""The prepaid ledger: top-ups paid with the ``exact`` scheme."""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Mapping

from .clock import Clock, to_wire
from .contracts import CaptureFailed, EventSink, PaymentGate, Price, Settlement
from .errors import ApiError, Reply, authorize
from .settings import Settings, atomic_to_usd
from .store import Store, insert, update
from .views import money

log = logging.getLogger("x402demo.prepaid")

TOPUP_TIMEOUT_SECONDS = 120
ENTRY_LIMIT = 100


class Prepaid:
    def __init__(self, settings: Settings, store: Store, gate: PaymentGate, events: EventSink, clock: Clock):
        self._settings = settings
        self._store = store
        self._gate = gate
        self._events = events
        self._clock = clock

    async def topup(self, headers: Mapping[str, str], amount: int) -> Reply:
        price = Price(
            scheme="exact",
            amount=amount,
            resource=f"{self._settings.public_url}/v1/topup",
            description=f"Add ${atomic_to_usd(amount)} to your prepaid balance.",
            max_timeout_seconds=TOPUP_TIMEOUT_SECONDS,
        )
        auth = await authorize(self._gate, headers, price)
        # Written before the charge: a crash between the charge and the ledger
        # entry is finished by recover(), so paid money is always credited.
        await self._store.write(
            insert(
                "payments",
                {
                    "payment_id": auth.payment_id,
                    "purpose": "topup",
                    "payer": auth.payer,
                    "amount": auth.authorized,
                    "state": "capturing",
                    "created_at": to_wire(self._clock.now()),
                },
            )
        )
        try:
            settlement = await self._gate.capture(auth.payment_id, auth.authorized)
        except CaptureFailed:
            await self._drop(auth.payment_id)
            raise ApiError(502, "payment_failed", "The payment could not be settled. Nothing was credited.") from None
        await self._credit(settlement)
        account = await self.account(settlement.payer)
        body = {
            "account": settlement.payer,
            **money("credited", settlement.amount),
            **money("balance", int(account["balance_atomic"])),
            "settlement": {"transaction": settlement.transaction, "network": settlement.network},
        }
        return Reply(200, body, dict(settlement.response_headers))

    async def _drop(self, payment_id: str) -> None:
        await self._store.write(update("payments", "payment_id", payment_id, {"state": "released"}))
        try:
            await self._gate.release(payment_id)
        except Exception:
            log.exception("a top-up payment could not be released")

    async def _credit(self, settlement: Settlement) -> None:
        """Credit the payer once per settlement, however often this runs."""
        reference = settlement.transaction or settlement.payment_id
        at = to_wire(self._clock.now())

        def work(db: sqlite3.Connection) -> bool:
            added = db.execute(
                "INSERT OR IGNORE INTO ledger (account, at, amount, kind, reference, tx) VALUES (?, ?, ?, 'topup', ?, ?)",
                (settlement.payer, at, settlement.amount, reference, settlement.transaction),
            ).rowcount
            db.execute("UPDATE payments SET state = 'captured' WHERE payment_id = ?", (settlement.payment_id,))
            return added == 1

        if await self._store.transact(work):
            self._events.emit(
                "service",
                "topup_credited",
                f"${atomic_to_usd(settlement.amount)} was added to the prepaid balance of {settlement.payer}.",
                payer=settlement.payer,
                data={**money("amount", settlement.amount), "transaction": settlement.transaction},
            )

    async def account(self, address: str) -> dict[str, Any]:
        balance = await self._store.one(
            "SELECT COALESCE(SUM(amount), 0) AS balance FROM ledger WHERE account = ?", (address,)
        )
        rows = await self._store.query(
            "SELECT * FROM ledger WHERE account = ? ORDER BY id DESC LIMIT ?", (address, ENTRY_LIMIT)
        )
        return {
            "account": address,
            **money("balance", balance["balance"] if balance else 0),
            "entries": [
                {"at": r["at"], **money("amount", r["amount"]), "kind": r["kind"], "transaction": r["tx"]}
                for r in rows
            ],
        }

    async def recover(self) -> None:
        """Finish top-ups a previous process charged, or may have charged,
        without writing the ledger entry. A repeated capture returns the first
        result, so this cannot charge twice."""
        rows = await self._store.query(
            "SELECT payment_id, amount FROM payments WHERE purpose = 'topup' AND state = 'capturing'"
        )
        for row in rows:
            try:
                settlement = await self._gate.capture(row["payment_id"], row["amount"])
            except CaptureFailed:
                await self._drop(row["payment_id"])
                continue
            except Exception:
                log.exception("a top-up could not be finished after a restart")
                continue
            await self._credit(settlement)
