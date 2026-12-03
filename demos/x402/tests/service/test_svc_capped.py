"""Capped calls: paid with the ``upto`` scheme, charged once after hang-up."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from svc_harness import ADMIN, CAPPED_120, Builder, Harness
from svc_fakes import NUMBER, PAYER, payment

from x402demo.contracts import CaptureFailed


async def test_full_flow(svc: Harness) -> None:
    challenge = await svc.client.post("/v1/calls", json={"to": NUMBER, "mode": "capped", "max_seconds": 120})
    assert challenge.status_code == 402
    accepts = json.loads(base64.b64decode(challenge.headers["PAYMENT-REQUIRED"]))["accepts"][0]
    assert accepts["scheme"] == "upto" and accepts["amount"] == str(CAPPED_120)
    assert accepts["maxTimeoutSeconds"] == 30 + 120 + 180
    assert accepts["resource"] == "http://service.test/v1/calls"
    assert svc.driver.requests == {}

    placed = await svc.place_capped()
    assert placed.status_code == 202
    assert "PAYMENT-RESPONSE" not in placed.headers
    assert set(placed.json()) == {"call", "control_token"}
    call = placed.json()["call"]
    token = {"Authorization": f"Bearer {placed.json()['control_token']}"}
    call_id = call["id"]
    assert call == {
        "id": call_id,
        "mode": "capped",
        "state": "ringing",
        "to": NUMBER,
        "driver": "simulated",
        "payer": PAYER,
        "scheme": "upto",
        "channel_id": None,
        "created_at": call["created_at"],
        "answered_at": None,
        "ended_at": None,
        "billsec": 0,
        "hangup_cause": None,
        "hangup_by": None,
        "max_seconds": 120,
        "paid_through": None,
        "authorized_atomic": "130000",
        "authorized_usd": "0.130000",
        "charged_atomic": "0",
        "charged_usd": "0.000000",
        "rated_atomic": None,
        "rated_usd": None,
        "credited_atomic": "0",
        "credited_usd": "0.000000",
        "rating": {
            "prefix": "1",
            "label": "US and Canada",
            "rate_per_minute_usd": "0.060000",
            "connect_fee_usd": "0.010000",
            "increment_seconds": 6,
            "increments": None,
        },
        "settlement": {"status": "none", "transaction": None, "billing_run_id": None, "settled_at": None, "error": None},
    }
    assert call_id.startswith("call_") and len(call_id) == 25
    request = svc.driver.requests[call_id]
    assert (request.to, request.ring_timeout_seconds, request.sim) == (NUMBER, 30, None)

    await svc.answer(call_id)
    active = (await svc.client.get(f"/v1/calls/{call_id}", headers=token)).json()
    assert active["state"] == "active" and active["answered_at"] == active["created_at"]
    assert svc.gate.capture_calls == []

    svc.clock.advance(42)
    ended = await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    assert ended.status_code == 200
    body = ended.json()
    assert (body["state"], body["hangup_cause"], body["hangup_by"], body["billsec"]) == (
        "ended", "caller_hangup", "caller", 42,
    )
    assert body["rated_atomic"] == "52000" and body["rating"]["increments"] == 7

    final = await svc.settled(call_id, "settled")
    assert final["charged_atomic"] == "52000" and final["rated_usd"] == "0.052000"
    assert final["settlement"] == {
        "status": "settled",
        "transaction": "0xtxpay_1",
        "billing_run_id": None,
        "settled_at": final["settlement"]["settled_at"],
        "error": None,
    }
    assert svc.gate.capture_calls == [("pay_1", 52_000)]
    assert svc.gate.released == []

    again = await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    assert again.status_code == 200 and again.json() == final
    assert svc.gate.capture_calls == [("pay_1", 52_000)]
    assert await svc.kinds() == ["call_ringing", "call_answered", "call_ended", "cdr_rated"]


async def test_sim_options_reach_the_driver(svc: Harness) -> None:
    placed = await svc.place_capped(sim={"outcome": "busy", "ring_seconds": 1.5})
    request = svc.driver.requests[placed.json()["call"]["id"]]
    assert (request.sim.outcome, request.sim.ring_seconds, request.sim.remote_hangup_after) == ("busy", 1.5, None)


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"to": NUMBER}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": "120"}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 120.5}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 120, "extra": 1}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 120, "sim": {"outcome": "explode"}}, 400, "invalid_request"),
        ({"to": 16175550123, "mode": "capped", "max_seconds": 120}, 400, "invalid_request"),
        ({"to": "911", "mode": "capped", "max_seconds": 120}, 422, "invalid_number"),
        ({"to": "+19005550100", "mode": "capped", "max_seconds": 120}, 422, "premium"),
        ({"to": "+442071234567", "mode": "capped", "max_seconds": 120}, 422, "not_rateable"),
        ({"to": NUMBER, "mode": "capped"}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 5}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 601}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "open", "max_seconds": 60}, 422, "invalid_max_seconds"),
    ],
)
@pytest.mark.parametrize("paying", [False, True])
async def test_a_bad_request_never_gets_a_402(svc: Harness, body: dict, status: int, code: str, paying: bool) -> None:
    response = await svc.client.post("/v1/calls", json=body, headers=payment(CAPPED_120) if paying else {})
    assert (response.status_code, response.json()["error"]) == (status, code)
    assert svc.gate.auths == {} and svc.driver.requests == {}


async def test_malformed_json_is_a_400(svc: Harness) -> None:
    response = await svc.client.post("/v1/calls", content=b"{to:", headers={"content-type": "application/json"})
    assert (response.status_code, response.json()["error"]) == (400, "invalid_request")


async def test_capacity_is_checked_before_payment(svc: Harness) -> None:
    first, first_token = await svc.answered_capped()
    await svc.place_capped()
    full = await svc.client.post("/v1/calls", json={"to": NUMBER, "mode": "capped", "max_seconds": 120})
    assert (full.status_code, full.json()["error"]) == (503, "at_capacity")
    assert full.headers["Retry-After"] == "5"
    bad = await svc.client.post("/v1/calls", json={"to": "911", "mode": "capped", "max_seconds": 120})
    assert bad.status_code == 422

    await svc.client.post(f"/v1/calls/{first}/hangup", headers=first_token)
    free = await svc.client.post("/v1/calls", json={"to": NUMBER, "mode": "capped", "max_seconds": 120})
    assert free.status_code == 402


async def test_two_payments_cannot_take_the_last_line(build: Builder) -> None:
    svc = await build(max_concurrent_calls=1)
    svc.gate.authorize_hold = asyncio.Event()
    both = [asyncio.ensure_future(svc.place_capped()) for _ in range(2)]
    await svc.eventually(lambda: len(svc.gate.seen_nonces) == 2)
    svc.gate.authorize_hold.set()
    statuses = sorted([(await r).status_code for r in both])
    assert statuses == [202, 503]
    assert len(svc.driver.requests) == 1
    assert len(svc.gate.released) == 1


async def test_payment_problems(svc: Harness) -> None:
    under = await svc.place_capped(amount=1)
    assert under.status_code == 402 and "PAYMENT-REQUIRED" in under.headers
    svc.gate.unavailable = True
    down = await svc.place_capped()
    assert (down.status_code, down.json()["error"]) == (503, "payment_unavailable")
    assert svc.driver.requests == {}


async def test_originate_failure_releases_the_payment(svc: Harness) -> None:
    svc.driver.fail_originate = True
    response = await svc.place_capped()
    assert (response.status_code, response.json()["error"]) == (502, "call_failed")
    assert svc.gate.released == ["pay_1"] and svc.gate.capture_calls == []
    call = (await svc.client.get("/v1/admin/calls", headers=ADMIN)).json()["calls"][0]
    assert (call["state"], call["hangup_cause"], call["rated_atomic"]) == ("ended", "failed", "0")
    assert call["settlement"]["status"] == "not_required"
    assert svc.rt.calls.live_calls() == 0


@pytest.mark.parametrize("cause", ["no_answer", "busy", "failed"])
async def test_unanswered_call_costs_nothing(svc: Harness, cause: str) -> None:
    placed = await svc.place_capped()
    call_id = placed.json()["call"]["id"]
    await svc.driver.end(call_id, cause, "switch")
    call = await svc.settled(call_id, "not_required")
    assert (call["state"], call["hangup_cause"], call["hangup_by"]) == ("ended", cause, "switch")
    assert (call["billsec"], call["rated_atomic"], call["charged_atomic"]) == (0, "0", "0")
    assert call["answered_at"] is None and call["rating"]["increments"] is None
    assert svc.gate.released == ["pay_1"] and svc.gate.capture_calls == []


async def test_hangup_while_ringing_costs_nothing(svc: Harness) -> None:
    placed = await svc.place_capped()
    call_id = placed.json()["call"]["id"]
    token = {"Authorization": f"Bearer {placed.json()['control_token']}"}
    ended = await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    assert (ended.json()["state"], ended.json()["hangup_cause"], ended.json()["rated_atomic"]) == (
        "ended", "caller_hangup", "0",
    )
    await svc.settled(call_id, "not_required")
    assert svc.gate.released == ["pay_1"]


async def test_callee_hangup_is_charged_for_the_time_used(svc: Harness) -> None:
    call_id, _ = await svc.answered_capped()
    svc.clock.advance(7)
    await svc.driver.end(call_id, "callee_hangup", "callee")
    call = await svc.settled(call_id, "settled")
    assert (call["hangup_by"], call["billsec"], call["charged_atomic"]) == ("callee", 7, "22000")


async def test_max_duration_hangs_up_and_charges_the_ceiling(svc: Harness) -> None:
    call_id, _ = await svc.answered_capped(max_seconds=120)
    svc.clock.advance(119)
    await asyncio.sleep(0.02)
    assert svc.driver.hangups == []
    svc.clock.advance(1)
    await svc.eventually(lambda: svc.driver.hangups == [(call_id, "max_duration")])
    call = await svc.settled(call_id, "settled")
    assert (call["hangup_cause"], call["hangup_by"], call["billsec"]) == ("max_duration", "service", 120)
    assert call["rated_atomic"] == call["authorized_atomic"] == call["charged_atomic"] == "130000"


async def test_a_second_over_the_limit_is_not_billed(svc: Harness) -> None:
    svc.driver.extra_billsec = 1
    call_id, _ = await svc.answered_capped(max_seconds=120)
    svc.clock.advance(120)
    call = await svc.settled(call_id, "settled")
    assert call["billsec"] == 121
    assert call["rated_atomic"] == "130000" and call["rating"]["increments"] == 20
    assert svc.gate.capture_calls == [("pay_1", 130_000)]


async def test_hangup_is_recorded_even_when_the_driver_stays_silent(svc: Harness) -> None:
    call_id, token = await svc.answered_capped()
    svc.clock.advance(10)
    svc.driver.silent_hangup = True
    pending = asyncio.ensure_future(svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token))
    await svc.eventually(lambda: svc.driver.hangups == [(call_id, "caller_hangup")])
    assert not pending.done()
    svc.clock.advance(5)
    body = (await pending).json()
    assert (body["state"], body["hangup_cause"], body["hangup_by"], body["billsec"]) == (
        "ended", "caller_hangup", "caller", 15,
    )
    await svc.settled(call_id, "settled")
    # The driver's own late report changes nothing.
    await svc.driver.end(call_id, "failed", "switch")
    assert (await svc.admin_call(call_id))["hangup_cause"] == "caller_hangup"


async def test_capture_is_retried_while_retryable(svc: Harness) -> None:
    svc.gate.capture_failures += [CaptureFailed("busy", retryable=True), CaptureFailed("busy", retryable=True)]
    call_id, token = await svc.answered_capped()
    svc.clock.advance(6)
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 1)
    assert (await svc.admin_call(call_id))["settlement"]["status"] == "pending"
    svc.clock.advance(1)
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 2)
    svc.clock.advance(3)
    call = await svc.settled(call_id, "settled")
    assert svc.gate.capture_calls == [("pay_1", 16_000)] * 3
    assert call["charged_atomic"] == "16000" and call["settlement"]["error"] is None


async def test_capture_gives_up_after_three_tries(svc: Harness) -> None:
    svc.gate.capture_failures += [CaptureFailed("facilitator timeout", retryable=True)] * 3
    call_id, token = await svc.answered_capped()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 1)
    svc.clock.advance(1)
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 2)
    svc.clock.advance(3)
    call = await svc.settled(call_id, "failed")
    assert len(svc.gate.capture_calls) == 3
    assert call["settlement"]["error"] == "facilitator timeout" and call["settlement"]["transaction"] is None
    assert (call["charged_atomic"], call["rated_atomic"]) == ("0", "16000")
    assert svc.gate.released == ["pay_1"]


async def test_capture_that_cannot_be_retried_fails_at_once(svc: Harness) -> None:
    svc.gate.capture_failures.append(CaptureFailed("insufficient allowance"))
    call_id, token = await svc.answered_capped()
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    call = await svc.settled(call_id, "failed")
    assert len(svc.gate.capture_calls) == 1
    assert call["settlement"]["error"] == "insufficient allowance"


async def test_capture_is_not_retried_past_the_authorization(svc: Harness) -> None:
    svc.gate.upto_validity_seconds = 20
    svc.gate.capture_failures.append(CaptureFailed("busy", retryable=True))
    call_id, token = await svc.answered_capped()
    svc.clock.advance(19)
    await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)
    await svc.eventually(lambda: len(svc.gate.capture_calls) == 1)
    svc.clock.advance(1)
    call = await svc.settled(call_id, "failed")
    assert len(svc.gate.capture_calls) == 1
    assert "expired" in call["settlement"]["error"]


# -- the control token ----------------------------------------------------------------
async def test_call_routes_need_the_calls_own_token(svc: Harness) -> None:
    first, first_token = await svc.answered_capped()
    second, second_token = await svc.answered_capped()
    unknown = "call_" + "0" * 20
    for method, path in [("GET", ""), ("POST", "/hangup"), ("POST", "/extend")]:
        answers = [
            await svc.client.request(method, f"/v1/calls/{first}{path}"),
            await svc.client.request(method, f"/v1/calls/{first}{path}", headers=second_token),
            await svc.client.request(method, f"/v1/calls/{first}{path}", headers=ADMIN),
            await svc.client.request(method, f"/v1/calls/{unknown}{path}", headers=first_token),
            await svc.client.request(method, f"/v1/calls/not-a-call{path}", headers=first_token),
        ]
        # An unknown call and a wrong token are indistinguishable.
        assert {(a.status_code, a.text) for a in answers} == {(401, answers[0].text)}
        assert answers[0].json()["error"] == "unauthorized"
    assert svc.driver.hangups == []
    assert (await svc.client.get(f"/v1/calls/{first}", headers=first_token)).json()["id"] == first
    assert (await svc.client.get(f"/v1/calls/{second}", headers=second_token)).json()["id"] == second


async def test_extend_is_refused_on_a_capped_call(svc: Harness) -> None:
    call_id, token = await svc.answered_capped()
    response = await svc.client.post(f"/v1/calls/{call_id}/extend", headers={**token, **payment(30_000, channel="c")})
    assert (response.status_code, response.json()["error"]) == (409, "call_not_active")
    assert svc.gate.auths.keys() == {"pay_1"}


async def test_times_are_utc_with_z(svc: Harness) -> None:
    call_id, token = await svc.answered_capped()
    svc.clock.advance(1.5)
    body = (await svc.client.post(f"/v1/calls/{call_id}/hangup", headers=token)).json()
    assert body["created_at"] == "2026-12-02T12:00:00.000000Z"
    assert body["ended_at"] == "2026-12-02T12:00:01.500000Z"
    assert body["billsec"] == 2
