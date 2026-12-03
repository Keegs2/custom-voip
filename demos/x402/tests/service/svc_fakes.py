"""Test doubles of the service tests: a clock the tests move, a payment gate
with channel arithmetic, and a call driver the tests script."""
from __future__ import annotations

import asyncio
import base64
import heapq
import itertools
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Collection, Mapping

from x402demo.contracts import (
    Authorization,
    BillingRun,
    CallEnded,
    CallListener,
    CallRequest,
    CaptureFailed,
    Challenge,
    ChannelBusy,
    ChannelClaim,
    ChannelClosed,
    ChannelState,
    DestinationRejected,
    EventSink,
    GateUnavailable,
    OriginateFailed,
    PaymentRequired,
    Price,
    Settlement,
    SimOptions,
)
from x402demo.settings import BASE_SEPOLIA, Settings

ADMIN_TOKEN = "admin-token-for-the-service-tests"
PAYER = "0x" + "ab" * 20
OTHER_PAYER = "0x" + "cd" * 20
NUMBER = "+16175550123"


def make_settings(data_dir: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        network=BASE_SEPOLIA,
        facilitator_url="https://facilitator.invalid",
        pay_to="0x" + "11" * 20,
        receiver_authorizer_key=None,
        rpc_url="https://rpc.invalid",
        public_url="http://service.test",
        topup_amounts=(1_000_000, 5_000_000, 10_000_000),
        billing_run_seconds=0,
        data_dir=data_dir,
        admin_token=ADMIN_TOKEN,
        agent_url="http://agent.test:8403",
        web_dir=None,
        rates_file=None,
        call_driver="simulated",
        max_call_seconds=600,
        ring_timeout_seconds=30,
        max_concurrent_calls=2,
        open_initial_seconds=30,
        open_extend_seconds=30,
        open_max_lead_seconds=60,
        open_grace_seconds=3,
        open_min_deposit=1_000_000,
        esl_host="",
        esl_port=8021,
        esl_password="",
        esl_sbc_proxy="",
        esl_caller_id="",
        esl_customer_id=None,
        allowed_destinations=(),
    )
    values.update(overrides)
    return Settings(**values)


class _Timer:
    def __init__(self, callback: Callable[[], None]):
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeClock:
    """Time moves only when a test says so."""

    def __init__(self) -> None:
        self._now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        self._timers: list[tuple[datetime, int, _Timer]] = []
        self._sequence = itertools.count()

    def now(self) -> datetime:
        return self._now

    def call_later(self, delay: float, callback: Callable[[], None]) -> _Timer:
        timer = _Timer(callback)
        heapq.heappush(self._timers, (self._now + timedelta(seconds=delay), next(self._sequence), timer))
        return timer

    def advance(self, seconds: float) -> None:
        target = self._now + timedelta(seconds=seconds)
        while self._timers and self._timers[0][0] <= target:
            when, _, timer = heapq.heappop(self._timers)
            self._now = max(self._now, when)
            if not timer.cancelled:
                timer.callback()
        self._now = target


def payment(amount: int, *, payer: str = PAYER, channel: str | None = None, nonce: str | None = None) -> dict[str, str]:
    """The request header a buyer of the fake gate sends."""
    body = {"payer": payer, "amount": amount, "channel": channel, "nonce": nonce or next(_NONCES)}
    return {"PAYMENT-SIGNATURE": json.dumps(body)}


_NONCES = (f"nonce-{n}" for n in itertools.count(1))


