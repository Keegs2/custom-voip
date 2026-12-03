"""SQLite store of the service: calls, payments in flight, the prepaid ledger,
events and billing runs.

One connection, owned by one worker thread, so the event loop never waits on
disk and every transaction is serialized. Amounts are INTEGER atomic units;
times are the text format of ``clock.to_wire``.
"""
from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TypeVar

T = TypeVar("T")
Row = dict[str, Any]
Statement = tuple[str, Sequence[Any]]

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    to_number TEXT NOT NULL,
    driver TEXT NOT NULL,
    payer TEXT NOT NULL,
    scheme TEXT NOT NULL,
    channel_id TEXT,
    payment_id TEXT NOT NULL,
    valid_until TEXT,
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    answered_at TEXT,
    ended_at TEXT,
    billsec INTEGER NOT NULL DEFAULT 0,
    hangup_cause TEXT,
    hangup_by TEXT,
    max_seconds INTEGER,
    paid_through TEXT,
    authorized INTEGER NOT NULL,
    charged INTEGER NOT NULL DEFAULT 0,
    rated INTEGER,
    credited INTEGER NOT NULL DEFAULT 0,
    credit_pending INTEGER,
    credit_charged_before INTEGER,
    rate_prefix TEXT NOT NULL,
    rate_label TEXT NOT NULL,
    rate_per_minute INTEGER NOT NULL,
    connect_fee INTEGER NOT NULL,
    increment_seconds INTEGER NOT NULL,
    increments INTEGER,
    settlement_status TEXT NOT NULL DEFAULT 'none',
    settlement_transaction TEXT,
    billing_run_id INTEGER,
    settled_at TEXT,
    settlement_error TEXT
);
CREATE INDEX IF NOT EXISTS calls_created ON calls (created_at);
CREATE INDEX IF NOT EXISTS calls_channel ON calls (channel_id, settlement_status);

CREATE TABLE IF NOT EXISTS payments (
    payment_id TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,
    call_id TEXT,
    payer TEXT NOT NULL,
    amount INTEGER NOT NULL,
    state TEXT NOT NULL,
    charged_before INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS payments_call ON payments (call_id);

CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    at TEXT NOT NULL,
    amount INTEGER NOT NULL,
    kind TEXT NOT NULL,
    reference TEXT NOT NULL UNIQUE,
    tx TEXT
);
CREATE INDEX IF NOT EXISTS ledger_account ON ledger (account, id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    call_id TEXT,
    payer TEXT,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    trigger TEXT NOT NULL,
    total INTEGER NOT NULL,
    claim_transaction TEXT,
    settle_transaction TEXT,
    claims TEXT NOT NULL,
    skipped TEXT NOT NULL,
    error TEXT
);
"""

_COLUMNS: dict[str, frozenset[str]] = {}


def update(table: str, key: str, key_value: Any, values: Mapping[str, Any]) -> Statement:
    """An UPDATE of one row. Column names are checked against the schema, so
    nothing but values ever reaches the statement as a parameter."""
    known = _COLUMNS[table]
    if key not in known or not values or not set(values) <= known:
        raise ValueError(f"unknown column for {table}")
    assignments = ", ".join(f"{column} = ?" for column in values)
    return f"UPDATE {table} SET {assignments} WHERE {key} = ?", (*values.values(), key_value)


def insert(table: str, values: Mapping[str, Any]) -> Statement:
    if not values or not set(values) <= _COLUMNS[table]:
        raise ValueError(f"unknown column for {table}")
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())


class Store:
    def __init__(self, path: Path):
        self._path = path
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="x402-store")
        self._db: sqlite3.Connection | None = None

    async def _run(self, fn: Callable[[], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn)

    async def open(self) -> None:
        await self._run(self._open)

    def _open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode = WAL")
        # FULL: a committed money fact survives a crash of the host too.
        db.execute("PRAGMA synchronous = FULL")
        db.executescript(SCHEMA)
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            _COLUMNS[table] = frozenset(r["name"] for r in db.execute(f"PRAGMA table_info({table})"))
        self._db = db

    async def close(self) -> None:
        def close() -> None:
            if self._db is not None:
                self._db.close()
                self._db = None

        await self._run(close)
        self._executor.shutdown(wait=True)

    def _connection(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("the store is not open")
        return self._db

    async def query(self, sql: str, params: Sequence[Any] = ()) -> list[Row]:
        def run() -> list[Row]:
            return [dict(r) for r in self._connection().execute(sql, params).fetchall()]

        return await self._run(run)

    async def one(self, sql: str, params: Sequence[Any] = ()) -> Row | None:
        rows = await self.query(sql, params)
        return rows[0] if rows else None

    async def transact(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Run ``work`` in one transaction on the store thread."""

        def run() -> T:
            db = self._connection()
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

        return await self._run(run)

    async def write(self, *statements: Statement) -> list[int]:
        """Run the statements in one transaction; returns each row count."""
        return await self.transact(lambda db: [db.execute(sql, params).rowcount for sql, params in statements])
