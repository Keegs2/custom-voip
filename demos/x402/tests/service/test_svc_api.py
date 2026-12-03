"""Routes that are not the call lifecycle: information, top-ups, the admin
side, the timeline, the agent proxy, the page, and the security rules."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
from svc_harness import ADMIN, CAPPED_120, OPEN_FIRST, Builder, Harness
from svc_fakes import ADMIN_TOKEN, NUMBER, OTHER_PAYER, PAYER, FakeClock, FakeGate, ScriptedDriver, payment

from x402demo.contracts import CallDriver, CallListener, CaptureFailed, EventSink, PaymentGate
from x402demo.events import scrub


def test_fakes_and_service_parts_satisfy_the_protocols(tmp_path: Path) -> None:
    clock = FakeClock()
    assert isinstance(FakeGate(clock), PaymentGate)
    assert isinstance(ScriptedDriver(None, None, None, clock), CallDriver)  # type: ignore[arg-type]


async def test_service_implements_sink_and_listener(svc: Harness) -> None:
    assert isinstance(svc.rt.timeline, EventSink)
    assert isinstance(svc.rt.calls, CallListener)


def test_importing_main_reads_no_environment() -> None:
    import x402demo.main as main

    assert callable(main.create)
    assert not hasattr(main, "app")


# -- information ------------------------------------------------------------------
async def test_health_reports_both_parts(svc: Harness) -> None:
    body = (await svc.client.get("/health")).json()
    assert body["ok"] is True
    assert body["gate"]["schemes"] == ["exact", "upto", "batch-settlement"]
    assert body["driver"] == {"ok": True, "driver": "simulated", "detail": "scripted"}
    svc.gate.unavailable = True
    assert (await svc.client.get("/health")).json()["ok"] is False


async def test_info(svc: Harness) -> None:
    response = await svc.client.get("/v1/info")
    body = response.json()
    assert response.headers["cache-control"] == "no-store"
    assert body["network"] == "eip155:84532"
    assert body["pay_to"] == "0x" + "11" * 20
    assert body["facilitator_url"] == "https://facilitator.invalid"
    assert body["driver"] == "simulated"
    assert body["limits"]["max_call_seconds"] == 600
    assert body["limits"]["open_initial_seconds"] == 30
    assert body["limits"]["open_extend_seconds"] == 30
    assert body["limits"]["open_max_lead_seconds"] == 60
    assert body["limits"]["open_grace_seconds"] == 3
    assert body["limits"]["open_min_deposit_usd"] == "1.000000"
    assert body["topup_amounts"][1] == {"amount_atomic": "5000000", "amount_usd": "5.000000"}
    assert body["rates"]["increment_seconds"] == 6
    assert body["rates"]["rates"][0]["rate_per_minute_usd"] == "0.060000"
    assert ADMIN_TOKEN not in response.text


async def test_quote_matches_what_the_call_asks_for(svc: Harness) -> None:
    capped = (await svc.client.get("/v1/quote", params={"to": NUMBER, "mode": "capped", "max_seconds": 120})).json()
    assert capped["scheme"] == "upto"
    assert capped["amount_atomic"] == str(CAPPED_120) and capped["amount_usd"] == "0.130000"
    assert capped["max_timeout_seconds"] == 30 + 120 + 180
    assert capped["rating"]["increments"] == 20
    assert capped["rating"]["connect_fee_atomic"] == "10000"
    assert capped["rating"]["per_increment_atomic"] == "6000"

    opened = (await svc.client.get("/v1/quote", params={"to": NUMBER, "mode": "open"})).json()
    assert opened["scheme"] == "batch-settlement"
    assert opened["amount_atomic"] == str(OPEN_FIRST)
    assert opened["min_deposit_atomic"] == "1000000"
    assert opened["max_timeout_seconds"] == 30 + 120

    challenge = await svc.client.post("/v1/calls", json={"to": NUMBER, "mode": "capped", "max_seconds": 120})
    assert challenge.json()["accepts"][0]["amount"] == capped["amount_atomic"]
    # A "+" left unescaped in the query string still finds the number.
    assert (await svc.client.get(f"/v1/quote?to={NUMBER}&mode=open")).json()["to"] == NUMBER


@pytest.mark.parametrize(
    ("params", "status", "code"),
    [
        ({"to": NUMBER}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "weekly"}, 400, "invalid_request"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": "long"}, 400, "invalid_request"),
        ({"to": "12", "mode": "open"}, 422, "invalid_number"),
        ({"to": "+19005550100", "mode": "open"}, 422, "premium"),
        ({"to": "+442071234567", "mode": "open"}, 422, "not_rateable"),
        ({"to": NUMBER, "mode": "capped"}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 5}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "capped", "max_seconds": 601}, 422, "invalid_max_seconds"),
        ({"to": NUMBER, "mode": "open", "max_seconds": 60}, 422, "invalid_max_seconds"),
    ],
)
async def test_quote_errors(svc: Harness, params: dict, status: int, code: str) -> None:
    response = await svc.client.get("/v1/quote", params=params)
    assert (response.status_code, response.json()["error"]) == (status, code)
    assert isinstance(response.json()["message"], str)


# -- top-ups ----------------------------------------------------------------------
async def test_topup_challenge_then_credit(svc: Harness) -> None:
    challenge = await svc.client.post("/v1/topup", json={"amount_usd": "5"})
    assert challenge.status_code == 402
    required = json.loads(base64.b64decode(challenge.headers["PAYMENT-REQUIRED"]))
    assert required["accepts"][0]["scheme"] == "exact"
    assert required["accepts"][0]["amount"] == "5000000"
    assert required["accepts"][0]["resource"] == "http://service.test/v1/topup"
    assert challenge.json() == required

    paid = await svc.client.post("/v1/topup", json={"amount_usd": "5"}, headers=payment(5_000_000))
    assert paid.status_code == 200
    assert paid.headers["PAYMENT-RESPONSE"] == "settled-pay_1"
    assert paid.json() == {
        "account": PAYER,
        "credited_atomic": "5000000",
        "credited_usd": "5.000000",
        "balance_atomic": "5000000",
        "balance_usd": "5.000000",
        "settlement": {"transaction": "0xtxpay_1", "network": "eip155:84532"},
    }
    again = await svc.client.post("/v1/topup", json={"amount_usd": 1}, headers=payment(1_000_000))
    assert again.json()["balance_usd"] == "6.000000"

    account = (await svc.client.get(f"/v1/accounts/{PAYER.upper().replace('X', 'x')}")).json()
    assert account["account"] == PAYER and account["balance_atomic"] == "6000000"
    assert [e["amount_usd"] for e in account["entries"]] == ["1.000000", "5.000000"]
    assert account["entries"][0]["kind"] == "topup" and account["entries"][0]["transaction"] == "0xtxpay_2"
    assert account["entries"][0]["at"].endswith("Z")
    assert (await svc.kinds()).count("topup_credited") == 2


async def test_topup_is_idempotent_on_the_transaction_hash(svc: Harness) -> None:
    svc.gate.fixed_transaction = "0xsame"
    for _ in range(2):
        response = await svc.client.post("/v1/topup", json={"amount_usd": "1"}, headers=payment(1_000_000))
        assert response.status_code == 200
        assert response.json()["balance_atomic"] == "1000000"
    account = (await svc.client.get(f"/v1/accounts/{PAYER}")).json()
    assert len(account["entries"]) == 1
    assert (await svc.kinds()).count("topup_credited") == 1


@pytest.mark.parametrize("amount", ["2", "5.5", "0", "-5", "five", "", 7])
async def test_topup_of_an_unlisted_amount_is_never_challenged(svc: Harness, amount: object) -> None:
    response = await svc.client.post("/v1/topup", json={"amount_usd": amount}, headers=payment(5_000_000))
    assert (response.status_code, response.json()["error"]) == (422, "invalid_amount")
    assert svc.gate.auths == {}


@pytest.mark.parametrize("body", [{}, {"amount_usd": 5.0}, {"amount_usd": "5", "to": "x"}, {"amount_usd": None}, [5]])
async def test_topup_malformed_body(svc: Harness, body: object) -> None:
    response = await svc.client.post("/v1/topup", json=body, headers=payment(5_000_000))
    assert (response.status_code, response.json()["error"]) == (400, "invalid_request")


async def test_topup_payment_problems(svc: Harness) -> None:
    under = await svc.client.post("/v1/topup", json={"amount_usd": "5"}, headers=payment(1_000_000))
    assert under.status_code == 402 and under.json()["error"] == "payment refused"

    svc.gate.capture_failures.append(CaptureFailed("the transfer reverted"))
    failed = await svc.client.post("/v1/topup", json={"amount_usd": "5"}, headers=payment(5_000_000))
    assert (failed.status_code, failed.json()["error"]) == (502, "payment_failed")
    assert "reverted" not in failed.text
    assert svc.gate.released == ["pay_1"]

    svc.gate.unavailable = True
    down = await svc.client.post("/v1/topup", json={"amount_usd": "5"}, headers=payment(5_000_000))
    assert (down.status_code, down.json()["error"]) == (503, "payment_unavailable")
    assert down.headers["Retry-After"] == "5"
    assert (await svc.client.get(f"/v1/accounts/{PAYER}")).json()["balance_atomic"] == "0"


async def test_account_lookup(svc: Harness) -> None:
    unknown = await svc.client.get(f"/v1/accounts/{OTHER_PAYER}")
    assert unknown.json() == {"account": OTHER_PAYER, "balance_atomic": "0", "balance_usd": "0.000000", "entries": []}
    bad = await svc.client.get("/v1/accounts/0x1234")
    assert (bad.status_code, bad.json()["error"]) == (422, "invalid_address")


# -- admin ------------------------------------------------------------------------
ADMIN_ROUTES = [
    ("GET", "/v1/admin/events"),
    ("POST", "/v1/admin/events"),
    ("GET", "/v1/admin/calls"),
    ("GET", "/v1/admin/calls/call_00000000000000000000"),
    ("GET", "/v1/admin/channels"),
    ("GET", "/v1/admin/billing-runs"),
    ("POST", "/v1/admin/billing-runs"),
    ("GET", "/v1/admin/summary"),
    ("GET", "/v1/admin/agent/status"),
    ("POST", "/v1/admin/agent/run"),
]


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-wrong-token-wrong"},
        {"Authorization": f"Bearer {ADMIN_TOKEN}x"},
        {"Authorization": f"Bearer {ADMIN_TOKEN[:-1]}"},
        {"Authorization": f"Basic {ADMIN_TOKEN}"},
        {"Authorization": "Bearer "},
    ],
)
async def test_admin_routes_need_the_admin_token(svc: Harness, method: str, path: str, headers: dict) -> None:
    response = await svc.client.request(method, path, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
    assert ADMIN_TOKEN not in response.text
    assert svc.gate.billing_skips == []


async def test_a_control_token_is_not_an_admin_token(svc: Harness) -> None:
    _, token = await svc.answered_capped()
    assert (await svc.client.get("/v1/admin/calls", headers=token)).status_code == 401


async def test_admin_lists_and_summary(svc: Harness) -> None:
    await svc.client.post("/v1/topup", json={"amount_usd": "5"}, headers=payment(5_000_000))
    first, first_token = await svc.answered_capped()
    svc.clock.advance(42)
    await svc.client.post(f"/v1/calls/{first}/hangup", headers=first_token)
    await svc.settled(first, "settled")
    second, _ = await svc.answered_open()

    calls = (await svc.client.get("/v1/admin/calls", headers=ADMIN)).json()["calls"]
    assert [c["id"] for c in calls] == [second, first]
    assert (await svc.client.get("/v1/admin/calls?limit=1&offset=1", headers=ADMIN)).json()["calls"][0]["id"] == first
    missing = await svc.client.get("/v1/admin/calls/call_00000000000000000000", headers=ADMIN)
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    assert (await svc.client.get("/v1/admin/calls?limit=500", headers=ADMIN)).status_code == 400

    channels = (await svc.client.get("/v1/admin/channels", headers=ADMIN)).json()
    assert channels == [
        {
            "channel_id": "chan-1",
            "payer": PAYER,
            "deposit_atomic": "1000000",
            "deposit_usd": "1.000000",
            "charged_atomic": "40000",
            "charged_usd": "0.040000",
            "claimed_atomic": "0",
            "claimed_usd": "0.000000",
            "unclaimed_atomic": "40000",
            "unclaimed_usd": "0.040000",
            "remaining_atomic": "960000",
            "remaining_usd": "0.960000",
            "closed": False,
            "active_call_id": second,
        }
    ]
    summary = (await svc.client.get("/v1/admin/summary", headers=ADMIN)).json()
    assert summary["schemes"]["exact"] == {"count": 1, "amount_atomic": "5000000", "amount_usd": "5.000000"}
    assert summary["schemes"]["upto"] == {"count": 1, "amount_atomic": "52000", "amount_usd": "0.052000"}
    assert summary["schemes"]["batch-settlement"]["count"] == 0
    assert summary["calls"] == {"ringing": 0, "active": 1, "ended": 1}
    assert summary["unclaimed_atomic"] == "40000"
    assert summary["last_billing_run"] is None


async def test_no_response_carries_a_token_or_its_hash(svc: Harness) -> None:
    placed = await svc.place_capped()
    token = placed.json()["control_token"]
    call_id = placed.json()["call"]["id"]
    token_hash = (await svc.call_row(call_id))["token_hash"]
    assert len(token) >= 43 and token_hash != token
    texts = [
        (await svc.client.get(f"/v1/calls/{call_id}", headers={"Authorization": f"Bearer {token}"})).text,
        (await svc.client.get("/v1/admin/calls", headers=ADMIN)).text,
        (await svc.client.get(f"/v1/admin/calls/{call_id}", headers=ADMIN)).text,
        (await svc.client.get("/v1/admin/events?limit=500", headers=ADMIN)).text,
    ]
    for text in texts:
        assert token not in text and token_hash not in text and ADMIN_TOKEN not in text
    await svc.driver.end(call_id, "no_answer", "switch")
    await svc.settled(call_id, "not_required")


# -- the timeline -------------------------------------------------------------------
async def test_timeline_pages_oldest_first(svc: Harness) -> None:
    for n in range(5):
        svc.rt.timeline.emit("facilitator", "payment_verified", f"Payment {n} verified.", payer=PAYER, data={"n": n})
    page = (await svc.client.get("/v1/admin/events?limit=2", headers=ADMIN)).json()
    assert [e["id"] for e in page["events"]] == [1, 2] and page["last_id"] == 2
    first = page["events"][0]
    assert first == {
        "id": 1,
        "at": first["at"],
        "actor": "facilitator",
        "kind": "payment_verified",
        "summary": "Payment 0 verified.",
        "call_id": None,
        "payer": PAYER,
        "data": {"n": 0},
    }
    assert first["at"].endswith("Z")
    rest = (await svc.client.get("/v1/admin/events?after=2", headers=ADMIN)).json()
    assert [e["id"] for e in rest["events"]] == [3, 4, 5] and rest["last_id"] == 5
    empty = (await svc.client.get("/v1/admin/events?after=5", headers=ADMIN)).json()
    assert empty == {"events": [], "last_id": 5}
    for query in ("limit=501", "limit=0", "after=-1", "after=x"):
        assert (await svc.client.get(f"/v1/admin/events?{query}", headers=ADMIN)).status_code == 400


async def test_agent_events_are_forced_to_the_agent_actor(svc: Harness) -> None:
    body = {
        "kind": "agent_signed",
        "summary": "The agent signed a payment.",
        "call_id": "call_0123456789abcdef0123",
        "payer": PAYER.upper().replace("X", "x"),
        "data": {"scheme": "upto", "actor": "service"},
    }
    created = await svc.client.post("/v1/admin/events", json=body, headers=ADMIN)
    assert created.status_code == 201
    event = created.json()
    assert event["actor"] == "agent" and event["kind"] == "agent_signed" and event["payer"] == PAYER
    assert (await svc.client.get("/v1/admin/events", headers=ADMIN)).json()["events"] == [event]

    for patch, status, code in [
        ({"kind": "payment_settled"}, 422, "invalid_kind"),
        ({"call_id": "call_1; DROP"}, 422, "invalid_call_id"),
        ({"payer": "someone"}, 422, "invalid_payer"),
        ({"summary": ""}, 400, "invalid_request"),
        ({"actor": "chain"}, 400, "invalid_request"),
        ({"data": "text"}, 400, "invalid_request"),
    ]:
        refused = await svc.client.post("/v1/admin/events", json={**body, **patch}, headers=ADMIN)
        assert (refused.status_code, refused.json()["error"]) == (status, code)


def test_events_never_store_a_credential_or_a_whole_signature() -> None:
    signature = "0x" + "ab" * 65
    clean = scrub(
        {
            "payload": {"signature": signature, "authorization": {"from": PAYER}, "nested": [{"voucherSignature": signature}]},
            "private_key": "0x" + "11" * 32,
            "control_token": "abc",
            "esl_password": "ClueCon",
            "amount": "5000000",
        }
    )
    assert clean == {
        "payload": {"signature": signature[:10], "authorization": "[redacted]", "nested": [{"voucherSignature": signature[:10]}]},
        "private_key": "[redacted]",
        "control_token": "[redacted]",
        "esl_password": "[redacted]",
        "amount": "5000000",
    }


async def test_emit_never_raises_and_bounds_what_it_keeps(svc: Harness) -> None:
    svc.rt.timeline.emit("nobody", "odd", "Odd.", data={"when": svc.clock.now(), "blob": "x" * 20_000})  # type: ignore[arg-type]
    svc.rt.timeline.emit("service", "odd", "Odd.", data={"loop": object()})
    events = (await svc.client.get("/v1/admin/events", headers=ADMIN)).json()["events"]
    assert events[0]["actor"] == "service" and events[0]["data"] == {"truncated": True}
    assert events[1]["data"]["loop"].startswith("<object")


# -- the agent proxy ----------------------------------------------------------------
async def test_agent_proxy_forwards_with_the_admin_token(build: Builder) -> None:
    seen: list[httpx.Request] = []

    def agent(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/agent/run":
            return httpx.Response(202, json={"run_id": "run_1"})
        return httpx.Response(409, json={"error": "busy", "message": "The agent is busy."})

    svc = await build(agent_transport=httpx.MockTransport(agent))
    run = await svc.client.post(
        "/v1/admin/agent/run?trace=1", json={"scenario": "topup", "params": {"amount_usd": "5"}}, headers=ADMIN
    )
    assert (run.status_code, run.json()) == (202, {"run_id": "run_1"})
    request = seen[0]
    assert str(request.url) == "http://agent.test:8403/agent/run?trace=1"
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Bearer {ADMIN_TOKEN}"
    assert json.loads(request.content) == {"scenario": "topup", "params": {"amount_usd": "5"}}
    assert "cookie" not in request.headers

    busy = await svc.client.get("/v1/admin/agent/runs/run_1", headers=ADMIN)
    assert (busy.status_code, busy.json()["error"]) == (409, "busy")
    assert seen[1].url.path == "/agent/runs/run_1"

    for path in ("/v1/admin/agent/", "/v1/admin/agent/%2e%2e/health", "/v1/admin/agent/runs//x"):
        refused = await svc.client.get(path, headers=ADMIN)
        assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    assert len(seen) == 2


async def test_agent_proxy_when_the_agent_is_down(build: Builder) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    svc = await build(agent_transport=httpx.MockTransport(down))
    response = await svc.client.get("/v1/admin/agent/status", headers=ADMIN)
    assert (response.status_code, response.json()["error"]) == (502, "agent_unreachable")
    assert ADMIN_TOKEN not in response.text


# -- limits, unknown routes, the page -------------------------------------------------
async def test_request_bodies_are_limited(svc: Harness) -> None:
    big = json.dumps({"amount_usd": "5", "pad": "x" * 70_000})
    declared = await svc.client.post("/v1/topup", content=big, headers={"content-type": "application/json"})
    assert (declared.status_code, declared.json()["error"]) == (413, "payload_too_large")

    async def chunks():
        for _ in range(8):
            yield b"x" * 10_000

    streamed = await svc.client.post("/v1/topup", content=chunks(), headers={"content-type": "application/json"})
    assert (streamed.status_code, streamed.json()["error"]) == (413, "payload_too_large")
    assert svc.gate.auths == {}


async def test_unknown_routes_answer_in_the_error_shape(svc: Harness) -> None:
    missing = await svc.client.get("/v1/nothing")
    assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
    wrong = await svc.client.delete("/v1/info")
    assert (wrong.status_code, wrong.json()["error"]) == (405, "method_not_allowed")
    assert (await svc.client.get("/openapi.json")).status_code == 404
    assert (await svc.client.get("/")).status_code == 404


async def test_page_is_served_with_index_fallback(build: Builder, tmp_path: Path) -> None:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html>demo</html>")
    (web / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside")
    svc = await build(web_dir=web)

    assert (await svc.client.get("/")).text == "<html>demo</html>"
    assert (await svc.client.get("/assets/app.js")).text == "console.log(1)"
    assert (await svc.client.get("/calls/anything")).text == "<html>demo</html>"
    assert (await svc.client.get("/%2e%2e/secret.txt")).text == "<html>demo</html>"
    assert (await svc.client.get("/health")).json()["ok"] is True
    api = await svc.client.get("/v1/nothing")
    assert (api.status_code, api.json()["error"]) == (404, "not_found")