class FakeGate:
    """A PaymentGate that keeps real books: one capture per payment, channel
    totals, credits never below what was claimed."""

    def __init__(self, clock: FakeClock):
        self._clock = clock
        self._ids = itertools.count(1)
        self.auths: dict[str, Authorization] = {}
        self.settlements: dict[str, Settlement] = {}
        self.released: list[str] = []
        self.channels: dict[str, ChannelState] = {}
        self.seen_nonces: set[str] = set()
        self.capture_calls: list[tuple[str, int]] = []
        self.credit_calls: list[tuple[str, int]] = []
        self.billing_skips: list[set[str]] = []
        self.capture_failures: list[Exception] = []
        self.credit_failures: list[Exception] = []
        self.unavailable = False
        self.authorize_hold: asyncio.Event | None = None
        self.capture_hold: asyncio.Event | None = None
        self.after_authorize: Callable[[Authorization], Awaitable[None]] | None = None
        self.fixed_transaction: str | None = None
        self.upto_validity_seconds = 600
        self.billing_error: str | None = None

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def health(self) -> dict[str, Any]:
        return {
            "ok": not self.unavailable,
            "facilitator": "https://facilitator.invalid",
            "network": BASE_SEPOLIA,
            "schemes": ["exact", "upto", "batch-settlement"],
            "detail": "fake",
        }

    def challenge(self, price: Price, *, error: str | None = None) -> Challenge:
        body = {
            "x402Version": 2,
            "error": error,
            "accepts": [
                {
                    "scheme": price.scheme,
                    "network": BASE_SEPOLIA,
                    "amount": str(price.amount),
                    "resource": price.resource,
                    "description": price.description,
                    "maxTimeoutSeconds": price.max_timeout_seconds,
                    "minDeposit": None if price.min_deposit is None else str(price.min_deposit),
                }
            ],
        }
        encoded = base64.b64encode(json.dumps(body).encode()).decode()
        return Challenge(headers={"PAYMENT-REQUIRED": encoded}, body=body)

    async def authorize(self, headers: Mapping[str, str], price: Price) -> Authorization:
        if self.unavailable:
            raise GateUnavailable("down")
        raw = headers.get("payment-signature")
        if not raw:
            raise PaymentRequired(self.challenge(price), "no payment")
        body = json.loads(raw)
        if body["amount"] != price.amount or body["nonce"] in self.seen_nonces:
            raise PaymentRequired(self.challenge(price, error="payment refused"), "payment refused")
        self.seen_nonces.add(body["nonce"])
        if self.authorize_hold is not None:
            await self.authorize_hold.wait()
        channel = body["channel"] if price.scheme == "batch-settlement" else None
        auth = Authorization(
            payment_id=f"pay_{next(self._ids)}",
            scheme=price.scheme,
            payer=body["payer"],
            authorized=price.amount,
            valid_until=(
                self._clock.now() + timedelta(seconds=self.upto_validity_seconds) if price.scheme == "upto" else None
            ),
            channel_id=channel,
            wire={"min_deposit": price.min_deposit},
        )
        self.auths[auth.payment_id] = auth
        if self.after_authorize is not None:
            await self.after_authorize(auth)
        return auth

    async def capture(self, payment_id: str, amount: int) -> Settlement:
        self.capture_calls.append((payment_id, amount))
        if payment_id in self.settlements:
            return self.settlements[payment_id]
        if self.capture_hold is not None:
            await self.capture_hold.wait()
        if self.capture_failures:
            raise self.capture_failures.pop(0)
        auth = self.auths.get(payment_id)
        if auth is None or payment_id in self.released:
            raise CaptureFailed("unknown or released payment")
        if auth.scheme == "upto":
            if not 0 <= amount <= auth.authorized:
                raise CaptureFailed("amount above the authorization")
            if auth.valid_until is not None and self._clock.now() >= auth.valid_until:
                raise CaptureFailed("authorization expired")
        elif amount != auth.authorized:
            raise CaptureFailed("amount differs from the authorization")
        channel = None
        if auth.scheme == "batch-settlement":
            assert auth.channel_id is not None
            known = self.channels.get(auth.channel_id) or ChannelState(
                auth.channel_id, auth.payer, auth.wire["min_deposit"] or 1_000_000, 0, 0, 0, self._clock.now()
            )
            if known.closed or known.charged + amount > known.deposit:
                raise CaptureFailed("the channel cannot cover this block")
            channel = replace(known, charged=known.charged + amount, voucher_cap=known.charged + amount)
            self.channels[auth.channel_id] = channel
        on_chain = auth.scheme != "batch-settlement" and amount > 0
        settlement = Settlement(
            payment_id=payment_id,
            scheme=auth.scheme,
            payer=auth.payer,
            amount=amount,
            transaction=(self.fixed_transaction or f"0xtx{payment_id}") if on_chain else None,
            network=BASE_SEPOLIA,
            response_headers={"PAYMENT-RESPONSE": f"settled-{payment_id}"},
            channel=channel,
        )
        self.settlements[payment_id] = settlement
        return settlement

    async def release(self, payment_id: str) -> None:
        if payment_id not in self.settlements:
            self.released.append(payment_id)

    async def channel_state(self, channel_id: str) -> ChannelState | None:
        return self.channels.get(channel_id)

    async def list_channels(self) -> list[ChannelState]:
        return list(self.channels.values())

    async def credit_channel(self, channel_id: str, amount: int, *, reason: str) -> ChannelState:
        self.credit_calls.append((channel_id, amount))
        if self.credit_failures:
            raise self.credit_failures.pop(0)
        channel = self.channels[channel_id]
        if amount <= 0 or channel.charged - amount < channel.claimed:
            raise CaptureFailed("credit below the claimed total")
        self.channels[channel_id] = replace(channel, charged=channel.charged - amount)
        return self.channels[channel_id]

    async def run_billing(self, *, skip_channels: Collection[str] = ()) -> BillingRun:
        self.billing_skips.append(set(skip_channels))
        if self.billing_error is not None:
            return BillingRun([], 0, None, None, sorted(skip_channels), error=self.billing_error)
        claims: list[ChannelClaim] = []
        skipped: list[str] = []
        for channel in list(self.channels.values()):
            if channel.channel_id in skip_channels or channel.unclaimed <= 0:
                skipped.append(channel.channel_id)
                continue
            claims.append(ChannelClaim(channel.channel_id, channel.payer, channel.unclaimed, channel.charged))
            self.channels[channel.channel_id] = replace(channel, claimed=channel.charged)
        total = sum(c.amount for c in claims)
        run = len(self.billing_skips)
        return BillingRun(
            claims, total, f"0xclaim{run}" if claims else None, f"0xsettle{run}" if claims else None, skipped
        )

    async def close_channel(
        self, headers: Mapping[str, str], resource: str, *, busy_channels: Collection[str]
    ) -> ChannelClosed:
        raw = headers.get("payment-signature")
        if not raw:
            raise PaymentRequired(self.challenge(Price("batch-settlement", 0, resource, "Close the channel.", 60)), "no request")
        channel_id = json.loads(raw)["channel"]
        if channel_id in busy_channels:
            raise ChannelBusy(channel_id)
        channel = self.channels[channel_id]
        closed = replace(channel, claimed=channel.charged, closed=True)
        self.channels[channel_id] = closed
        return ChannelClosed(closed, channel.deposit - channel.charged, "0xclose", {"PAYMENT-RESPONSE": "closed"})


