"""Open-ended calls: a payment channel, a voucher per block of talk time, the
rated record as the bill, and billing runs that claim afterwards."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from svc_harness import ADMIN, BLOCK_30, OPEN_FIRST, Builder, Harness
from svc_fakes import NUMBER, OTHER_PAYER, PAYER, payment

from x402demo.contracts import Authorization, CaptureFailed


def block(channel: str = "chan-1", **extra: str) -> dict[str, str]:
    return payment(BLOCK_30, channel=channel, **extra)


async def test_full_flow_with_credit_and_billing_run(svc: Harness) -> None:
    challenge = await svc.client.post("/v1/calls", json={"to": NUMBER, "mode": "open"})
    assert challenge.status_code == 402
    accepts = json.loads(base64.b64decode(challenge.headers["PAYMENT-REQUIRED"]))["accepts"][0]
    assert accepts["scheme"] == "batch-settlement" and accepts["amount"] == str(OPEN_FIRST)
    assert accepts["minDeposit"] == "1000000" and accepts["maxTimeoutSeconds"] == 30 + 120

    pending = svc.start_open()
    call_id = await svc.ringing()
    await asyncio.sleep(0.02)
    assert not pending.done()                       # the request waits for the answer
    assert svc.gate.capture_calls == []             # and nothing is charged while it rings
    svc.clock.advance(4)
    await svc.driver.answer(call_id)
    response = await pending
    assert response.status_code == 201
    assert response.headers["PAYMENT-RESPONSE"] == "settled-pay_1"
    assert set(response.json()) == {"call", "control_token"}
    token = {"Authorization": f"Bearer {response.json()['control_token']}"}
    call = response.json()["call"]
    assert (call["state"], call["scheme"], call["channel_id"], call["max_seconds"]) == (
        "active", "batch-settlement", "chan-1", None,
    )
    assert call["answered_at"] == "2026-12-02T12:00:04.000000Z"
    assert call["paid_through"] == "2026-12-02T12:00:34.000000Z"
    assert call["authorized_atomic"] == call["charged_atomic"] == "40000"
    assert call["settlement"]["status"] == "none"

    # 402 without a voucher, then two blocks, then too far ahead.
    unpaid = await svc.client.post(f"/v1/calls/{call_id}/extend", headers=token)
    assert unpaid.status_code == 402
    extend_accepts = unpaid.json()["accepts"][0]
    assert (extend_accepts["scheme"], extend_accepts["amount"]) == ("batch-settlement", str(BLOCK_30))
    assert extend_accepts["resource"] == f"http://service.test/v1/calls/{call_id}/extend"
    extended = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert extended.status_code == 200 and set(extended.json()) == {"call"}
    assert extended.headers["PAYMENT-RESPONSE"] == "settled-pay_2"
    assert extended.json()["call"]["paid_through"] == "2026-12-02T12:01:04.000000Z"
    assert extended.json()["call"]["charged_atomic"] == extended.json()["call"]["authorized_atomic"] == "70000"
    svc.clock.advance(1)                            # 59 seconds ahead: still allowed
    assert (await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})).status_code == 200
    early = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert (early.status_code, early.json()["error"]) == (409, "too_early")
    early_unpaid = await svc.client.post(f"/v1/calls/{call_id}/extend", headers=token)
    assert early_unpaid.status_code == 409         # not a 402: more time cannot be bought yet
    assert len(svc.gate.auths) == 3

    svc.clock.advance(41)                           # 42 seconds of talk
    ended = (await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)).json()
    assert (ended["state"], ended["billsec"], ended["hangup_cause"]) == ("ended", 42, "caller_hangup")
    final = await svc.settled(call_id, "pending")
    # Three blocks were paid for (100000); the record rates at 52000; the rest goes back.
    assert (final["charged_atomic"], final["rated_atomic"], final["credited_atomic"]) == ("100000", "52000", "48000")
    assert final["settlement"]["transaction"] is None and final["settlement"]["billing_run_id"] is None
    assert svc.gate.credit_calls == [("chan-1", 48_000)]
    assert svc.gate.channels["chan-1"].charged == 52_000
    assert svc.gate.channels["chan-1"].claimed == 0

    late = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert (late.status_code, late.json()["error"]) == (409, "call_not_active")

    run = await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)
    assert run.status_code == 200
    assert run.json() == {
        "id": 1,
        "at": run.json()["at"],
        "trigger": "manual",
        "total_atomic": "52000",
        "total_usd": "0.052000",
        "claim_transaction": "0xclaim1",
        "settle_transaction": "0xsettle1",
        "claims": [
            {"channel_id": "chan-1", "payer": PAYER, "amount_atomic": "52000", "amount_usd": "0.052000", "call_ids": [call_id]}
        ],
        "skipped": [],
        "error": None,
    }
    billed = await svc.admin_call(call_id)
    assert billed["settlement"] == {
        "status": "settled",
        "transaction": "0xsettle1",
        "billing_run_id": 1,
        "settled_at": run.json()["at"],
        "error": None,
    }
    assert (await svc.client.get("/v1/admin/billing-runs", headers=ADMIN)).json() == {"billing_runs": [run.json()]}
    summary = (await svc.client.get("/v1/admin/summary", headers=ADMIN)).json()
    assert summary["schemes"]["batch-settlement"] == {"count": 1, "amount_atomic": "52000", "amount_usd": "0.052000"}
    assert summary["unclaimed_atomic"] == "0" and summary["last_billing_run"]["id"] == 1
    kinds = await svc.kinds()
    assert kinds == ["call_ringing", "call_answered", "call_extended", "call_extended", "call_ended", "cdr_rated"]


@pytest.mark.parametrize("cause", ["no_answer", "busy", "failed"])
async def test_unanswered_call_is_a_409_and_charges_nothing(svc: Harness, cause: str) -> None:
    pending = svc.start_open()
    call_id = await svc.ringing()
    await svc.driver.end(call_id, cause, "switch")
    response = await pending
    assert response.status_code == 409
    assert response.json()["error"] == "call_not_answered" and response.json()["hangup_cause"] == cause
    assert "control_token" not in response.text and "PAYMENT-RESPONSE" not in response.headers
    call = await svc.settled(call_id, "not_required")
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("0", "0", "0")
    assert svc.gate.released == ["pay_1"] and svc.gate.capture_calls == [] and svc.gate.channels == {}


async def test_no_answer_in_time_ends_the_wait(svc: Harness) -> None:
    pending = svc.start_open()
    call_id = await svc.ringing()
    svc.clock.advance(34)
    await asyncio.sleep(0.02)
    assert not pending.done() and svc.driver.hangups == []
    svc.clock.advance(1)                            # ring timeout + 5 seconds
    response = await pending
    assert (response.status_code, response.json()["hangup_cause"]) == (409, "no_answer")
    assert svc.driver.hangups == [(call_id, "no_answer")]
    await svc.settled(call_id, "not_required")
    assert svc.gate.released == ["pay_1"]


async def test_originate_failure(svc: Harness) -> None:
    svc.driver.fail_originate = True
    response = await svc.start_open()
    assert (response.status_code, response.json()["error"]) == (502, "call_failed")
    assert svc.gate.released == ["pay_1"]


async def test_first_capture_failure_ends_the_call(svc: Harness) -> None:
    svc.gate.capture_failures.append(CaptureFailed("the deposit reverted"))
    pending = svc.start_open()
    call_id = await svc.ringing()
    await svc.driver.answer(call_id)
    response = await pending
    assert (response.status_code, response.json()["error"]) == (502, "payment_failed")
    assert svc.driver.hangups == [(call_id, "failed")]
    call = await svc.settled(call_id, "failed")
    assert (call["state"], call["hangup_cause"]) == ("ended", "failed")
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("0", "0", "0")
    assert call["settlement"]["error"] == "the deposit reverted"
    assert svc.gate.released == ["pay_1"] and svc.gate.channels == {}
    assert await svc.rt.calls.busy_channels() == set()


async def test_answer_then_hangup_before_the_charge(svc: Harness) -> None:
    svc.gate.capture_hold = asyncio.Event()         # never set: nothing may be captured
    pending = svc.start_open()
    call_id = await svc.ringing()
    await svc.driver.answer(call_id)
    await svc.driver.end(call_id, "callee_hangup", "callee")
    svc.gate.capture_hold.set()
    response = await pending
    await svc.rt.calls.drain()
    call = await svc.admin_call(call_id)
    # Either order of the race leaves the books straight: nothing owed, or the
    # first block charged and credited back down to the rated record.
    if response.status_code == 409:
        assert call["settlement"]["status"] == "not_required" and call["charged_atomic"] == "0"
        assert svc.gate.channels == {}
    else:
        assert call["settlement"]["status"] == "pending"
        assert svc.gate.channels["chan-1"].charged == int(call["rated_atomic"]) == 16_000
    assert svc.rt.calls.live_calls() == 0


async def test_extend_needs_a_live_answered_call(svc: Harness) -> None:
    pending = svc.start_open()
    call_id = await svc.ringing()
    token_hash = (await svc.call_row(call_id))["token_hash"]
    assert token_hash                                # ringing: no token has been returned yet
    await svc.driver.answer(call_id)
    token = {"Authorization": f"Bearer {(await pending).json()['control_token']}"}
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    for headers in (token, {**token, **block()}):
        response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers=headers)
        assert (response.status_code, response.json()["error"]) == (409, "call_not_active")
    assert len(svc.gate.auths) == 1


async def test_extend_loses_the_race_with_hangup_before_the_charge(svc: Harness) -> None:
    call_id, token = await svc.answered_open()

    async def hang_up_meanwhile(auth: Authorization) -> None:
        svc.gate.after_authorize = None
        await svc.driver.end(call_id, "callee_hangup", "callee")

    svc.gate.after_authorize = hang_up_meanwhile
    response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert (response.status_code, response.json()["error"]) == (409, "call_not_active")
    assert svc.gate.released == ["pay_2"]
    assert svc.gate.capture_calls == [("pay_1", OPEN_FIRST)]
    call = await svc.settled(call_id, "pending")
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("40000", "16000", "24000")
    assert svc.gate.channels["chan-1"].charged == 16_000


async def test_hangup_during_an_extend_charge_is_credited_back(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    svc.clock.advance(10)
    svc.gate.capture_hold = asyncio.Event()
    extending = asyncio.ensure_future(svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()}))
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 2)
    await svc.driver.end(call_id, "callee_hangup", "callee")
    await asyncio.sleep(0.02)
    assert (await svc.call_row(call_id))["state"] == "active"   # the end waits for the charge in flight
    svc.gate.capture_hold.set()
    assert (await extending).status_code == 200
    call = await svc.settled(call_id, "pending")
    assert (call["billsec"], call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == (
        10, "70000", "22000", "48000",
    )
    assert svc.gate.channels["chan-1"].charged == 22_000


async def test_extend_capture_failure_adds_no_time(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    svc.gate.capture_failures.append(CaptureFailed("voucher below the charged total"))
    response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert (response.status_code, response.json()["error"]) == (502, "payment_failed")
    call = (await svc.client.get(f"/v1/calls/{call_id}", headers=token)).json()
    assert (call["state"], call["charged_atomic"], call["paid_through"]) == ("active", "40000", "2026-12-02T12:00:30.000000Z")
    assert svc.gate.released == ["pay_2"]


async def test_extend_must_use_the_calls_own_channel(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    for headers in (block("chan-2"), payment(BLOCK_30, channel="chan-1", payer=OTHER_PAYER)):
        response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **headers})
        assert (response.status_code, response.json()["error"]) == (409, "wrong_channel")
    assert svc.gate.released == ["pay_2", "pay_3"]
    assert svc.gate.capture_calls == [("pay_1", OPEN_FIRST)]


async def test_two_extends_at_once_cannot_pay_past_the_lead(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    svc.gate.authorize_hold = asyncio.Event()       # paid 60 seconds ahead: one more block fits, not two
    svc.clock.advance(1)
    both = [
        asyncio.ensure_future(svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()}))
        for _ in range(2)
    ]
    await svc.eventually(lambda: len(svc.gate.seen_nonces) == 4)
    svc.gate.authorize_hold.set()
    answers = sorted([((await r).status_code, (await r).json().get("error")) for r in both], key=str)
    assert answers == [(200, None), (409, "too_early")]
    assert (await svc.call_row(call_id))["charged"] == OPEN_FIRST + 2 * BLOCK_30
    assert len(svc.gate.released) == 1


async def test_payment_lapse_hangs_up_after_the_grace(svc: Harness) -> None:
    call_id, _ = await svc.answered_open()
    svc.clock.advance(32.9)
    await asyncio.sleep(0.02)
    assert svc.driver.hangups == []
    svc.clock.advance(0.1)                          # paid_through + 3 seconds of grace
    await svc.eventually(lambda: svc.driver.hangups == [(call_id, "payment_lapsed")])
    call = await svc.settled(call_id, "pending")
    assert (call["hangup_cause"], call["hangup_by"], call["billsec"]) == ("payment_lapsed", "service", 33)
    # 33 seconds rate above the one block paid for: the bill is what was paid.
    assert (call["charged_atomic"], call["rated_atomic"], call["credited_atomic"]) == ("40000", "40000", "0")
    assert svc.gate.credit_calls == []


async def test_a_paid_block_moves_the_watchdog(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    svc.clock.advance(31)                           # inside the grace
    response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    assert response.json()["call"]["paid_through"] == "2026-12-02T12:01:00.000000Z"
    svc.clock.advance(31.9)
    await asyncio.sleep(0.02)
    assert svc.driver.hangups == []
    svc.clock.advance(0.1)
    await svc.eventually(lambda: svc.driver.hangups == [(call_id, "payment_lapsed")])
    await svc.settled(call_id, "pending")


async def test_max_call_seconds_does_not_apply(build: Builder) -> None:
    svc = await build(max_call_seconds=60, open_max_lead_seconds=600)
    call_id, token = await svc.answered_open()
    for _ in range(3):
        await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **block()})
    svc.clock.advance(100)
    await asyncio.sleep(0.02)
    assert svc.driver.hangups == [] and (await svc.call_row(call_id))["state"] == "active"
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    assert (await svc.settled(call_id, "pending"))["billsec"] == 100


async def test_credit_failure_is_recorded_on_the_call(svc: Harness) -> None:
    svc.gate.credit_failures += [CaptureFailed("busy", retryable=True), CaptureFailed("resync refused")]
    call_id, token = await svc.answered_open()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.eventually(lambda: len(svc.gate.credit_calls) == 1)
    svc.clock.advance(1)
    call = await svc.settled(call_id, "pending")
    assert len(svc.gate.credit_calls) == 2
    assert (call["rated_atomic"], call["credited_atomic"]) == ("16000", "0")
    assert "resync refused" in call["settlement"]["error"]


# -- billing runs -----------------------------------------------------------------------
async def test_billing_run_skips_channels_with_a_live_call(svc: Harness) -> None:
    done, done_token = await svc.answered_open("chan-done")
    await svc.client.post(f"/v1/calls/{done}/hangup", headers=done_token)
    await svc.settled(done, "pending")
    live, live_token = await svc.answered_open("chan-live")

    run = (await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert svc.gate.billing_skips == [{"chan-live"}]
    assert [c["channel_id"] for c in run["claims"]] == ["chan-done"] and run["skipped"] == ["chan-live"]
    assert (await svc.admin_call(done))["settlement"]["status"] == "settled"
    assert (await svc.admin_call(live))["settlement"]["status"] == "none"
    assert svc.gate.channels["chan-live"].claimed == 0

    # A finished call on a channel that still has a live one waits too.
    await svc.client.post(f"/v1/calls/{live}/hangup", headers=live_token)
    await svc.settled(live, "pending")
    again, _ = await svc.answered_open("chan-live")
    second = (await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert second["claims"] == [] and svc.gate.billing_skips[1] == {"chan-live"}
    assert (await svc.admin_call(live))["settlement"]["status"] == "pending"
    await svc.driver.end(again, "callee_hangup", "callee")
    await svc.settled(again, "pending")
    third = (await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert third["claims"][0]["call_ids"] == [live, again] and third["claims"][0]["amount_atomic"] == "32000"
    assert {(await svc.admin_call(c))["settlement"]["billing_run_id"] for c in (live, again)} == {3}


async def test_a_call_placed_during_a_run_waits_for_it(svc: Harness) -> None:
    release_run = asyncio.Event()
    real_run = svc.gate.run_billing

    async def slow_run(**kwargs):
        await release_run.wait()
        return await real_run(**kwargs)

    svc.gate.run_billing = slow_run  # type: ignore[method-assign]
    running = asyncio.ensure_future(svc.client.post("/v1/admin/billing-runs", headers=ADMIN))
    await asyncio.sleep(0.02)
    pending = svc.start_open()
    await svc.eventually(lambda: len(svc.gate.auths) == 1)
    await asyncio.sleep(0.02)
    assert svc.driver.requests == {}                # authorized, but not on the books until the run is over
    release_run.set()
    assert (await running).status_code == 200
    call_id = await svc.ringing()
    await svc.driver.answer(call_id)
    assert (await pending).status_code == 201


async def test_failed_billing_run_leaves_calls_pending(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.settled(call_id, "pending")
    svc.gate.billing_error = "the claim transaction reverted"
    run = (await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert run["error"] == "the claim transaction reverted" and run["claims"] == [] and run["total_atomic"] == "0"
    assert (await svc.admin_call(call_id))["settlement"]["status"] == "pending"
    svc.gate.billing_error = None
    await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)
    assert (await svc.admin_call(call_id))["settlement"]["billing_run_id"] == 2


async def test_a_run_catches_up_calls_claimed_without_a_mark(svc: Harness) -> None:
    call_id, token = await svc.answered_open()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.settled(call_id, "pending")
    await svc.gate.run_billing()                    # claimed on-chain; the service never recorded it
    run = (await svc.client.post("/v1/admin/billing-runs", headers=ADMIN)).json()
    assert run["claims"] == []
    settlement = (await svc.admin_call(call_id))["settlement"]
    assert (settlement["status"], settlement["billing_run_id"], settlement["transaction"]) == ("settled", None, None)


async def test_scheduled_runs(build: Builder) -> None:
    svc = await build(billing_run_seconds=300)
    await asyncio.sleep(0.02)
    svc.clock.advance(300)
    await svc.eventually(lambda: len(svc.gate.billing_skips) == 1)
    await asyncio.sleep(0.02)
    assert (await svc.client.get("/v1/admin/billing-runs", headers=ADMIN)).json() == {"billing_runs": []}

    call_id, token = await svc.answered_open()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.settled(call_id, "pending")
    svc.clock.advance(300)

    async def recorded() -> bool:
        return (await svc.call_row(call_id))["settlement_status"] == "settled"

    await svc.eventually(recorded)
    runs = (await svc.client.get("/v1/admin/billing-runs", headers=ADMIN)).json()["billing_runs"]
    assert [(r["id"], r["trigger"], r["total_atomic"]) for r in runs] == [(1, "schedule", "16000")]


# -- closing a channel ---------------------------------------------------------------------
async def test_channel_close(svc: Harness) -> None:
    close = {"PAYMENT-SIGNATURE": json.dumps({"channel": "chan-1"})}
    assert (await svc.client.post("/v1/channels/close")).status_code == 402

    call_id, token = await svc.answered_open()
    busy = await svc.client.post("/v1/channels/close", headers=close)
    assert (busy.status_code, busy.json()["error"]) == (409, "channel_busy")
    assert svc.gate.channels["chan-1"].closed is False

    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.settled(call_id, "pending")
    closed = await svc.client.post("/v1/channels/close", headers=close)
    assert closed.status_code == 200 and closed.headers["PAYMENT-RESPONSE"] == "closed"
    assert closed.json() == {
        "channel_id": "chan-1",
        "refunded_atomic": "984000",
        "refunded_usd": "0.984000",
        "transaction": "0xclose",
    }
    settlement = (await svc.admin_call(call_id))["settlement"]
    assert (settlement["status"], settlement["transaction"]) == ("settled", "0xclose")
    channels = (await svc.client.get("/v1/admin/channels", headers=ADMIN)).json()
    assert channels[0]["closed"] is True and channels[0]["active_call_id"] is None
