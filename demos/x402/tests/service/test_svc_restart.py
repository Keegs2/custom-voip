"""Restart recovery: what a stopped or crashed process left behind is ended,
rated and settled by the same rules, and no money fact is lost or doubled."""
from __future__ import annotations

import asyncio
from dataclasses import replace

from svc_harness import ADMIN, BLOCK_30, OPEN_FIRST, Builder
from svc_fakes import PAYER, payment

from x402demo.contracts import CaptureFailed, Price
from x402demo.store import insert, update


async def test_capped_call_in_progress_is_ended_rated_and_captured(build: Builder) -> None:
    old = await build()
    call_id, token = await old.answered_capped()
    await old.crash()
    old.clock.advance(20)

    new = await build()
    call = await new.settled(call_id, "settled")
    assert (call["state"], call["hangup_cause"], call["hangup_by"], call["billsec"]) == (
        "ended", "service_restart", "service", 20,
    )
    assert (call["rated_atomic"], call["charged_atomic"]) == ("34000", "34000")
    assert new.driver.hangups == [(call_id, "service_restart")]
    assert new.gate.capture_calls == [("pay_1", 34_000)]
    # The control token still opens the record; the call is simply over.
    assert (await new.client.get(f"/v1/calls/{call_id}", headers=token)).json()["state"] == "ended"
    assert (await new.client.post(f"/v1/calls/{call_id}/hangup", headers=token)).json() == call
    assert (await new.kinds())[-2:] == ["call_ended", "cdr_rated"]
    assert new.rt.calls.live_calls() == 0


async def test_capped_call_is_never_billed_past_its_limit_after_a_long_outage(build: Builder) -> None:
    old = await build()
    call_id, _ = await old.answered_capped(max_seconds=120)
    await old.crash()
    old.clock.advance(400)
    new = await build()
    call = await new.settled(call_id, "settled")
    assert (call["billsec"], call["rated_atomic"]) == (400, "130000")


async def test_capped_call_whose_authorization_expired_is_failed(build: Builder) -> None:
    old = await build()
    old.gate.upto_validity_seconds = 330
    call_id, _ = await old.answered_capped()
    await old.crash()
    old.clock.advance(331)
    new = await build()
    call = await new.settled(call_id, "failed")
    assert "expired" in call["settlement"]["error"]
    assert (call["charged_atomic"], call["settlement"]["transaction"]) == ("0", None)
    assert new.gate.capture_calls == [] and new.gate.released == ["pay_1"]


async def test_ringing_calls_are_released(build: Builder) -> None:
    old = await build()
    capped = (await old.place_capped()).json()["call"]["id"]
    waiting = old.start_open()
    opened = await old.ringing(2)
    await old.crash()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)

    new = await build()
    for call_id in (capped, opened):
        call = await new.settled(call_id, "not_required")
        assert (call["state"], call["hangup_cause"], call["rated_atomic"]) == ("ended", "service_restart", "0")
    assert sorted(new.gate.released) == ["pay_1", "pay_2"] and new.gate.capture_calls == []
    assert await new.rt.calls.busy_channels() == set()


