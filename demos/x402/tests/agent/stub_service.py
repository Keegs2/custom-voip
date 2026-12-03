"""A stand-in for the demo service's HTTP API (CONTRACT.md C3/C4), just
enough of it for the agent: the same routes, status codes and record fields,
the real payment gate behind them, and calls that last fractions of a second.

Calls advance lazily: each request first brings every call up to date
(answer, maximum duration, payment lapse), so no timers are needed.
"""
from __future__ import annotations

import json
import math
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from x402demo.contracts import ChannelBusy, PaymentRequired, Price
from x402demo.payments.gate import X402Gate

ADMIN_TOKEN = "test-admin-token-0123456789abcdef"
BASE = "http://service.test"
CONNECT_FEE = 10_000
PER_UNIT = 15_000           # per rating unit of talk time
UNIT_SECONDS = 0.5
BLOCK_SECONDS = 1.0         # an open call is paid in blocks of this long
BLOCK = int(BLOCK_SECONDS / UNIT_SECONDS) * PER_UNIT
RING_SECONDS = 0.05
GRACE_SECONDS = 0.5
MIN_DEPOSIT = 1_000_000


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(moment: datetime | None) -> str | None:
    return moment.isoformat().replace("+00:00", "Z") if moment else None


def reply(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers or {})


def problem(status: int, code: str) -> httpx.Response:
    return reply(status, {"error": code, "message": code.replace("_", " ")})


