"""The small parts under the service: the real clock, the store, the tokens."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from x402demo.clock import SystemClock, from_wire, sleep, to_wire, wait_event
from x402demo.security import bearer, new_control_token, secret_matches, token_matches
from x402demo.store import Store, insert, update


async def test_system_clock_timers() -> None:
    clock = SystemClock()
    assert clock.now().tzinfo is timezone.utc
    event = asyncio.Event()
    assert await wait_event(clock, event, 0.01) is False
    clock.call_later(0.01, event.set)
    assert await wait_event(clock, event, 5) is True
    assert await wait_event(clock, event, 0) is True
    started = asyncio.get_running_loop().time()
    await sleep(clock, 0.02)
    assert asyncio.get_running_loop().time() - started >= 0.015


def test_wire_times_round_trip_in_utc() -> None:
    eastern = timezone(timedelta(hours=-5))
    moment = datetime(2026, 12, 2, 7, 0, 0, 250_000, tzinfo=eastern)
    assert to_wire(moment) == "2026-12-02T12:00:00.250000Z"
    assert from_wire(to_wire(moment)) == moment


def test_control_tokens_are_random_and_stored_hashed() -> None:
    token, stored = new_control_token()
    other, _ = new_control_token()
    assert token != other and len(token) >= 43      # 32 random bytes
    assert token not in stored and len(stored) == 64
    assert token_matches(token, stored)
    assert not token_matches(other, stored)
    assert not token_matches(None, stored) and not token_matches(token, None) and not token_matches(None, None)
    assert not token_matches("", stored)


def test_secret_comparison() -> None:
    assert secret_matches("the-admin-token", "the-admin-token")
    for presented in (None, "", "the-admin-toke", "the-admin-token ", "THE-ADMIN-TOKEN"):
        assert not secret_matches(presented, "the-admin-token")


@pytest.mark.parametrize(
    ("header", "token"),
    [("Bearer abc", "abc"), ("bearer abc", "abc"), ("Bearer  abc ", "abc"), ("Basic abc", None), ("Bearer", None), ("", None)],
)
def test_bearer_parsing(header: str, token: str | None) -> None:
    assert bearer({"authorization": header} if header else {}) == token


async def test_store_transactions_and_column_checks(tmp_path: Path) -> None:
    store = Store(tmp_path / "nested" / "service.sqlite3")
    await store.open()
    try:
        assert (await store.one("PRAGMA journal_mode"))["journal_mode"] == "wal"
        row = {"payment_id": "p1", "purpose": "topup", "payer": "0xab", "amount": 5, "state": "capturing", "created_at": "t"}
        await store.write(insert("payments", row))
        # One failing statement undoes the whole transaction.
        with pytest.raises(Exception):
            await store.write(
                update("payments", "payment_id", "p1", {"state": "captured"}),
                insert("payments", row),
            )
        assert (await store.one("SELECT state FROM payments"))["state"] == "capturing"
        for bad in ({"state; DROP TABLE payments": 1}, {}):
            with pytest.raises(ValueError):
                update("payments", "payment_id", "p1", bad)
        with pytest.raises(ValueError):
            insert("payments", {"nope": 1})
        # Amounts keep every atomic unit, far beyond 32 bits.
        await store.write(update("payments", "payment_id", "p1", {"amount": 9_000_000_000_000_001}))
        assert (await store.one("SELECT amount FROM payments"))["amount"] == 9_000_000_000_000_001
    finally:
        await store.close()
