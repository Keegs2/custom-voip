"""Durable state of the payment gate (SQLite, one file).

What lives here and why:

* ``authorizations``: every verified payment, with the signed payload, so a
  capped call can be captured minutes later and after a restart. The ``state``
  column is the capture state machine::

      authorized -> capturing -> captured
                 \\-> released
      capturing  -> failed          (definite, non-retryable failure)

  ``capturing`` is written, with the amount, BEFORE the facilitator is asked
  to settle. A crash or a lost response therefore leaves a record that says a
  settlement may be on its way, and the retry resolves it instead of charging
  blindly (see ``X402Gate.capture``).
* ``replay_key`` is unique: one signed ``exact``/``upto`` authorization can be
  accepted once, ever.
* ``claim_floors``: the highest cumulative amount ever sent to the chain in a
  claim for a channel, written before the claim is submitted. A credit never
  goes below it, even when the claim's answer was lost.
* ``credits``, ``closed_channels``, ``close_claims``, ``kv``: the audit trail
  of credits, channels that were closed, claims made by a close that the next
  billing run reports, and small flags.

All methods are synchronous and guarded by one lock; the gate calls them
through ``asyncio.to_thread``.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS authorizations (
    payment_id        TEXT PRIMARY KEY,
    scheme            TEXT NOT NULL,
    payer             TEXT NOT NULL,
    authorized        INTEGER NOT NULL,
    valid_until       REAL,
    channel_id        TEXT,
    resource          TEXT NOT NULL,
    replay_key        TEXT NOT NULL UNIQUE,
    payload_json      TEXT NOT NULL,
    requirements_json TEXT NOT NULL,
    state             TEXT NOT NULL,
    capture_amount    INTEGER,
    settlement_json   TEXT,
    error             TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_floors (
    channel_id TEXT PRIMARY KEY,
    cumulative INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS credits (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id     TEXT NOT NULL,
    amount         INTEGER NOT NULL,
    charged_before INTEGER NOT NULL,
    charged_after  INTEGER NOT NULL,
    reason         TEXT NOT NULL,
    at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS closed_channels (
    channel_id  TEXT PRIMARY KEY,
    payer       TEXT NOT NULL,
    deposit     INTEGER NOT NULL,
    charged     INTEGER NOT NULL,
    claimed     INTEGER NOT NULL,
    voucher_cap INTEGER NOT NULL,
    closed_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS close_claims (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  TEXT NOT NULL,
    payer       TEXT NOT NULL,
    amount      INTEGER NOT NULL,
    cumulative  INTEGER NOT NULL,
    transaction_hash TEXT,
    reported    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class DuplicatePayment(Exception):
    """The same signed authorization was presented before."""


class PaymentStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- authorizations ------------------------------------------------------
    def insert_authorization(self, record: dict[str, Any]) -> None:
        columns = (
            "payment_id", "scheme", "payer", "authorized", "valid_until", "channel_id",
            "resource", "replay_key", "payload_json", "requirements_json", "state",
            "created_at", "updated_at",
        )
        with self._lock:
            try:
                self._db.execute(
                    f"INSERT INTO authorizations ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' for _ in columns)})",
                    [record[c] for c in columns],
                )
            except sqlite3.IntegrityError as e:
                raise DuplicatePayment(record["replay_key"]) from e

    def replay_key_used(self, replay_key: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM authorizations WHERE replay_key = ?", (replay_key,)
            ).fetchone()
        return row is not None

    def get_authorization(self, payment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM authorizations WHERE payment_id = ?", (payment_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def begin_capture(self, payment_id: str, amount: int, now: float) -> bool:
        """authorized -> capturing, pinning the amount. False when the record
        was not in ``authorized`` (someone else moved it first)."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE authorizations SET state = 'capturing', capture_amount = ?, updated_at = ? "
                "WHERE payment_id = ? AND state = 'authorized'",
                (amount, now, payment_id),
            )
            return cur.rowcount == 1

    def finish_capture(self, payment_id: str, settlement: dict[str, Any], now: float) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE authorizations SET state = 'captured', settlement_json = ?, error = NULL, "
                "updated_at = ? WHERE payment_id = ? AND state IN ('authorized', 'capturing')",
                (json.dumps(settlement), now, payment_id),
            )

    def set_state(self, payment_id: str, state: str, now: float, *, error: str | None = None,
                  only_from: tuple[str, ...]) -> bool:
        marks = ", ".join("?" for _ in only_from)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE authorizations SET state = ?, error = ?, updated_at = ? "
                f"WHERE payment_id = ? AND state IN ({marks})",
                (state, error, now, payment_id, *only_from),
            )
            return cur.rowcount == 1

    def note_error(self, payment_id: str, error: str, now: float) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE authorizations SET error = ?, updated_at = ? WHERE payment_id = ?",
                (error, now, payment_id),
            )

    def open_batch_authorizations(self) -> list[str]:
        """Channel authorizations a restart left behind: their in-memory
        reservation is gone, so they can never be captured."""
        with self._lock:
            rows = self._db.execute(
                "SELECT payment_id FROM authorizations "
                "WHERE scheme = 'batch-settlement' AND state IN ('authorized', 'capturing')"
            ).fetchall()
        return [r["payment_id"] for r in rows]

    # -- channels -------------------------------------------------------------
    def claim_floor(self, channel_id: str) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT cumulative FROM claim_floors WHERE channel_id = ?", (channel_id,)
            ).fetchone()
        return int(row["cumulative"]) if row is not None else 0

    def raise_claim_floors(self, floors: dict[str, int]) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            for channel_id, cumulative in floors.items():
                self._db.execute(
                    "INSERT INTO claim_floors (channel_id, cumulative) VALUES (?, ?) "
                    "ON CONFLICT(channel_id) DO UPDATE SET cumulative = MAX(cumulative, excluded.cumulative)",
                    (channel_id, cumulative),
                )
            self._db.execute("COMMIT")

    def add_credit(self, channel_id: str, amount: int, before: int, after: int, reason: str,
                   now: float) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO credits (channel_id, amount, charged_before, charged_after, reason, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (channel_id, amount, before, after, reason, now),
            )

    def record_close(self, closed: dict[str, Any] | None, claim: dict[str, Any] | None) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            if closed is not None:
                self._db.execute(
                    "INSERT OR REPLACE INTO closed_channels "
                    "(channel_id, payer, deposit, charged, claimed, voucher_cap, closed_at) "
                    "VALUES (:channel_id, :payer, :deposit, :charged, :claimed, :voucher_cap, :closed_at)",
                    closed,
                )
            if claim is not None:
                self._db.execute(
                    "INSERT INTO close_claims (channel_id, payer, amount, cumulative, transaction_hash) "
                    "VALUES (:channel_id, :payer, :amount, :cumulative, :transaction)",
                    claim,
                )
            self._db.execute("COMMIT")

    def closed_channels(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM closed_channels ORDER BY closed_at").fetchall()
        return [dict(r) for r in rows]

    def forget_closed(self, channel_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM closed_channels WHERE channel_id = ?", (channel_id,))

    def unreported_close_claims(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM close_claims WHERE reported = 0 ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_close_claims_reported(self, ids: list[int]) -> None:
        with self._lock:
            self._db.executemany(
                "UPDATE close_claims SET reported = 1 WHERE id = ?", [(i,) for i in ids]
            )

    # -- flags ----------------------------------------------------------------
    def get_flag(self, key: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row is not None and row["value"] == "1"

    def set_flag(self, key: str, value: bool) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, "1" if value else "0"),
            )
