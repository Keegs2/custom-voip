"""The call state machine and how each mode is paid (contract C4).

Rules this module keeps:

* Every state change of one call happens under that call's lock, and is
  written to the store before the service acts on it.
* The driver's ``on_answer`` / ``on_end`` only note the fact and hand over to
  a task, so the driver never waits on the store or the payment gate.
* The driver is never called while a call lock is held: a driver may deliver
  ``on_end`` from inside ``hangup``.
* Everything that moves a channel's charged total (a block, a credit) holds
  that channel's lock, and records the total it started from. A step cut
  short by a crash is then decided on restart from the channel itself.
* Lock order: billing lock, channel lock, call lock.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Coroutine, Mapping, TypeVar

from .clock import Clock, TimerHandle, from_wire, sleep, to_wire, wait_event
from .contracts import (
    Authorization,
    CallDriver,
    CallEnded,
    CallRequest,
    CaptureFailed,
    DestinationRejected,
    EventSink,
    OriginateFailed,
    PaymentGate,
    Price,
    Settlement,
    SimOptions,
)
from .errors import ApiError, Reply, authorize, unavailable
from .rating import NotRateable, Rate, RateTable
from .security import new_control_token
from .settings import Settings, atomic_to_usd
from .store import Row, Store, insert, update
from .views import call_view, money

log = logging.getLogger("x402demo.calls")
T = TypeVar("T")

CAPTURE_TRIES = 3
CAPTURE_BACKOFF_SECONDS = (1.0, 3.0)
ANSWER_SLACK_SECONDS = 5
HANGUP_WAIT_SECONDS = 5.0
EXTEND_TIMEOUT_SECONDS = 120
MIN_CAPPED_SECONDS = 6
ERROR_LIMIT = 300


@dataclass(frozen=True)
class CallPlan:
    """A validated request to place a call, and its price."""

    to: str
    mode: str
    max_seconds: int | None
    sim: SimOptions | None
    rate: Rate
    price: Price
    seconds: int        # talk time the price pays for


@dataclass
class LiveCall:
    """A call that has not been fully settled yet. Memory only."""

    call_id: str
    mode: str
    channel_id: str | None
    max_seconds: int | None
    created_at: datetime
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    decided: asyncio.Event = field(default_factory=asyncio.Event)    # answer recorded, or ended
    end_seen: asyncio.Event = field(default_factory=asyncio.Event)   # the driver reported the end
    recorded: asyncio.Event = field(default_factory=asyncio.Event)   # the end is in the store
    settled: asyncio.Event = field(default_factory=asyncio.Event)    # paid, credited or released
    answered_at: datetime | None = None
    ended: CallEnded | None = None
    paid_through: datetime | None = None
    timer: TimerHandle | None = None


@dataclass(frozen=True)
class BlockResult:
    status: str                         # ok | ended | too_early | failed
    settlement: Settlement | None = None


def _short(text: str) -> str:
    return text[:ERROR_LIMIT]


def _whole_seconds_up(delta: timedelta) -> int:
    if delta <= timedelta(0):
        return 0
    return delta.days * 86400 + delta.seconds + (1 if delta.microseconds else 0)


def _rate_of(row: Row) -> Rate:
    return Rate(
        row["rate_prefix"], row["rate_label"], row["rate_per_minute"], row["connect_fee"], row["increment_seconds"]
    )


class CallManager:
    """Places calls, follows them and settles them. The driver's ``CallListener``."""

    def __init__(
        self,
        settings: Settings,
        store: Store,
        gate: PaymentGate,
        events: EventSink,
        clock: Clock,
        rates: RateTable,
        billing_lock: asyncio.Lock,
    ):
        self._settings = settings
        self._store = store
        self._gate = gate
        self._events = events
        self._clock = clock
        self._rates = rates
        self._billing_lock = billing_lock
        self._live: dict[str, LiveCall] = {}
        self._channel_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self.driver: CallDriver

    def bind(self, driver: CallDriver) -> None:
        self.driver = driver

    # -- planning and pricing -------------------------------------------------
    def plan(self, to: str, mode: str, max_seconds: int | None, sim: SimOptions | None) -> CallPlan:
        s = self._settings
        try:
            number = self.driver.validate_destination(to, sim)
        except DestinationRejected as e:
            raise ApiError(422, e.code, e.message) from None
        try:
            rate = self._rates.match(number)
        except NotRateable:
            raise ApiError(422, "not_rateable", "There is no rate for this destination.") from None
        resource = f"{s.public_url}/v1/calls"
        if mode == "capped":
            if max_seconds is None or not MIN_CAPPED_SECONDS <= max_seconds <= s.max_call_seconds:
                raise ApiError(
                    422,
                    "invalid_max_seconds",
                    f"A capped call needs max_seconds between {MIN_CAPPED_SECONDS} and {s.max_call_seconds}.",
                )
            seconds = rate.round_up(max_seconds)
            price = Price(
                scheme="upto",
                amount=rate.capped_ceiling(max_seconds),
                resource=resource,
                description=f"A phone call to {number} of up to {max_seconds} seconds. Only the time used is charged.",
                max_timeout_seconds=s.ring_timeout_seconds + max_seconds + 180,
            )
        else:
            if max_seconds is not None:
                raise ApiError(422, "invalid_max_seconds", "An open-ended call does not take max_seconds.")
            seconds = s.open_initial_seconds
            price = Price(
                scheme="batch-settlement",
                amount=rate.connect_fee + rate.block(seconds),
                resource=resource,
                description=f"A phone call to {number}: the connection and the first {seconds} seconds.",
                max_timeout_seconds=s.ring_timeout_seconds + 120,
                min_deposit=s.open_min_deposit,
            )
        return CallPlan(number, mode, max_seconds, sim, rate, price, seconds)

    def quote(self, plan: CallPlan) -> dict[str, Any]:
        rate, price = plan.rate, plan.price
        increments = plan.seconds // rate.increment_seconds
        body: dict[str, Any] = {
            "to": plan.to,
            "mode": plan.mode,
            "scheme": price.scheme,
            "max_seconds": plan.max_seconds,
            "seconds": plan.seconds,
            **money("amount", price.amount),
            "max_timeout_seconds": price.max_timeout_seconds,
            "rating": {
                **rate.view(),
                "increment_seconds": rate.increment_seconds,
                "increments": increments,
                **money("connect_fee", rate.connect_fee),
                **money("per_increment", rate.per_increment),
                **money("time", increments * rate.per_increment),
            },
        }
        if price.min_deposit is not None:
            body.update(money("min_deposit", price.min_deposit))
        return body

    def live_calls(self) -> int:
        return sum(1 for live in self._live.values() if live.ended is None)

    def ensure_capacity(self) -> None:
        if self.live_calls() >= self._settings.max_concurrent_calls:
            raise unavailable("at_capacity", "All lines are busy. Try again in a moment.")

    # -- placing a call ---------------------------------------------------------
    async def start_call(self, plan: CallPlan, auth: Authorization) -> Reply:
        """Place the call an Authorization pays for."""
        refusal: ApiError | None = None
        if plan.mode == "open" and auth.channel_id is None:
            refusal = ApiError(502, "payment_failed", "The payment named no payment channel. Nothing was charged.")
        elif self.live_calls() >= self._settings.max_concurrent_calls:
            refusal = unavailable("at_capacity", "All lines are busy. Nothing was charged. Try again in a moment.")
        if refusal is not None:
            await self._release(auth.payment_id)
            raise refusal

        # No await between the capacity check above and taking the line here.
        call_id = "call_" + secrets.token_hex(10)
        token, token_hash = new_control_token()
        now = self._clock.now()
        live = LiveCall(call_id, plan.mode, auth.channel_id, plan.max_seconds, now)
        self._live[call_id] = live

        rows = (
            insert(
                "calls",
                {
                    "id": call_id,
                    "mode": plan.mode,
                    "state": "ringing",
                    "to_number": plan.to,
                    "driver": self.driver.name,
                    "payer": auth.payer,
                    "scheme": plan.price.scheme,
                    "channel_id": auth.channel_id,
                    "payment_id": auth.payment_id,
                    "valid_until": to_wire(auth.valid_until) if auth.valid_until else None,
                    "token_hash": token_hash,
                    "created_at": to_wire(now),
                    "max_seconds": plan.max_seconds,
                    "authorized": auth.authorized,
                    "rate_prefix": plan.rate.prefix,
                    "rate_label": plan.rate.label,
                    "rate_per_minute": plan.rate.rate_per_minute,
                    "connect_fee": plan.rate.connect_fee,
                    "increment_seconds": plan.rate.increment_seconds,
                },
            ),
            insert(
                "payments",
                {
                    "payment_id": auth.payment_id,
                    "purpose": "call",
                    "call_id": call_id,
                    "payer": auth.payer,
                    "amount": auth.authorized,
                    "state": "authorized",
                    "created_at": to_wire(now),
                },
            ),
        )
        try:
            if plan.mode == "open":
                # A billing run in progress has already chosen the channels it
                # claims. The call becomes visible to the next run only, so no
                # run ever claims a channel that has a live call.
                async with self._billing_lock:
                    await self._store.write(*rows)
            else:
                await self._store.write(*rows)
        except BaseException:
            del self._live[call_id]
            await self._release(auth.payment_id)
            raise

        limit = f"up to {plan.max_seconds} seconds" if plan.mode == "capped" else "open-ended"
        self._events.emit(
            "service",
            "call_ringing",
            f"Calling {plan.to} ({limit}).",
            call_id=call_id,
            payer=auth.payer,
            data={"to": plan.to, "mode": plan.mode, "max_seconds": plan.max_seconds, "driver": self.driver.name},
        )
        request = CallRequest(
            call_id,
            plan.to,
            self._settings.ring_timeout_seconds,
            plan.sim,
            max_seconds=plan.max_seconds if plan.mode == "capped" else None,
        )
        try:
            await self.driver.originate(request)
        except Exception as e:
            if not isinstance(e, OriginateFailed):
                log.exception("the driver failed to place %s", call_id)
            await self.on_end(self._synthetic_end(call_id, now, None, "failed"))
            await live.settled.wait()
            raise ApiError(502, "call_failed", "The call could not be placed. Nothing was charged.") from None

        if plan.mode == "capped":
            return Reply(202, {"call": call_view(await self._row(call_id)), "control_token": token})
        # The task outlives a caller that gives up waiting: the call is then
        # still answered, charged or released by the rules.
        outcome = await asyncio.shield(self._spawn(self._open_setup(live, auth, token)))
        if isinstance(outcome, ApiError):
            raise outcome
        return outcome

    async def _open_setup(self, live: LiveCall, auth: Authorization, token: str) -> Reply | ApiError:
        """Wait for the answer of an open call and commit its first block."""
        wait = self._settings.ring_timeout_seconds + ANSWER_SLACK_SECONDS
        if not await wait_event(self._clock, live.decided, wait):
            await self._hang_up(live, "no_answer")
        if live.ended is None:
            result = await self._capture_block(live, auth.payment_id, auth.authorized, initial=True)
            if result.status == "ok":
                headers = dict(result.settlement.response_headers) if result.settlement else {}
                body = {"call": call_view(await self._row(live.call_id)), "control_token": token}
                return Reply(201, body, headers)
            if result.status == "failed":
                await self._hang_up(live, "failed")
                await live.settled.wait()
                return ApiError(
                    502, "payment_failed", "The payment could not be taken, so the call was ended. Nothing was charged."
                )
        await live.settled.wait()
        row = await self._row(live.call_id)
        return ApiError(
            409,
            "call_not_answered",
            "The call was not answered. Nothing was charged.",
            extra={"hangup_cause": row["hangup_cause"]},
        )

    # -- paying for talk time on an open call ----------------------------------------
    async def extend(self, call_id: str, headers: Mapping[str, str]) -> Reply:
        live = self._live.get(call_id)
        self._require_extendable(live)
        assert live is not None
        row = await self._row(call_id)
        seconds = self._settings.open_extend_seconds
        price = Price(
            scheme="batch-settlement",
            amount=_rate_of(row).block(seconds),
            resource=f"{self._settings.public_url}/v1/calls/{call_id}/extend",
            description=f"{seconds} more seconds on the call to {row['to_number']}.",
            max_timeout_seconds=EXTEND_TIMEOUT_SECONDS,
        )
        auth = await authorize(self._gate, headers, price)
        if auth.channel_id != live.channel_id or auth.payer != row["payer"]:
            await self._release(auth.payment_id)
            raise ApiError(409, "wrong_channel", "Pay for more time from the channel that opened this call.")
        result = await asyncio.shield(
            self._spawn(self._capture_block(live, auth.payment_id, auth.authorized, initial=False))
        )
        if result.status == "ended":
            raise self._not_active()
        if result.status == "too_early":
            raise self._too_early_error()
        if result.status == "failed":
            raise ApiError(502, "payment_failed", "The payment could not be taken. No time was added.")
        row = await self._row(call_id)
        self._events.emit(
            "service",
            "call_extended",
            f"{seconds} more seconds paid for; the call is paid through {row['paid_through']}.",
            call_id=call_id,
            payer=row["payer"],
            data={"seconds": seconds, "paid_through": row["paid_through"], **money("amount", auth.authorized)},
        )
        headers_out = dict(result.settlement.response_headers) if result.settlement else {}
        return Reply(200, {"call": call_view(row)}, headers_out)

    @staticmethod
    def _not_active() -> ApiError:
        return ApiError(409, "call_not_active", "The call is not in progress, so no time can be added.")

    def _too_early_error(self) -> ApiError:
        lead = self._settings.open_max_lead_seconds
        return ApiError(409, "too_early", f"The call is already paid more than {lead} seconds ahead.")

    def _too_early(self, live: LiveCall) -> bool:
        assert live.paid_through is not None
        lead = timedelta(seconds=self._settings.open_max_lead_seconds)
        return live.paid_through - self._clock.now() > lead

    def _require_extendable(self, live: LiveCall | None) -> None:
        if live is None or live.mode != "open" or live.ended is not None or live.paid_through is None:
            raise self._not_active()
        if self._too_early(live):
            raise self._too_early_error()

    async def _capture_block(self, live: LiveCall, payment_id: str, amount: int, *, initial: bool) -> BlockResult:
        """Commit one paid block of an open call to its channel."""
        assert live.channel_id is not None
        async with self._channel_lock(live.channel_id), live.lock:
            if live.ended is not None or (not initial and live.paid_through is None):
                if not initial:
                    await self._release(payment_id)
                # The first block's payment row is released when the call settles.
                return BlockResult("ended")
            if not initial and self._too_early(live):
                await self._release(payment_id)
                return BlockResult("too_early")

            row = await self._row(live.call_id)
            before = await self._channel_charged(live.channel_id)
            if initial:
                intent = update("payments", "payment_id", payment_id, {"state": "capturing", "charged_before": before})
            else:
                intent = insert(
                    "payments",
                    {
                        "payment_id": payment_id,
                        "purpose": "call",
                        "call_id": live.call_id,
                        "payer": row["payer"],
                        "amount": amount,
                        "state": "capturing",
                        "charged_before": before,
                        "created_at": to_wire(self._clock.now()),
                    },
                )
            await self._store.write(intent)

            settlement: Settlement | None = None
            reason = ""
            try:
                settlement = await self._gate.capture(payment_id, amount)
                landed = True
            except CaptureFailed as e:
                landed, reason = False, e.reason
            except Exception:
                log.exception("the payment gate failed while charging a block of %s", live.call_id)
                reason = "The payment gate failed unexpectedly."
                # Nothing else moves this channel while its lock is held, so
                # the channel itself says whether the charge landed.
                landed = await self._channel_charged(live.channel_id) >= before + amount

            if not landed:
                failed = [update("payments", "payment_id", payment_id, {"state": "released"})]
                if initial:
                    failed.append(update("calls", "id", live.call_id, {"settlement_error": _short(reason)}))
                await self._store.write(*failed)
                await self._release(payment_id)
                return BlockResult("failed")

            if initial:
                assert live.answered_at is not None
                paid_through = live.answered_at + timedelta(seconds=self._settings.open_initial_seconds)
            else:
                assert live.paid_through is not None
                paid_through = live.paid_through + timedelta(seconds=self._settings.open_extend_seconds)
            await self._store.write(
                update("payments", "payment_id", payment_id, {"state": "captured"}),
                (
                    "UPDATE calls SET charged = charged + ?, authorized = authorized + ?, paid_through = ? WHERE id = ?",
                    (amount, 0 if initial else amount, to_wire(paid_through), live.call_id),
                ),
            )
            live.paid_through = paid_through
            if live.ended is None:
                self._arm_watchdog(live)
            return BlockResult("ok", settlement)

    # -- timers -----------------------------------------------------------------
    def _arm(self, live: LiveCall, deadline: datetime, cause: str) -> None:
        if live.timer is not None:
            live.timer.cancel()
        delay = max((deadline - self._clock.now()).total_seconds(), 0.0)
        live.timer = self._clock.call_later(delay, lambda: self._spawn(self._deadline(live, deadline, cause)))

    def _arm_watchdog(self, live: LiveCall) -> None:
        assert live.paid_through is not None
        grace = timedelta(seconds=self._settings.open_grace_seconds)
        self._arm(live, live.paid_through + grace, "payment_lapsed")

    async def _deadline(self, live: LiveCall, deadline: datetime, cause: str) -> None:
        # Taking the lock lets a block that is being charged right now finish
        # first: a payer who paid in time is not cut off.
        async with live.lock:
            if live.ended is not None:
                return
            if cause == "payment_lapsed":
                assert live.paid_through is not None
                deadline = live.paid_through + timedelta(seconds=self._settings.open_grace_seconds)
            if self._clock.now() < deadline:
                self._arm(live, deadline, cause)
                return
        await self._hang_up(live, cause)

    # -- ending a call ------------------------------------------------------------
    async def hangup(self, call_id: str) -> Row:
        """The payer ends the call. Returns once the end is recorded."""
        live = self._live.get(call_id)
        if live is not None:
            await asyncio.shield(self._spawn(self._caller_hangup(live)))
        return await self._row(call_id)

    async def _caller_hangup(self, live: LiveCall) -> None:
        await self._hang_up(live, "caller_hangup")
        await live.recorded.wait()

    async def _hang_up(self, live: LiveCall, cause: str) -> None:
        if live.ended is not None:
            return
        try:
            await self.driver.hangup(live.call_id, cause)
        except Exception:
            log.exception("the driver could not hang up %s", live.call_id)
        if not await wait_event(self._clock, live.end_seen, HANGUP_WAIT_SECONDS):
            # A call the driver never reports as ended would keep its line and
            # its money in limbo, so the service closes the record itself.
            log.warning("no end reported for %s after hang-up; closing the record", live.call_id)
            await self.on_end(self._synthetic_end(live.call_id, live.created_at, live.answered_at, cause))

    def _synthetic_end(
        self, call_id: str, started_at: datetime, answered_at: datetime | None, cause: str
    ) -> CallEnded:
        now = self._clock.now()
        return CallEnded(
            call_id=call_id,
            answered=answered_at is not None,
            started_at=started_at,
            answered_at=answered_at,
            ended_at=now,
            billsec=_whole_seconds_up(now - answered_at) if answered_at else 0,
            hangup_cause=cause,
            hangup_by="caller" if cause == "caller_hangup" else "service",
            detail={"recorded_by": "service"},
        )

    # -- CallListener -------------------------------------------------------------
    async def on_answer(self, call_id: str, answered_at: datetime) -> None:
        live = self._live.get(call_id)
        if live is None or live.ended is not None or live.answered_at is not None:
            return
        live.answered_at = answered_at
        self._spawn(self._record_answer(live))

    async def on_end(self, ended: CallEnded) -> None:
        live = self._live.get(ended.call_id)
        if live is None or live.ended is not None:
            return
        live.ended = ended
        if live.timer is not None:
            live.timer.cancel()
        live.end_seen.set()
        live.decided.set()
        self._spawn(self._finalize(live))

    async def _record_answer(self, live: LiveCall) -> None:
        async with live.lock:
            if live.ended is None:
                assert live.answered_at is not None
                answered_at = to_wire(live.answered_at)
                await self._store.write(
                    update("calls", "id", live.call_id, {"state": "active", "answered_at": answered_at})
                )
                self._events.emit(
                    "switch", "call_answered", "The call was answered.", call_id=live.call_id,
                    data={"answered_at": answered_at},
                )
                if live.mode == "capped" and live.ended is None:
                    assert live.max_seconds is not None
                    self._arm(live, live.answered_at + timedelta(seconds=live.max_seconds), "max_duration")
            live.decided.set()

    async def _finalize(self, live: LiveCall) -> None:
        assert live.ended is not None
        try:
            async with live.lock:
                await self._record_end(live.call_id, live.ended)
            live.recorded.set()
            await self._settle(live.call_id)
        finally:
            live.recorded.set()
            live.settled.set()
            self._live.pop(live.call_id, None)

    async def _record_end(self, call_id: str, ended: CallEnded) -> None:
        """Write the call detail record and rate it."""
        row = await self._row(call_id)
        answered = ended.answered and ended.answered_at is not None
        billsec = max(int(ended.billsec), 0) if answered else 0
        rate = _rate_of(row)
        # A capped call is never billed past what was authorized, even when the
        # switch reports a second more than the limit.
        billable = min(billsec, row["max_seconds"]) if row["mode"] == "capped" else billsec
        rated, increments = rate.rate_call(answered=answered, billsec=billable)
        await self._store.write(
            update(
                "calls",
                "id",
                call_id,
                {
                    "state": "ended",
                    "answered_at": to_wire(ended.answered_at) if answered and ended.answered_at else None,
                    "ended_at": to_wire(ended.ended_at),
                    "billsec": billsec,
                    "hangup_cause": ended.hangup_cause,
                    "hangup_by": ended.hangup_by,
                    "rated": rated,
                    "increments": increments,
                    "settlement_status": "pending" if row["mode"] == "capped" and rated > 0 else "none",
                },
            )
        )
        self._events.emit(
            "switch",
            "call_ended",
            f"The call ended after {billsec} seconds ({ended.hangup_cause})." if answered
            else f"The call ended without an answer ({ended.hangup_cause}).",
            call_id=call_id,
            payer=row["payer"],
            data={
                "answered": answered,
                "billsec": billsec,
                "hangup_cause": ended.hangup_cause,
                "hangup_by": ended.hangup_by,
                "switch_uuid": ended.switch_uuid,
                "detail": ended.detail,
            },
        )
        if answered:
            summary = (
                f"Call record rated: {billable} seconds is {increments} increments of {rate.increment_seconds} seconds, "
                f"plus the connection fee, ${atomic_to_usd(rated)}."
            )
        else:
            summary = "Call record rated: not answered, so it costs nothing."
        self._events.emit(
            "service",
            "cdr_rated",
            summary,
            call_id=call_id,
            payer=row["payer"],
            data={
                "billsec": billsec,
                "increments": increments,
                "increment_seconds": rate.increment_seconds,
                **money("connect_fee", rate.connect_fee),
                **money("per_increment", rate.per_increment),
                **money("rated", rated),
            },
        )

    # -- settling: the rated record is the bill -------------------------------------------
    async def _settle(self, call_id: str) -> None:
        row = await self._row(call_id)
        if row["mode"] == "capped":
            await self._settle_capped(row)
        else:
            await self._settle_open(row)

    async def _settle_capped(self, row: Row) -> None:
        call_id, payment_id, rated = row["id"], row["payment_id"], row["rated"]
        if rated == 0:
            await self._store.write(
                update("calls", "id", call_id, {"settlement_status": "not_required"}),
                update("payments", "payment_id", payment_id, {"state": "released"}),
            )
            await self._release(payment_id)
            return

        await self._store.write(update("payments", "payment_id", payment_id, {"state": "capturing"}))
        valid_until = from_wire(row["valid_until"]) if row["valid_until"] else None
        settlement: Settlement | None = None
        error = ""
        for attempt in range(CAPTURE_TRIES):
            if valid_until is not None and self._clock.now() >= valid_until:
                error = "The payment authorization expired before the call could be charged."
                break
            try:
                settlement = await self._gate.capture(payment_id, rated)
                break
            except CaptureFailed as e:
                error = e.reason
                if not e.retryable:
                    break
            except Exception:
                log.exception("the payment gate failed while capturing %s", call_id)
                error = "The payment gate failed unexpectedly."
                break
            if attempt + 1 < CAPTURE_TRIES:
                await sleep(self._clock, CAPTURE_BACKOFF_SECONDS[attempt])

        if settlement is None:
            await self._store.write(
                update("calls", "id", call_id, {"settlement_status": "failed", "settlement_error": _short(error)}),
                update("payments", "payment_id", payment_id, {"state": "released"}),
            )
            await self._release(payment_id)
            return
        await self._store.write(
            update(
                "calls",
                "id",
                call_id,
                {
                    "charged": settlement.amount,
                    "settlement_status": "settled",
                    "settlement_transaction": settlement.transaction,
                    "settled_at": to_wire(self._clock.now()),
                },
            ),
            update("payments", "payment_id", payment_id, {"state": "captured"}),
        )

    async def _settle_open(self, row: Row) -> None:
        call_id, channel_id = row["id"], row["channel_id"]
        async with self._channel_lock(channel_id):
            charged, authorized = row["charged"], row["authorized"]
            unresolved = await self._store.query(
                "SELECT * FROM payments WHERE call_id = ? AND state IN ('authorized', 'capturing')", (call_id,)
            )
            for payment in unresolved:
                # 'capturing' is only ever found after a crash in mid-charge.
                landed = (
                    payment["state"] == "capturing"
                    and await self._channel_charged(channel_id) >= payment["charged_before"] + payment["amount"]
                )
                if landed:
                    charged += payment["amount"]
                    if payment["payment_id"] != row["payment_id"]:
                        authorized += payment["amount"]
                    await self._store.write(
                        update("payments", "payment_id", payment["payment_id"], {"state": "captured"}),
                        update("calls", "id", call_id, {"charged": charged, "authorized": authorized}),
                    )
                else:
                    await self._store.write(
                        update("payments", "payment_id", payment["payment_id"], {"state": "released"})
                    )
                    await self._release(payment["payment_id"])

            rated = row["rated"]
            bill = min(rated, charged)
            if rated > charged > 0:
                log.warning("%s was rated above the blocks paid for; billing what was paid", call_id)
            credit = charged - bill
            error = row["settlement_error"]

            if row["credit_pending"] is not None:
                # A crash interrupted the credit: the channel says whether it landed.
                credit = row["credit_pending"]
                credited = await self._channel_charged(channel_id) <= row["credit_charged_before"] - credit
            elif credit > 0:
                before = await self._channel_charged(channel_id)
                await self._store.write(
                    update("calls", "id", call_id, {"credit_pending": credit, "credit_charged_before": before})
                )
                credited = False
            else:
                credited = True
            if not credited:
                failure = await self._credit(channel_id, credit, call_id)
                if failure is None:
                    credited = True
                else:
                    error = _short(f"The unused time could not be credited back: {failure}")

            if bill > 0:
                status = "pending"
            else:
                status = "failed" if error else "not_required"
            await self._store.write(
                update(
                    "calls",
                    "id",
                    call_id,
                    {
                        "rated": bill,
                        "credited": credit if credited else 0,
                        "credit_pending": None,
                        "credit_charged_before": None,
                        "settlement_status": status,
                        "settlement_error": error,
                    },
                )
            )

    async def _credit(self, channel_id: str, amount: int, call_id: str) -> str | None:
        """Give back the part of the paid blocks the call did not use."""
        reason = f"call {call_id} was rated below the time paid for"
        error = ""
        for attempt in range(CAPTURE_TRIES):
            try:
                await self._gate.credit_channel(channel_id, amount, reason=reason)
                return None
            except CaptureFailed as e:
                error = e.reason
                if not e.retryable:
                    break
            except Exception:
                log.exception("the payment gate failed while crediting %s", call_id)
                return "The payment gate failed unexpectedly."
            if attempt + 1 < CAPTURE_TRIES:
                await sleep(self._clock, CAPTURE_BACKOFF_SECONDS[attempt])
        return error

    # -- restart ----------------------------------------------------------------
    async def recover(self) -> None:
        """Close what a previous process left open: end, rate and settle."""
        open_rows = await self._store.query(
            "SELECT id, created_at, answered_at FROM calls WHERE state IN ('ringing', 'active') ORDER BY created_at"
        )
        for row in open_rows:
            try:
                await self.driver.hangup(row["id"], "service_restart")
            except Exception:
                log.exception("the driver could not hang up %s after a restart", row["id"])
            answered_at = from_wire(row["answered_at"]) if row["answered_at"] else None
            await self._record_end(
                row["id"],
                self._synthetic_end(row["id"], from_wire(row["created_at"]), answered_at, "service_restart"),
            )
        unsettled = await self._store.query(
            "SELECT id FROM calls WHERE state = 'ended' AND (settlement_status = 'none'"
            " OR (mode = 'capped' AND settlement_status = 'pending')) ORDER BY created_at"
        )
        for row in unsettled:
            try:
                await self._settle(row["id"])
            except Exception:
                log.exception("%s could not be settled after a restart", row["id"])

    # -- reads ------------------------------------------------------------------
    async def find(self, call_id: str) -> Row | None:
        return await self._store.one("SELECT * FROM calls WHERE id = ?", (call_id,))

    async def _row(self, call_id: str) -> Row:
        row = await self.find(call_id)
        if row is None:
            raise LookupError(call_id)
        return row

    async def busy_channels(self) -> set[str]:
        """Channels with a call that is live or not yet credited. A billing run
        and a channel close leave them alone."""
        rows = await self._store.query(
            "SELECT DISTINCT channel_id FROM calls"
            " WHERE mode = 'open' AND settlement_status = 'none' AND channel_id IS NOT NULL"
        )
        return {r["channel_id"] for r in rows}

    async def active_by_channel(self) -> dict[str, str]:
        rows = await self._store.query(
            "SELECT channel_id, id FROM calls"
            " WHERE state IN ('ringing', 'active') AND channel_id IS NOT NULL ORDER BY created_at"
        )
        return {r["channel_id"]: r["id"] for r in rows}

    # -- plumbing ---------------------------------------------------------------
    def _channel_lock(self, channel_id: str) -> asyncio.Lock:
        return self._channel_locks.setdefault(channel_id, asyncio.Lock())

    async def _channel_charged(self, channel_id: str) -> int:
        state = await self._gate.channel_state(channel_id)
        return state.charged if state is not None else 0

    async def _release(self, payment_id: str) -> None:
        try:
            await self._gate.release(payment_id)
        except Exception:
            log.exception("a payment could not be released")

    def _spawn(self, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("a call task failed", exc_info=task.exception())

    async def drain(self, timeout: float | None = None) -> None:
        """Wait until no call work is in flight (shutdown, and the tests)."""
        deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
        while self._tasks:
            remaining = None if deadline is None else deadline - asyncio.get_running_loop().time()
            if remaining is not None and remaining <= 0:
                return
            await asyncio.wait(set(self._tasks), timeout=remaining)

    def stop(self) -> None:
        """Drop the timers and whatever work is still in flight. The store has
        every fact needed to finish it on the next start."""
        for live in self._live.values():
            if live.timer is not None:
                live.timer.cancel()
        for task in self._tasks:
            task.cancel()