async def test_open_call_in_progress_is_credited_then_billed(build: Builder) -> None:
    old = await build()
    call_id, token = await old.answered_open()
    await old.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **payment(BLOCK_30, channel="chan-1")})
    await old.crash()
    old.clock.advance(10)

    new = await build()
    call = await new.settled(call_id, "pending")
    assert (call["hangup_cause"], call["billsec"]) == ("service_restart", 10)
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("70000", "22000", "48000")
    assert new.gate.channels["chan-1"].charged == 22_000
    run = (await new.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert run["claims"][0]["call_ids"] == [call_id] and run["total_atomic"] == "22000"


async def _crash_during_first_block(build: Builder):
    old = await build()
    old.gate.capture_hold = asyncio.Event()
    waiting = old.start_open()
    call_id = await old.ringing()
    await old.driver.answer(call_id)
    await old.eventually(lambda: old.gate.capture_calls == [("pay_1", OPEN_FIRST)])
    row = await old.rt.store.one("SELECT * FROM payments WHERE payment_id = 'pay_1'")
    assert (row["state"], row["charged_before"]) == ("capturing", 0)   # the intent is on disk before the charge
    await old.crash()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    old.gate.capture_hold = None
    old.gate.capture_calls.clear()
    return old, call_id


async def test_block_that_landed_before_the_crash_is_counted(build: Builder) -> None:
    old, call_id = await _crash_during_first_block(build)
    await old.gate.capture("pay_1", OPEN_FIRST)     # the gate had committed it; the service never heard
    old.gate.capture_calls.clear()
    old.clock.advance(6)
    new = await build()
    call = await new.settled(call_id, "pending")
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("40000", "16000", "24000")
    assert new.gate.channels["chan-1"].charged == 16_000
    assert new.gate.capture_calls == [] and new.gate.released == []


async def test_block_that_never_landed_is_not_counted(build: Builder) -> None:
    old, call_id = await _crash_during_first_block(build)
    old.clock.advance(6)
    new = await build()
    call = await new.settled(call_id, "not_required")
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("0", "0", "0")
    assert new.gate.channels == {} and new.gate.capture_calls == [] and new.gate.released == ["pay_1"]


async def _crash_during_credit(build: Builder, *, landed: bool):
    old = await build()
    call_id, token = await old.answered_open()
    await old.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await old.settled(call_id, "pending")
    assert old.gate.channels["chan-1"].charged == 16_000
    # Put the record back to the instant after the intent was written.
    await old.rt.store.write(
        update(
            "calls",
            "id",
            call_id,
            {"settlement_status": "none", "credited": 0, "credit_pending": 24_000, "credit_charged_before": 40_000},
        )
    )
    if not landed:
        old.gate.channels["chan-1"] = replace(old.gate.channels["chan-1"], charged=40_000)
    old.gate.credit_calls.clear()
    await old.crash()
    return await build(), call_id


async def test_credit_that_landed_before_the_crash_is_not_repeated(build: Builder) -> None:
    new, call_id = await _crash_during_credit(build, landed=True)
    call = await new.settled(call_id, "pending")
    assert (call["rated_atomic"], call["credited_atomic"]) == ("16000", "24000")
    assert new.gate.credit_calls == [] and new.gate.channels["chan-1"].charged == 16_000


async def test_credit_that_never_landed_is_made(build: Builder) -> None:
    new, call_id = await _crash_during_credit(build, landed=False)
    call = await new.settled(call_id, "pending")
    assert (call["rated_atomic"], call["credited_atomic"]) == ("16000", "24000")
    assert new.gate.credit_calls == [("chan-1", 24_000)] and new.gate.channels["chan-1"].charged == 16_000


async def test_capture_interrupted_between_tries_is_finished_once(build: Builder) -> None:
    old = await build()
    old.gate.capture_failures.append(CaptureFailed("busy", retryable=True))
    call_id, token = await old.answered_capped()
    old.clock.advance(6)
    await old.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await old.eventually(lambda: len(old.gate.capture_calls) == 1)
    assert (await old.admin_call(call_id))["settlement"]["status"] == "pending"
    await old.crash()

    new = await build()
    call = await new.settled(call_id, "settled")
    assert call["charged_atomic"] == "16000" and call["hangup_cause"] == "caller_hangup"
    assert list(new.gate.settlements) == ["pay_1"]
    await new.crash()
    again = await build()                           # a second restart finds nothing left to do
    assert (await again.admin_call(call_id)) == call
    assert len(again.gate.capture_calls) == 2


async def _topup_cut_short(build: Builder):
    old = await build()
    price = Price("exact", 5_000_000, "http://service.test/v1/topup", "Top up.", 120)
    auth = await old.gate.authorize({"payment-signature": payment(5_000_000)["PAYMENT-SIGNATURE"]}, price)
    await old.rt.store.write(
        insert(
            "payments",
            {
                "payment_id": auth.payment_id,
                "purpose": "topup",
                "payer": auth.payer,
                "amount": auth.authorized,
                "state": "capturing",
                "created_at": "2026-12-02T12:00:00.000000Z",
            },
        )
    )
    await old.crash()
    return old


async def test_topup_charged_before_the_crash_is_credited_once(build: Builder) -> None:
    old = await _topup_cut_short(build)
    await old.gate.capture("pay_1", 5_000_000)
    new = await build()
    account = (await new.client.get(f"/v1/accounts/{PAYER}")).json()
    assert account["balance_atomic"] == "5000000" and len(account["entries"]) == 1
    assert (await new.kinds()).count("topup_credited") == 1
    await new.crash()
    again = await build()
    assert (await again.client.get(f"/v1/accounts/{PAYER}")).json() == account
    assert list(again.gate.settlements) == ["pay_1"]


async def test_topup_that_cannot_be_charged_after_the_crash_is_dropped(build: Builder) -> None:
    old = await _topup_cut_short(build)
    old.gate.capture_failures.append(CaptureFailed("authorization expired"))
    new = await build()
    assert (await new.client.get(f"/v1/accounts/{PAYER}")).json()["balance_atomic"] == "0"
    assert new.gate.released == ["pay_1"]
    row = await new.rt.store.one("SELECT state FROM payments WHERE payment_id = 'pay_1'")
    assert row == {"state": "released"}


async def test_orderly_shutdown_settles_live_calls_first(build: Builder) -> None:
    old = await build()
    capped, _ = await old.answered_capped()
    opened, _ = await old.answered_open()
    old.clock.advance(6)
    await old.shutdown()
    assert old.gate.capture_calls[-1] == ("pay_1", 16_000)
    assert old.gate.channels["chan-1"].charged == 16_000

    new = await build()
    assert new.driver.hangups == []                 # nothing was left open
    first, second = await new.admin_call(capped), await new.admin_call(opened)
    assert (first["hangup_cause"], first["settlement"]["status"]) == ("failed", "settled")
    assert (second["hangup_cause"], second["settlement"]["status"], second["credited_atomic"]) == (
        "failed", "pending", "24000",
    )


async def test_timeline_survives_a_restart(build: Builder) -> None:
    old = await build()
    old.rt.timeline.emit("service", "payment_settled", "First.")
    await old.crash()
    new = await build()
    new.rt.timeline.emit("service", "payment_settled", "Second.")
    events = (await new.client.get("/v1/admin/events", headers=ADMIN)).json()["events"]
    assert [(e["id"], e["summary"]) for e in events] == [(1, "First."), (2, "Second.")]