class StubService:
    def __init__(self, gate: X402Gate):
        self.gate = gate
        self.calls: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, str] = {}
        self.events: list[dict[str, Any]] = []
        self.topup_price = 1_000_000

    def price(self, scheme: str, amount: int, path: str, timeout: int = 150) -> Price:
        return Price(scheme=scheme, amount=amount, resource=BASE + path, description="A stub call.",
                     max_timeout_seconds=timeout,
                     min_deposit=MIN_DEPOSIT if scheme == "batch-settlement" else None)

    # ------------------------------------------------------------------ calls
    def view(self, call: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": call["id"], "mode": call["mode"], "state": call["state"],
            "channel_id": call.get("channel_id"),
            "answered_at": stamp(call["answered_at"]), "ended_at": stamp(call["ended_at"]),
            "paid_through": stamp(call.get("paid_through")), "hangup_cause": call["hangup_cause"],
            "charged_atomic": str(call["charged"]), "credited_atomic": str(call["credited"]),
            "rated_atomic": None if call["rated"] is None else str(call["rated"]),
            "settlement": {"status": call["settlement"]},
        }

    async def end(self, call: dict[str, Any], cause: str, at: datetime | None = None) -> None:
        if call["state"] == "ended":
            return
        call.update(state="ended", ended_at=at or now(), hangup_cause=cause)
        if call["answered_at"] is None:
            call["rated"] = 0
        else:
            talked = (call["ended_at"] - call["answered_at"]).total_seconds()
            call["rated"] = CONNECT_FEE + math.ceil(max(talked, 0.001) / UNIT_SECONDS) * PER_UNIT
        if call["mode"] == "capped":
            if call["rated"] == 0:
                await self.gate.release(call["payment_id"])
                call["settlement"] = "not_required"
            else:
                call["rated"] = min(call["rated"], call["authorized"])
                call["charged"] = (await self.gate.capture(call["payment_id"], call["rated"])).amount
                call["settlement"] = "settled"
        else:
            call["rated"] = min(call["rated"], call["charged"])
            call["credited"] = call["charged"] - call["rated"]
            await self.gate.credit_channel(call["channel_id"], call["credited"], reason="call rated")
            call["settlement"] = "pending"

    async def advance(self) -> None:
        moment = now()
        for call in self.calls.values():
            if call["state"] == "ringing" and moment >= call["created_at"] + timedelta(seconds=RING_SECONDS):
                if call["outcome"] == "answer":
                    call.update(state="active", answered_at=call["created_at"] + timedelta(seconds=RING_SECONDS))
                else:
                    await self.end(call, call["outcome"])
            if call["state"] != "active":
                continue
            if call["mode"] == "capped":
                limit = call["answered_at"] + timedelta(seconds=call["max_seconds"])
                if moment >= limit:
                    await self.end(call, "max_duration", limit)
            elif moment > call["paid_through"] + timedelta(seconds=GRACE_SECONDS):
                await self.end(call, "payment_lapsed")

    def live_channels(self) -> list[str]:
        return [c["channel_id"] for c in self.calls.values()
                if c["state"] != "ended" and c.get("channel_id")]

    # ----------------------------------------------------------------- routes
    async def handle(self, request: httpx.Request) -> httpx.Response:
        await self.advance()
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        try:
            if path == "/v1/admin/events":
                if request.headers.get("authorization") != f"Bearer {ADMIN_TOKEN}":
                    return problem(401, "unauthorized")
                self.events.append(body)
                return reply(200, {"id": len(self.events)})
            if path == "/v1/topup":
                price = self.price("exact", self.topup_price, path)
                auth = await self.gate.authorize(request.headers, price)
                settlement = await self.gate.capture(auth.payment_id, price.amount)
                return reply(200, {"account": auth.payer, "credited_atomic": str(price.amount),
                                   "settlement": {"transaction": settlement.transaction}},
                             settlement.response_headers)
            if path == "/v1/calls":
                return await self.place(request, body)
            if path == "/v1/channels/close":
                closed = await self.gate.close_channel(
                    request.headers, BASE + path, busy_channels=self.live_channels())
                return reply(200, {"channel_id": closed.channel.channel_id,
                                   "refunded_atomic": str(closed.refunded),
                                   "transaction": closed.transaction}, closed.response_headers)
            _, _, _, call_id, *rest = path.split("/")
            call = self.calls.get(call_id)
            if call is None or request.headers.get("authorization") != f"Bearer {self.tokens[call_id]}":
                return problem(404, "not_found")
            if not rest:
                return reply(200, self.view(call))
            if rest == ["hangup"]:
                await self.end(call, "caller_hangup")
                return reply(200, self.view(call))
            if rest == ["extend"]:
                return await self.extend(request, call)
        except PaymentRequired as e:
            return httpx.Response(402, headers=e.challenge.headers, json=e.challenge.body)
        except ChannelBusy:
            return problem(409, "channel_busy")
        return problem(404, "not_found")

    async def place(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        capped = body["mode"] == "capped"
        outcome = (body.get("sim") or {}).get("outcome", "answer")
        if capped:
            ceiling = CONNECT_FEE + math.ceil(body["max_seconds"] / UNIT_SECONDS) * PER_UNIT
            price = self.price("upto", ceiling, "/v1/calls", timeout=30 + body["max_seconds"] + 180)
        else:
            price = self.price("batch-settlement", CONNECT_FEE + BLOCK, "/v1/calls")
        auth = await self.gate.authorize(request.headers, price)
        call = {
            "id": "call_" + secrets.token_hex(10), "mode": body["mode"], "state": "ringing",
            "created_at": now(), "answered_at": None, "ended_at": None, "hangup_cause": None,
            "outcome": outcome, "max_seconds": body.get("max_seconds"), "payment_id": auth.payment_id,
            "authorized": auth.authorized, "channel_id": auth.channel_id, "charged": 0, "credited": 0,
            "rated": None, "settlement": "none",
        }
        token = secrets.token_hex(16)
        if capped:
            self.calls[call["id"]], self.tokens[call["id"]] = call, token
            return reply(202, {"call": self.view(call), "control_token": token})
        if outcome != "answer":                 # an open call waits for the answer
            await self.gate.release(auth.payment_id)
            return reply(409, {"error": "call_not_answered", "message": "not answered",
                               "hangup_cause": outcome})
        settlement = await self.gate.capture(auth.payment_id, price.amount)
        answered = now()
        call.update(state="active", answered_at=answered, charged=price.amount,
                    paid_through=answered + timedelta(seconds=BLOCK_SECONDS))
        self.calls[call["id"]], self.tokens[call["id"]] = call, token
        return reply(201, {"call": self.view(call), "control_token": token}, settlement.response_headers)

    async def extend(self, request: httpx.Request, call: dict[str, Any]) -> httpx.Response:
        if call["state"] != "active":
            return problem(409, "call_not_active")
        price = self.price("batch-settlement", BLOCK, f"/v1/calls/{call['id']}/extend")
        auth = await self.gate.authorize(request.headers, price)
        settlement = await self.gate.capture(auth.payment_id, price.amount)
        call["charged"] += price.amount
        call["paid_through"] += timedelta(seconds=BLOCK_SECONDS)
        return reply(200, {"call": self.view(call)}, settlement.response_headers)