_E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")


class ScriptedDriver:
    """A CallDriver whose calls ring until the test answers or ends them."""

    name = "simulated"

    def __init__(self, settings: Settings, events: EventSink, listener: CallListener, clock: FakeClock):
        self._listener = listener
        self._clock = clock
        self.requests: dict[str, CallRequest] = {}
        self._live: dict[str, dict[str, Any]] = {}
        self.hangups: list[tuple[str, str]] = []
        self.fail_originate = False
        self.silent_hangup = False
        self.extra_billsec = 0

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        for call_id in list(self._live):
            await self.end(call_id, "failed", "switch")

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "driver": self.name, "detail": "scripted"}

    def validate_destination(self, to: str, sim: SimOptions | None) -> str:
        if not _E164.match(to):
            raise DestinationRejected("invalid_number", "The number is not a valid E.164 number.")
        if to.startswith("+1900"):
            raise DestinationRejected("premium", "Premium numbers cannot be called.")
        return to

    async def originate(self, request: CallRequest) -> None:
        if self.fail_originate:
            raise OriginateFailed("no route")
        self.requests[request.call_id] = request
        self._live[request.call_id] = {"started_at": self._clock.now(), "answered_at": None}

    @property
    def last_call_id(self) -> str:
        return list(self.requests)[-1]

    def is_live(self, call_id: str) -> bool:
        return call_id in self._live

    async def answer(self, call_id: str) -> None:
        self._live[call_id]["answered_at"] = self._clock.now()
        await self._listener.on_answer(call_id, self._clock.now())

    async def end(self, call_id: str, cause: str, by: str) -> None:
        facts = self._live.pop(call_id)
        now = self._clock.now()
        answered_at = facts["answered_at"]
        billsec = 0
        if answered_at is not None:
            billsec = -(-(now - answered_at) // timedelta(seconds=1)) + self.extra_billsec
        await self._listener.on_end(
            CallEnded(
                call_id=call_id,
                answered=answered_at is not None,
                started_at=facts["started_at"],
                answered_at=answered_at,
                ended_at=now,
                billsec=billsec,
                hangup_cause=cause,
                hangup_by=by,  # type: ignore[arg-type]
                switch_uuid="uuid-" + call_id,
            )
        )

    async def hangup(self, call_id: str, cause: str) -> None:
        self.hangups.append((call_id, cause))
        if call_id in self._live and not self.silent_hangup:
            await self.end(call_id, cause, "caller" if cause == "caller_hangup" else "service")
