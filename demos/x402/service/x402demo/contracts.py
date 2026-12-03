"""Shared contracts of the x402 demo service.

ORCHESTRATOR-OWNED. No team edits this file. If a contract cannot be met as
written, stop and report; do not invent a variant.

Three teams meet here:

* SVC (the FastAPI service) calls ``PaymentGate`` and ``CallDriver`` and
  implements ``EventSink`` and ``CallListener``.
* PAY implements ``PaymentGate`` (``x402demo.payments.build_gate``).
* TEL implements ``CallDriver`` (``x402demo.calls.build_driver``).

Money is always an ``int`` of atomic token units (USDC has 6 decimals, so
1 USD = 1_000_000). Never a float. Times are timezone-aware UTC ``datetime``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Collection, Literal, Mapping, Protocol, runtime_checkable

Scheme = Literal["exact", "upto", "batch-settlement"]
Actor = Literal["service", "agent", "facilitator", "chain", "switch"]

USDC_DECIMALS = 6
ATOMIC_PER_USD = 10**USDC_DECIMALS


# ---------------------------------------------------------------------------
# Events (SVC implements, everyone emits)
# ---------------------------------------------------------------------------
@runtime_checkable
class EventSink(Protocol):
    """One timeline for the whole demo. ``emit`` never raises and never blocks
    on I/O the caller must wait for; it is safe from any coroutine."""

    def emit(
        self,
        actor: Actor,
        kind: str,
        summary: str,
        *,
        call_id: str | None = None,
        payer: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> None: ...


# ---------------------------------------------------------------------------
# Payments (PAY implements, SVC calls)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Price:
    """What one HTTP request costs, or (``upto``) the most it may cost."""

    scheme: Scheme
    amount: int                 # atomic units; for upto this is the ceiling
    resource: str               # absolute URL of the resource being paid for
    description: str            # one plain sentence shown to the payer
    max_timeout_seconds: int    # how long the payer's authorization must stay valid
    min_deposit: int | None = None  # batch-settlement only: channel deposit hint


@dataclass(frozen=True)
class Challenge:
    """A complete HTTP 402 response. SVC returns it unchanged."""

    headers: dict[str, str]     # includes PAYMENT-REQUIRED
    body: dict[str, Any]
    status_code: int = 402


@dataclass(frozen=True)
class ChannelState:
    """A batch-settlement payment channel as the seller sees it."""

    channel_id: str
    payer: str                  # 0x address, lower-case
    deposit: int                # atomic units deposited on-chain, as last known
    charged: int                # cumulative amount committed against vouchers
    claimed: int                # cumulative amount already claimed on-chain
    voucher_cap: int            # highest cumulative amount the payer has signed
    updated_at: datetime
    closed: bool = False

    @property
    def unclaimed(self) -> int:
        return self.charged - self.claimed

    @property
    def remaining(self) -> int:
        return self.deposit - self.charged


@dataclass(frozen=True)
class Authorization:
    """A verified payment that has not been charged yet."""

    payment_id: str             # opaque handle, persisted by PAY, survives restart
    scheme: Scheme
    payer: str                  # 0x address, lower-case
    authorized: int             # atomic units the payer signed for this request
    valid_until: datetime | None    # upto: capture must happen before this
    channel_id: str | None = None   # batch-settlement only
    wire: dict[str, Any] = field(default_factory=dict)  # redacted, for the timeline


@dataclass(frozen=True)
class Settlement:
    """The result of charging an Authorization."""

    payment_id: str
    scheme: Scheme
    payer: str
    amount: int                 # atomic units actually charged
    transaction: str | None     # tx hash; None when nothing went on-chain
    network: str                # CAIP-2
    response_headers: dict[str, str] = field(default_factory=dict)  # PAYMENT-RESPONSE when there is one
    channel: ChannelState | None = None
    deposit_transaction: str | None = None  # batch-settlement: the deposit this request made, if any
    wire: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChannelClaim:
    channel_id: str
    payer: str
    amount: int                 # claimed in this run
    cumulative: int             # channel's claimed total after this run


@dataclass(frozen=True)
class BillingRun:
    """One batch claim + settle across channels."""

    claims: list[ChannelClaim]
    total: int
    claim_transaction: str | None
    settle_transaction: str | None
    skipped: list[str]          # channel ids left out (active call, nothing to claim)
    error: str | None = None


@dataclass(frozen=True)
class ChannelClosed:
    channel: ChannelState
    refunded: int               # atomic units returned to the payer
    transaction: str | None
    response_headers: dict[str, str] = field(default_factory=dict)


class PaymentRequired(Exception):
    """No payment, or one that does not verify. SVC returns ``challenge``."""

    def __init__(self, challenge: Challenge, reason: str):
        super().__init__(reason)
        self.challenge = challenge
        self.reason = reason


class GateUnavailable(Exception):
    """The facilitator or chain could not be reached. SVC answers 503; nothing
    was charged."""


class CaptureFailed(Exception):
    """A capture/credit/billing/close step failed. ``retryable`` says whether
    the same call may be repeated."""

    def __init__(self, reason: str, *, retryable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


class ChannelBusy(Exception):
    """close_channel refused: the channel has an active call."""


@runtime_checkable
class PaymentGate(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def health(self) -> dict[str, Any]:
        """``{"ok": bool, "facilitator": url, "network": caip2, "schemes": [...], "detail": str}``.
        Never raises."""

    def challenge(self, price: Price, *, error: str | None = None) -> Challenge:
        """The 402 for ``price``. Pure; no network."""

    async def authorize(self, headers: Mapping[str, str], price: Price) -> Authorization:
        """Read the payment from the request headers and verify it against
        ``price``. Raises ``PaymentRequired`` (no or bad payment) or
        ``GateUnavailable``. Charges nothing. The payload is persisted so that
        ``capture`` works minutes later and after a restart."""

    async def capture(self, payment_id: str, amount: int) -> Settlement:
        """Charge an Authorization, once.

        * exact: ``amount`` must equal ``authorized``; settles on-chain now.
        * upto: ``0 <= amount <= authorized``; settles on-chain now; ``0``
          settles nothing and returns ``transaction=None``.
        * batch-settlement: ``amount`` must equal ``authorized``; commits the
          charge to the channel off-chain (and performs the on-chain deposit
          when the request carried one).

        A second capture of the same ``payment_id`` returns the first result.
        Raises ``CaptureFailed``."""

    async def release(self, payment_id: str) -> None:
        """Drop an Authorization without charging. Idempotent; never raises
        for an unknown or already-captured id."""

    async def channel_state(self, channel_id: str) -> ChannelState | None: ...
    async def list_channels(self) -> list[ChannelState]: ...

    async def credit_channel(self, channel_id: str, amount: int, *, reason: str) -> ChannelState:
        """Give back ``amount`` of charged-but-unclaimed value on a channel
        (the rated call cost less than the blocks paid for). Lowers ``charged``;
        never below ``claimed``. Raises ``CaptureFailed`` when it cannot."""

    async def run_billing(self, *, skip_channels: Collection[str] = ()) -> BillingRun:
        """Claim every channel's unclaimed amount in one batch and settle it to
        the seller. Channels in ``skip_channels`` are left alone. Never raises;
        a failure is reported in ``BillingRun.error``."""

    async def close_channel(
        self, headers: Mapping[str, str], resource: str, *, busy_channels: Collection[str]
    ) -> ChannelClosed:
        """Handle the payer's cooperative close/refund request: claim what is
        owed, return the unspent deposit to the payer. Raises ``PaymentRequired``
        (no or bad request), ``ChannelBusy``, ``GateUnavailable`` or
        ``CaptureFailed``."""


# ---------------------------------------------------------------------------
# Calls (TEL implements, SVC calls)
# ---------------------------------------------------------------------------
HangupBy = Literal["caller", "callee", "service", "switch"]

#: The only hang-up causes that leave the driver. SVC stores them as given.
HANGUP_CAUSES = (
    "caller_hangup",     # the payer asked to end the call
    "callee_hangup",     # the far end hung up
    "max_duration",      # capped call reached what was paid for
    "payment_lapsed",    # open call ran past its paid-through time
    "no_answer",
    "busy",
    "failed",            # could not be placed or dropped by the network
    "service_restart",
)


@dataclass(frozen=True)
class SimOptions:
    """Simulated driver only. The ESL driver refuses a request that has it."""

    outcome: Literal["answer", "no_answer", "busy", "failed"] = "answer"
    ring_seconds: float = 2.0
    remote_hangup_after: float | None = None    # seconds after answer


@dataclass(frozen=True)
class CallRequest:
    call_id: str                # "call_" + 20 lower-case hex chars; safe in a dial string
    to: str                     # E.164, already passed validate_destination
    ring_timeout_seconds: int
    sim: SimOptions | None = None
    #: Capped calls only: the driver must end the call itself (``max_duration``)
    #: this many seconds after answer, independently of the service's own timer.
    max_seconds: int | None = None


@dataclass(frozen=True)
class CallEnded:
    """The call detail record facts. Rating uses ``answered`` and ``billsec``."""

    call_id: str
    answered: bool
    started_at: datetime
    answered_at: datetime | None
    ended_at: datetime
    billsec: int                # whole seconds of answered time, rounded up; 0 when not answered
    hangup_cause: str           # one of HANGUP_CAUSES
    hangup_by: HangupBy
    switch_uuid: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)    # raw switch facts for the timeline


class DestinationRejected(Exception):
    """``code`` is one of: invalid_number, not_allowed, emergency, premium,
    international, sim_not_supported."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class OriginateFailed(Exception):
    """The attempt could not even be launched. No ``on_end`` follows."""


@runtime_checkable
class CallListener(Protocol):
    """SVC implements. The driver awaits these; they return quickly."""

    async def on_answer(self, call_id: str, answered_at: datetime) -> None: ...
    async def on_end(self, ended: CallEnded) -> None: ...


@runtime_checkable
class CallDriver(Protocol):
    name: str                   # "simulated" | "esl"

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def health(self) -> dict[str, Any]:
        """``{"ok": bool, "driver": name, "detail": str}``. Never raises."""

    def validate_destination(self, to: str, sim: SimOptions | None) -> str:
        """Return the canonical E.164 number or raise ``DestinationRejected``.
        Pure; called before any payment is asked for."""

    async def originate(self, request: CallRequest) -> None:
        """Launch the call and return as soon as it is ringing. Raises
        ``OriginateFailed``. After a normal return the listener gets
        ``on_answer`` at most once and ``on_end`` EXACTLY once, whatever
        happens (no answer, busy, hang-up, driver stop, lost switch)."""

    async def hangup(self, call_id: str, cause: str) -> None:
        """End a call. ``cause`` is one of HANGUP_CAUSES and comes back in
        ``CallEnded.hangup_cause`` when this hang-up is what ended the call.
        Idempotent; unknown or already-ended ids are ignored."""
