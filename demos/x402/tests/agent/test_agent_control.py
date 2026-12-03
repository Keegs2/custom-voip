"""The agent's control API and command line."""
from __future__ import annotations

import asyncio

import httpx
import pytest
from agent_support import Demo
from stub_service import ADMIN_TOKEN

from x402agent.__main__ import _params, _parser, main
from x402agent.app import create_app

AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
TO = "+16175550123"


def control(demo: Demo, **agent_options) -> httpx.AsyncClient:
    app = create_app(demo.agent(**agent_options), ADMIN_TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test")


async def finished(api: httpx.AsyncClient, run_id: str) -> dict:
    for _ in range(400):
        run = (await api.get(f"/agent/runs/{run_id}", headers=AUTH)).json()
        if run["state"] != "running":
            return run
        await asyncio.sleep(0.02)
    raise AssertionError("the run did not finish")


async def test_every_control_route_needs_the_admin_token(demo: Demo):
    async with control(demo) as api:
        assert (await api.get("/agent/health")).json() == {"ok": True}
        for method, path in (("GET", "/agent/status"), ("POST", "/agent/run"), ("GET", "/agent/runs/x")):
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": ADMIN_TOKEN}):
                response = await api.request(method, path, headers=headers, json={})
                assert response.status_code == 401
                assert response.json() == {"error": "unauthorized", "message": "admin token required"}


async def test_status_reports_the_wallet(demo: Demo):
    async with control(demo) as api:
        status = (await api.get("/agent/status", headers=AUTH)).json()
    assert status == {
        "address": demo.buyer.address, "network": "eip155:84532",
        "usdc_balance_atomic": "123000000", "usdc_balance_usd": "123.000000",
        "channel": None, "busy": False, "last_run": None,
    }
    async with control(demo, balance=None, name="offline") as api:
        status = (await api.get("/agent/status", headers=AUTH)).json()
    assert status["usdc_balance_atomic"] is None and status["usdc_balance_usd"] is None


async def test_run_is_started_followed_and_exclusive(demo: Demo):
    async with control(demo) as api:
        started = await api.post("/agent/run", headers=AUTH, json={
            "scenario": "open_call", "params": {"to": TO, "talk_seconds": 0.6}})
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        busy = await api.post("/agent/run", headers=AUTH,
                              json={"scenario": "topup", "params": {"amount_usd": "1"}})
        assert busy.status_code == 409 and busy.json()["error"] == "busy"
        assert (await api.get("/agent/status", headers=AUTH)).json()["busy"] is True

        run = await finished(api, run_id)
        assert run["state"] == "done" and run["error"] is None and run["scenario"] == "open_call"
        assert run["result"]["answered"] is True and run["started_at"] <= run["finished_at"]
        status = (await api.get("/agent/status", headers=AUTH)).json()
        assert status["busy"] is False and status["last_run"]["id"] == run_id
        assert status["channel"]["channel_id"] == run["result"]["call"]["channel_id"]
    kinds = [e["kind"] for e in demo.service.events]
    assert kinds[0] == "agent_run_started" and kinds[-1] == "agent_run_finished"


async def test_failed_run_reports_why(demo: Demo):
    async with control(demo, max_payment=10) as api:
        run_id = (await api.post("/agent/run", headers=AUTH, json={
            "scenario": "topup", "params": {"amount_usd": "1"}})).json()["run_id"]
        run = await finished(api, run_id)
    assert run["state"] == "failed" and run["result"] is None
    assert "above the agent's limit" in run["error"]


@pytest.mark.parametrize("body", [
    {"scenario": "sell_everything", "params": {}},
    {"scenario": "topup", "params": {}},
    {"scenario": "topup", "params": {"amount_usd": "-1"}},
    {"scenario": "capped_call", "params": {"to": "911", "max_seconds": 60, "talk_seconds": 5}},
    {"scenario": "capped_call", "params": {"to": TO, "max_seconds": 1, "talk_seconds": 5}},
    {"scenario": "open_call", "params": {"to": TO, "talk_seconds": 5, "max_seconds": 5}},
    {"scenario": "close_channel", "params": {"force": True}},
])
async def test_bad_run_requests_are_refused(demo: Demo, body: dict):
    async with control(demo) as api:
        response = await api.post("/agent/run", headers=AUTH, json=body)
        assert response.status_code == 422
        assert (await api.get("/agent/runs/run_missing", headers=AUTH)).status_code == 404
    assert demo.service.events == []


def test_command_line_maps_to_the_same_parameters():
    args = _parser().parse_args(["open_call", "--to", TO, "--talk-seconds", "75",
                                 "--stop-paying-after", "1", "--sim-outcome", "answer"])
    assert _params(args) == {"to": TO, "talk_seconds": 75.0, "stop_paying_after": 1,
                             "sim": {"outcome": "answer"}}
    args = _parser().parse_args(["capped_call", "--to", TO, "--max-seconds", "60", "--talk-seconds", "20"])
    assert _params(args) == {"to": TO, "talk_seconds": 20.0, "max_seconds": 60}
    assert _params(_parser().parse_args(["topup", "--amount-usd", "5"])) == {"amount_usd": "5"}
    assert _params(_parser().parse_args(["close_channel"])) == {}


def test_command_line_reports_bad_settings_without_echoing_them(monkeypatch, capsys):
    monkeypatch.setenv("X402_AGENT_PRIVATE_KEY", "not-a-key-but-still-secret")
    monkeypatch.setenv("X402_ADMIN_TOKEN", "x" * 24)
    assert main(["topup", "--amount-usd", "1"]) == 2
    captured = capsys.readouterr()
    assert "X402_AGENT_PRIVATE_KEY" in captured.err
    assert "still-secret" not in captured.err + captured.out
