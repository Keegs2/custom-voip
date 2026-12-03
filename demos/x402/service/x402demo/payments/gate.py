"""The seller side of x402 for the demo: ``PaymentGate`` on the official SDK.

The SDK's resource server does the protocol work (requirements, header
formats, verification, settlement, the batch-settlement channel hooks). This
module adds what a phone call needs around it:

* verification and settlement are split in time (``authorize`` now,
  ``capture`` after the call), so the signed payload is persisted;
* a capture happens at most once, including across a restart or a lost
  facilitator answer (see ``_capture_onchain``);
* ``credit_channel`` lowers a channel's charged total after a call is rated
  (see the method for why that is sound).

Two properties of the SDK shape the code and are easy to miss:

* The batch-settlement scheme keys its per-request state by the identity of
  the ``PaymentPayload`` object. A channel authorization must be captured
  with the very same object, so those live in memory (``_live``) and do not
  survive a restart; nothing has been charged at that point.
* ``x402ResourceServer.initialize`` and the file channel storage are
  synchronous. Initialisation runs in a thread; storage calls are small local
  file writes and run inline so that each update stays atomic with the hook
  that makes it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Mapping

import httpx
from x402 import x402ResourceServer
from x402.extensions.eip2612_gas_sponsoring import EIP2612_GAS_SPONSORING_KEY
from x402.extensions.eip2612_gas_sponsoring.server import declare_eip2612_gas_sponsoring_extension
from x402.extensions.erc20_approval_gas_sponsoring import ERC20_APPROVAL_GAS_SPONSORING_KEY
from x402.extensions.erc20_approval_gas_sponsoring.server import (
    declare_erc20_approval_gas_sponsoring_extension,
)
from x402.http.constants import (
    PAYMENT_REQUIRED_HEADER,
    PAYMENT_RESPONSE_HEADER,
    PAYMENT_SIGNATURE_HEADER,
)
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.evm.batch_settlement.authorizer_signer import LocalAuthorizerSigner
from x402.mechanisms.evm.batch_settlement.server import (
    BatchClaimError,
    BatchSettlementEvmScheme,
    BatchSettlementEvmSchemeServerConfig,
    Channel,
    ClaimOptions,
    FileChannelStorage,
)
from x402.mechanisms.evm.batch_settlement.types import (
    is_deposit_payload,
    is_refund_payload,
    is_voucher_payload,
)
from x402.mechanisms.evm.batch_settlement.utils import normalize_channel_id
from x402.mechanisms.evm.default_assets import get_default_asset
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.mechanisms.evm.upto import UptoEvmServerScheme
from x402.pending_settlement_store import ERR_SETTLEMENT_PENDING
from x402.schemas import (
    AssetAmount,
    PaymentPayload,
    PaymentRequired,
    PaymentRequirements,
    ResourceConfig,
    ResourceInfo,
    SettleResponse,
    SupportedResponse,
    VerifiedPaymentCancelOptions,
    VerifyResponse,
)
from x402.schemas.errors import PaymentAbortedError, SchemeNotFoundError
from x402.server import FacilitatorClient
from x402.server_base import x402ResourceServerBase

from ..contracts import (
    Authorization,
    BillingRun,
    CaptureFailed,
    Challenge,
    ChannelBusy,
    ChannelClaim,
    ChannelClosed,
    ChannelState,
    EventSink,
    GateUnavailable,
    PaymentRequired as PaymentRequiredError,
    Price,
    Settlement,
)
from ..settings import Settings, atomic_to_usd
from .chain import ChainReader, ChainUnavailable
from .store import DuplicatePayment, PaymentStore

log = logging.getLogger(__name__)

BATCH = "batch-settlement"
SCHEMES = ("exact", "upto", BATCH)

# A capped call is captured after it ends, so the payer's permit must outlive
# the call. The price asks for ring + talk + 180 s; a permit that is more than
# this much shorter than asked for is refused before the call is placed.
_DEADLINE_TOLERANCE_SECONDS = 60
# Never start a settlement this close to the permit's deadline: the
# transaction could be mined after it and revert.
_CAPTURE_SAFETY_SECONDS = 15
_INIT_RETRY_SECONDS = 5.0
_CLOSE_TIMEOUT_SECONDS = 120
_FACILITATOR_5XX = re.compile(r"failed \(5\d\d\)")


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def _usd(amount: int) -> str:
    return f"${atomic_to_usd(amount)}"


def redact(value: Any) -> Any:
    """A copy safe for the timeline: every signature is cut to 10 characters."""
    if isinstance(value, dict):
        return {
            k: (v[:10] + "…" if "signature" in k.lower() and isinstance(v, str) else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _requirement_summary(req: PaymentRequirements) -> dict[str, Any]:
    return {
        "scheme": req.scheme,
        "network": req.network,
        "amount": req.amount,
        "asset": req.asset,
        "payTo": req.pay_to,
        "maxTimeoutSeconds": req.max_timeout_seconds,
    }


def _outcome_unknown(error: Exception) -> bool:
    """True when the facilitator may or may not have acted on the request: a
    transport failure, a timeout, a 5xx, or an answer that could not be read."""
    if isinstance(error, (httpx.HTTPError, OSError, asyncio.TimeoutError)):
        return True
    # The SDK reports a non-200 answer and an unreadable body as ValueError.
    return isinstance(error, ValueError) and (
        bool(_FACILITATOR_5XX.search(str(error))) or "invalid JSON" in str(error)
        or "invalid data" in str(error) or "response body" in str(error)
    )


def _channel_state(channel: Channel) -> ChannelState:
    return ChannelState(
        channel_id=channel.channel_id.lower(),
        payer=channel.channel_config.payer.lower(),
        deposit=int(channel.balance),
        charged=int(channel.charged_cumulative_amount),
        claimed=int(channel.total_claimed),
        voucher_cap=int(channel.signed_max_claimable),
        updated_at=_utc(channel.last_request_timestamp / 1000),
    )


def _state_dict(state: ChannelState) -> dict[str, Any]:
    return {
        "channel_id": state.channel_id, "payer": state.payer, "deposit": state.deposit,
        "charged": state.charged, "claimed": state.claimed, "voucher_cap": state.voucher_cap,
        "updated_at": state.updated_at.timestamp(), "closed": state.closed,
    }


def _state_from_dict(d: dict[str, Any]) -> ChannelState:
    return ChannelState(
        channel_id=d["channel_id"], payer=d["payer"], deposit=d["deposit"], charged=d["charged"],
        claimed=d["claimed"], voucher_cap=d["voucher_cap"], updated_at=_utc(d["updated_at"]),
        closed=d["closed"],
    )


class _SupportedMemo:
    """The facilitator client, remembering its last ``/supported`` answer so
    the gate can read the offered extensions without asking twice."""

    def __init__(self, inner: FacilitatorClient):
        self._inner = inner
        self.supported: SupportedResponse | None = None

    async def verify(self, payload: Any, requirements: Any) -> VerifyResponse:
        return await self._inner.verify(payload, requirements)

    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        return await self._inner.settle(payload, requirements)

    def get_supported(self) -> SupportedResponse:
        self.supported = self._inner.get_supported()
        return self.supported

    async def aclose(self) -> None:
        aclose = getattr(self._inner, "aclose", None)
        if aclose is not None:
            await aclose()


class X402Gate:
    """``PaymentGate`` for Base Sepolia test USDC through one facilitator."""

    def __init__(
        self,
        settings: Settings,
        events: EventSink,
        *,
        facilitator: FacilitatorClient,
        chain: ChainReader,
        clock: Callable[[], float] = time.time,
    ):
        self._settings = settings
        self._events = events
        self._facilitator = _SupportedMemo(facilitator)
        self._chain = chain
        self._now = clock
        self._network = settings.network
        self._asset = get_default_asset(settings.network)["asset"]
        self._dir = Path(settings.data_dir) / "payments"
        self._store: PaymentStore | None = None
        self._storage = FileChannelStorage(str(self._dir / "channels"))

        self._server = x402ResourceServer(self._facilitator)
        self._server.register(self._network, ExactEvmServerScheme())
        self._server.register(self._network, UptoEvmServerScheme())
        self._batch: BatchSettlementEvmScheme | None = None
        if settings.receiver_authorizer_key:
            # The public test facilitator advertises no receiverAuthorizer, so
            # the seller signs claim and refund authorizations with its own key.
            self._batch = BatchSettlementEvmScheme(
                settings.pay_to,
                BatchSettlementEvmSchemeServerConfig(
                    storage=self._storage,
                    receiver_authorizer_signer=LocalAuthorizerSigner(
                        settings.receiver_authorizer_key
                    ),
                ),
            )
            self._server.register(self._network, self._batch)
        self._manager: Any = None

        self._ready = False
        self._detail = "not started"
        self._last_init_attempt = 0.0
        self._init_lock = asyncio.Lock()
        self._channel_lock = asyncio.Lock()
        self._payment_locks: dict[str, asyncio.Lock] = {}
        self._live: dict[str, tuple[PaymentPayload, PaymentRequirements]] = {}
        self._upto_extensions: dict[str, Any] = {}

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        self._store = PaymentStore(self._dir / "payments.sqlite3")
        self._recover_channel_storage()
        for payment_id in self._store.open_batch_authorizations():
            self._store.set_state(
                payment_id, "failed", self._now(),
                error="the service restarted before this channel payment was charged",
                only_from=("authorized", "capturing"),
            )
        try:
            await self._ensure_ready()
        except GateUnavailable as e:
            log.warning("payment gate not ready at start: %s", e)

    async def stop(self) -> None:
        await self._facilitator.aclose()
        if self._store is not None:
            self._store.close()

    def _recover_channel_storage(self) -> None:
        """One process owns the channel files. A lock file or a pending
        reservation found at start belongs to a request that died with the
        previous process and would block its channel."""
        server_dir = self._dir / "channels" / "server"
        if server_dir.exists():
            for stale in server_dir.glob("*.lock"):
                stale.unlink(missing_ok=True)
        for channel in self._storage.list():
            if channel.pending_request is None:
                continue

            def clear(current: Channel | None) -> Channel | None:
                if current is None or current.pending_request is None:
                    return current
                nxt = current.copy()
                nxt.pending_request = None
                return nxt

            self._storage.update_channel(channel.channel_id, clear)

    async def _ensure_ready(self) -> None:
        if self._ready:
            return
        async with self._init_lock:
            if self._ready:
                return
            if self._now() - self._last_init_attempt < _INIT_RETRY_SECONDS:
                raise GateUnavailable(self._detail)
            self._last_init_attempt = self._now()
            try:
                await asyncio.to_thread(self._server.initialize)
            except Exception as e:
                self._detail = f"facilitator not ready: {type(e).__name__}: {str(e)[:200]}"
                raise GateUnavailable(self._detail) from e
            if self._batch is not None and self._kind_supported(BATCH):
                self._manager = self._batch.create_channel_manager(self._facilitator, self._network)
            supported = self._facilitator.supported
            offered = supported.extensions if supported is not None else []
            if EIP2612_GAS_SPONSORING_KEY in offered:
                self._upto_extensions.update(declare_eip2612_gas_sponsoring_extension())
            if ERC20_APPROVAL_GAS_SPONSORING_KEY in offered:
                self._upto_extensions.update(declare_erc20_approval_gas_sponsoring_extension())
            self._ready = True
            self._detail = "ready"

    def _kind_supported(self, scheme: str) -> bool:
        return self._server.get_supported_kind(2, self._network, scheme) is not None

    def _schemes(self) -> list[str]:
        if not self._ready:
            return []
        return [
            s for s in SCHEMES
            if self._kind_supported(s) and (s != BATCH or self._batch is not None)
        ]

    async def health(self) -> dict[str, Any]:
        try:
            await self._ensure_ready()
        except GateUnavailable:
            pass
        schemes = self._schemes()
        detail = self._detail
        if self._ready and BATCH not in schemes:
            detail = (
                "ready; open-ended calls are off (X402_RECEIVER_AUTHORIZER_KEY is not set)"
                if self._batch is None
                else "ready; the facilitator does not offer batch-settlement"
            )
        return {
            "ok": self._ready,
            "facilitator": self._settings.facilitator_url,
            "network": self._network,
            "schemes": schemes,
            "detail": detail,
        }

    # ------------------------------------------------------------ challenges
    def _requirements(self, price: Price) -> list[PaymentRequirements]:
        if not self._ready:
            raise GateUnavailable(self._detail)
        if price.scheme not in SCHEMES:
            raise ValueError(f"unknown scheme {price.scheme!r}")
        if price.amount < 0 or price.max_timeout_seconds <= 0:
            raise ValueError("a price needs a non-negative amount and a positive timeout")
        if price.scheme == BATCH and self._batch is None:
            raise GateUnavailable(
                "batch-settlement is off: X402_RECEIVER_AUTHORIZER_KEY is not set"
            )
        extra = None
        if price.scheme == BATCH and price.min_deposit is not None:
            extra = {"minDeposit": str(price.min_deposit)}
        config = ResourceConfig(
            scheme=price.scheme,
            pay_to=self._settings.pay_to,
            price=AssetAmount(amount=str(price.amount), asset=self._asset),
            network=self._network,
            max_timeout_seconds=price.max_timeout_seconds,
            extra=extra,
        )
        try:
            return self._server.build_payment_requirements(config)
        except SchemeNotFoundError as e:
            raise GateUnavailable(f"the facilitator does not offer {price.scheme}") from e

    def _resource(self, price: Price) -> ResourceInfo:
        return ResourceInfo(
            url=price.resource, description=price.description, mime_type="application/json"
        )

    def _extensions(self, price: Price) -> dict[str, Any] | None:
        # Only upto moves tokens through Permit2; the extensions let the payer
        # grant that allowance with a signature instead of a transaction.
        return dict(self._upto_extensions) if price.scheme == "upto" and self._upto_extensions else None

    @staticmethod
    def _as_challenge(required: PaymentRequired) -> Challenge:
        return Challenge(
            headers={PAYMENT_REQUIRED_HEADER: encode_payment_required_header(required)},
            body=required.model_dump(by_alias=True, exclude_none=True),
        )

    def challenge(self, price: Price, *, error: str | None = None) -> Challenge:
        required = x402ResourceServerBase.create_payment_required_response(
            self._server, self._requirements(price), self._resource(price), error,
            self._extensions(price),
        )
        return self._as_challenge(required)

    async def _refuse(
        self,
        price: Price,
        requirements: list[PaymentRequirements],
        reason: str,
        *,
        payload: PaymentPayload | None = None,
        payer: str | None = None,
    ) -> PaymentRequiredError:
        """The 402 for a payment that was presented and refused. Built through
        the async SDK path with the payload, so the batch-settlement scheme can
        attach its corrective channel state."""
        required = await self._server.create_payment_required_response(
            requirements, self._resource(price), reason, self._extensions(price), None, payload
        )
        self._events.emit(
            "service", "payment_rejected", f"A payment was refused: {reason}.", payer=payer,
            data={
                "reason": reason,
                "requirement": _requirement_summary(requirements[0]),
                "payload": redact(payload.payload) if payload is not None else None,
            },
        )
        return PaymentRequiredError(self._as_challenge(required), reason)

    @staticmethod
    def _mismatch_reason(accepted: PaymentRequirements, wanted: PaymentRequirements) -> str:
        if accepted.scheme != wanted.scheme:
            return "scheme_mismatch"
        if accepted.network != wanted.network:
            return "network_mismatch"
        if accepted.pay_to != wanted.pay_to:
            return "recipient_mismatch"
        if accepted.asset != wanted.asset:
            return "asset_mismatch"
        if accepted.amount != wanted.amount:
            return "amount_mismatch"
        return "requirements_mismatch"

    # -------------------------------------------------------------- authorize
    def _read_payload(self, headers: Mapping[str, str]) -> PaymentPayload | None:
        raw = next(
            (v for k, v in headers.items() if k.upper() == PAYMENT_SIGNATURE_HEADER), None
        )
        if not raw:
            return None
        payload = decode_payment_signature_header(raw)
        if not isinstance(payload, PaymentPayload):
            raise ValueError("x402 version 2 is required")
        return payload

    async def authorize(self, headers: Mapping[str, str], price: Price) -> Authorization:
        await self._ensure_ready()
        if price.amount <= 0:
            raise ValueError("a paid request needs a positive amount")
        requirements = self._requirements(price)
        wanted = requirements[0]

        try:
            payload = self._read_payload(headers)
        except Exception:
            raise await self._refuse(price, requirements, "malformed_payment") from None
        if payload is None:
            challenge = self.challenge(price)
            self._events.emit(
                "service", "challenge_issued",
                f"Asked for payment: {price.scheme}, {_usd(price.amount)}.",
                data={"requirement": _requirement_summary(wanted), "resource": price.resource},
            )
            raise PaymentRequiredError(challenge, "payment_required")

        matched = self._server.find_matching_requirements(requirements, payload)
        if matched is None:
            raise await self._refuse(
                price, requirements, self._mismatch_reason(payload.accepted, wanted)
            )
        if payload.resource is not None and payload.resource.url != price.resource:
            raise await self._refuse(price, requirements, "resource_mismatch")
        declared = PaymentRequired(accepts=requirements, extensions=self._extensions(price))
        if not self._server.validate_extensions(declared, payload).valid:
            raise await self._refuse(price, requirements, "extension_mismatch")

        raw = payload.payload
        valid_until: float | None = None
        channel_id: str | None = None
        try:
            if price.scheme == BATCH:
                if not (is_deposit_payload(raw) or is_voucher_payload(raw)):
                    raise ValueError("not a channel payment")
                channel_id = normalize_channel_id(str(raw["voucher"]["channelId"]))
                replay_key = f"{BATCH}:{secrets.token_hex(16)}"
            elif price.scheme == "upto":
                permit = raw["permit2Authorization"]
                valid_until = float(int(permit["deadline"]))
                replay_key = f"permit2:{str(permit['from']).lower()}:{int(permit['nonce'])}"
            else:
                auth = raw["authorization"]
                replay_key = f"eip3009:{str(auth['from']).lower()}:{str(auth['nonce']).lower()}"
        except (KeyError, TypeError, ValueError):
            raise await self._refuse(price, requirements, "malformed_payment") from None

        store = self._require_store()
        if price.scheme != BATCH and await asyncio.to_thread(store.replay_key_used, replay_key):
            raise await self._refuse(price, requirements, "payment_replayed", payload=payload)
        if valid_until is not None and (
            valid_until < self._now() + price.max_timeout_seconds - _DEADLINE_TOLERANCE_SECONDS
        ):
            raise await self._refuse(price, requirements, "deadline_too_short", payload=payload)

        try:
            result = await self._server.verify_payment(payload, matched)
        except PaymentAbortedError as e:
            raise await self._refuse(price, requirements, e.reason, payload=payload) from None
        except Exception as e:
            if _outcome_unknown(e):
                raise GateUnavailable(f"the facilitator could not verify: {type(e).__name__}") from e
            raise await self._refuse(price, requirements, "verification_failed", payload=payload) from None
        verify = result.verify
        if not verify.is_valid or not verify.payer:
            raise await self._refuse(
                price, requirements, verify.invalid_reason or "invalid_payment", payload=payload,
                payer=(verify.payer or "").lower() or None,
            )

        payer = verify.payer.lower()
        now = self._now()
        payment_id = "pay_" + secrets.token_hex(12)
        wire = {"requirement": _requirement_summary(matched), "payload": redact(raw)}
        record = {
            "payment_id": payment_id, "scheme": price.scheme, "payer": payer,
            "authorized": price.amount, "valid_until": valid_until, "channel_id": channel_id,
            "resource": price.resource, "replay_key": replay_key,
            "payload_json": payload.model_dump_json(by_alias=True, exclude_none=True),
            "requirements_json": matched.model_dump_json(by_alias=True, exclude_none=True),
            "state": "authorized", "created_at": now, "updated_at": now,
        }
        try:
            await asyncio.to_thread(store.insert_authorization, record)
        except DuplicatePayment:
            # Two copies of one authorization raced past the check above.
            raise await self._refuse(price, requirements, "payment_replayed", payload=payload) from None
        except Exception:
            await self._cancel(payload, matched)
            raise
        if price.scheme == BATCH:
            self._live[payment_id] = (payload, matched)

        self._events.emit(
            "facilitator", "payment_verified",
            f"Payment verified: {price.scheme}, {_usd(price.amount)} from {payer}.",
            payer=payer, data={"payment_id": payment_id, "channel_id": channel_id, **wire},
        )
        return Authorization(
            payment_id=payment_id, scheme=price.scheme, payer=payer, authorized=price.amount,
            valid_until=_utc(valid_until) if valid_until is not None else None,
            channel_id=channel_id, wire=wire,
        )

    async def _cancel(self, payload: PaymentPayload, requirements: PaymentRequirements) -> None:
        """Tell the scheme a verified payment will not be settled, so a channel
        reservation is dropped at once instead of expiring."""
        dispatcher = self._server.create_payment_cancellation_dispatcher(payload, requirements)
        await dispatcher.cancel(VerifiedPaymentCancelOptions(reason="handler_failed"))

    def _require_store(self) -> PaymentStore:
        if self._store is None:
            raise GateUnavailable("the payment gate is not started")
        return self._store

    # ---------------------------------------------------------------- capture
    def _payment_lock(self, payment_id: str) -> asyncio.Lock:
        return self._payment_locks.setdefault(payment_id, asyncio.Lock())

    def _settlement(self, record: dict[str, Any], stored: dict[str, Any]) -> Settlement:
        channel = stored.get("channel")
        return Settlement(
            payment_id=record["payment_id"], scheme=record["scheme"], payer=record["payer"],
            amount=stored["amount"], transaction=stored["transaction"], network=self._network,
            response_headers=stored["response_headers"],
            channel=_state_from_dict(channel) if channel else None,
            deposit_transaction=stored.get("deposit_transaction"), wire=stored["wire"],
        )

    async def capture(self, payment_id: str, amount: int) -> Settlement:
        store = self._require_store()
        async with self._payment_lock(payment_id):
            record = await asyncio.to_thread(store.get_authorization, payment_id)
            if record is None:
                raise CaptureFailed("unknown payment")
            state = record["state"]
            if state == "captured":
                return self._settlement(record, json.loads(record["settlement_json"]))
            if state == "released":
                raise CaptureFailed("the payment was released and cannot be charged")
            if state == "failed":
                raise CaptureFailed(record["error"] or "the payment failed")

            authorized = int(record["authorized"])
            if record["scheme"] == "upto":
                if not 0 <= amount <= authorized:
                    raise CaptureFailed(
                        f"an upto capture must be between 0 and {authorized} atomic units"
                    )
            elif amount != authorized:
                raise CaptureFailed(
                    f"a {record['scheme']} capture must be exactly {authorized} atomic units"
                )
            if state == "capturing" and int(record["capture_amount"]) != amount:
                raise CaptureFailed("a capture of a different amount is already in progress")

            if record["scheme"] == BATCH:
                async with self._channel_lock:
                    return await self._capture_channel(record, amount)
            return await self._capture_onchain(record, amount)

    async def _finish(self, record: dict[str, Any], stored: dict[str, Any]) -> Settlement:
        await asyncio.to_thread(
            self._require_store().finish_capture, record["payment_id"], stored, self._now()
        )
        return self._settlement(record, stored)

    async def _capture_onchain(self, record: dict[str, Any], amount: int) -> Settlement:
        """exact and upto: one on-chain transfer, at most once.

        ``capturing`` is written before the facilitator is called. If the
        answer is lost (timeout, crash, restart) the money may or may not have
        moved, and asking again blindly could report a failure for a payment
        that succeeded. So a retry first asks the chain whether the payer's
        single-use nonce is spent. The nonce is also what makes a second
        transfer impossible on-chain, whatever this process does.
        """
        store = self._require_store()
        payment_id = record["payment_id"]
        payload = PaymentPayload.model_validate_json(record["payload_json"])
        requirements = PaymentRequirements.model_validate_json(record["requirements_json"])

        if record["state"] == "authorized" and amount == 0:
            self._events.emit(
                "service", "payment_released",
                "Nothing was owed, so the authorization was dropped unused.",
                payer=record["payer"], data={"payment_id": payment_id},
            )
            return await self._finish(record, {
                "amount": 0, "transaction": None, "response_headers": {},
                "wire": {"settled": False},
            })

        if record["state"] == "capturing":
            try:
                spent = await asyncio.to_thread(self._nonce_spent, payload, requirements)
            except ChainUnavailable as e:
                raise CaptureFailed(
                    "an earlier settlement attempt is unresolved and the chain could not be read",
                    retryable=True,
                ) from e
            if spent:
                self._events.emit(
                    "chain", "payment_settled",
                    f"Settled {_usd(amount)} from {record['payer']} (confirmed on-chain after a lost answer).",
                    payer=record["payer"],
                    data={"payment_id": payment_id, "amount": str(amount), "transaction": None},
                )
                return await self._finish(record, {
                    "amount": amount, "transaction": None, "response_headers": {},
                    "wire": {"settled": True, "recovered": True},
                })

        valid_until = record["valid_until"]
        if valid_until is not None and self._now() > valid_until - _CAPTURE_SAFETY_SECONDS:
            reason = "the payer's authorization expired before it could be settled"
            await asyncio.to_thread(
                store.set_state, payment_id, "failed", self._now(), error=reason,
                only_from=("authorized", "capturing"),
            )
            raise CaptureFailed(reason)

        if record["state"] == "authorized":
            await asyncio.to_thread(store.begin_capture, payment_id, amount, self._now())

        # upto settles the rated amount, not the ceiling the payer signed.
        effective = requirements.model_copy(update={"amount": str(amount)})
        try:
            response = await self._server.settle_payment(payload, effective)
        except Exception as e:
            reason = f"settlement did not complete: {type(e).__name__}: {str(e)[:200]}"
            if not _outcome_unknown(e):
                # A definite refusal before anything was sent: safe to retry
                # without consulting the chain.
                await asyncio.to_thread(
                    store.set_state, payment_id, "authorized", self._now(), error=reason,
                    only_from=("capturing",),
                )
            else:
                await asyncio.to_thread(store.note_error, payment_id, reason, self._now())
            raise CaptureFailed(reason, retryable=True) from e

        if not response.success:
            reason = response.error_reason or "settlement failed"
            if response.transaction or reason == ERR_SETTLEMENT_PENDING:
                # A transaction was broadcast; only the chain knows its fate.
                await asyncio.to_thread(store.note_error, payment_id, reason, self._now())
            else:
                await asyncio.to_thread(
                    store.set_state, payment_id, "authorized", self._now(), error=reason,
                    only_from=("capturing",),
                )
            raise CaptureFailed(reason, retryable=True)

        self._events.emit(
            "chain", "payment_settled",
            f"Settled {_usd(amount)} from {record['payer']} on-chain.",
            payer=record["payer"],
            data={"payment_id": payment_id, "scheme": record["scheme"], "amount": str(amount),
                  "authorized": str(record["authorized"]), "transaction": response.transaction},
        )
        return await self._finish(record, {
            "amount": amount, "transaction": response.transaction or None,
            "response_headers": {PAYMENT_RESPONSE_HEADER: encode_payment_response_header(response)},
            "wire": {"settled": True, "transaction": response.transaction},
        })

    def _nonce_spent(self, payload: PaymentPayload, requirements: PaymentRequirements) -> bool:
        raw = payload.payload
        if "permit2Authorization" in raw:
            permit = raw["permit2Authorization"]
            return self._chain.permit2_nonce_used(permit["from"], int(permit["nonce"]))
        auth = raw["authorization"]
        return self._chain.eip3009_nonce_used(requirements.asset, auth["from"], auth["nonce"])

    async def _capture_channel(self, record: dict[str, Any], amount: int) -> Settlement:
        """batch-settlement: commit the block against the payer's voucher
        (off-chain) and, when the request carried one, make the deposit."""
        store = self._require_store()
        payment_id = record["payment_id"]
        live = self._live.pop(payment_id, None)
        if live is None:
            reason = "the service restarted before this channel payment was charged"
            await asyncio.to_thread(
                store.set_state, payment_id, "failed", self._now(), error=reason,
                only_from=("authorized", "capturing"),
            )
            raise CaptureFailed(reason)
        payload, requirements = live
        has_deposit = is_deposit_payload(payload.payload)

        try:
            response = await self._server.settle_payment(payload, requirements)
            failure = None if response.success else (response.error_reason or "settlement failed")
        except Exception as e:
            response = None
            failure = f"{type(e).__name__}: {str(e)[:200]}"
            if has_deposit and _outcome_unknown(e):
                failure += (
                    " (the deposit may still reach the channel; it stays the payer's and is"
                    " returned by closing the channel)"
                )
        if failure is not None:
            await asyncio.to_thread(
                store.set_state, payment_id, "failed", self._now(), error=failure,
                only_from=("authorized", "capturing"),
            )
            raise CaptureFailed(failure)
        assert response is not None

        channel = self._storage.get(record["channel_id"])
        if channel is None:
            raise CaptureFailed("the channel record vanished after the charge")
        state = _channel_state(channel)
        await asyncio.to_thread(store.forget_closed, state.channel_id)
        deposit_transaction = (response.transaction or None) if has_deposit else None
        if has_deposit:
            deposited = int(payload.payload["deposit"]["amount"])
            self._events.emit(
                "chain", "channel_deposit",
                f"{record['payer']} deposited {_usd(deposited)} into a payment channel.",
                payer=record["payer"],
                data={"channel_id": state.channel_id, "amount": str(deposited),
                      "transaction": deposit_transaction},
            )
        self._events.emit(
            "service", "channel_charged",
            f"Charged {_usd(amount)} against the channel voucher (off-chain); "
            f"{_usd(state.remaining)} of the deposit is left.",
            payer=record["payer"],
            data={"payment_id": payment_id, "channel_id": state.channel_id, "amount": str(amount),
                  "charged": str(state.charged), "voucher_cap": str(state.voucher_cap)},
        )
        return await self._finish(record, {
            "amount": amount, "transaction": None,
            "response_headers": {PAYMENT_RESPONSE_HEADER: encode_payment_response_header(response)},
            "channel": _state_dict(state), "deposit_transaction": deposit_transaction,
            "wire": {"channel_id": state.channel_id, "charged": str(state.charged)},
        })

    async def release(self, payment_id: str) -> None:
        if self._store is None:
            return
        async with self._payment_lock(payment_id):
            record = await asyncio.to_thread(self._store.get_authorization, payment_id)
            # A capture that has started is never released: money may be moving.
            if record is None or record["state"] != "authorized":
                return
            live = self._live.pop(payment_id, None)
            if live is not None:
                try:
                    await self._cancel(*live)
                except Exception:
                    log.exception("could not drop the channel reservation of %s", payment_id)
            await asyncio.to_thread(
                self._store.set_state, payment_id, "released", self._now(),
                only_from=("authorized",),
            )
            self._events.emit(
                "service", "payment_released",
                f"Released the {record['scheme']} authorization of {record['payer']}; nothing was charged.",
                payer=record["payer"], data={"payment_id": payment_id},
            )

    # --------------------------------------------------------------- channels
    def _closed_states(self) -> dict[str, ChannelState]:
        return {
            row["channel_id"]: ChannelState(
                channel_id=row["channel_id"], payer=row["payer"], deposit=row["deposit"],
                charged=row["charged"], claimed=row["claimed"], voucher_cap=row["voucher_cap"],
                updated_at=_utc(row["closed_at"]), closed=True,
            )
            for row in self._require_store().closed_channels()
        }

    async def list_channels(self) -> list[ChannelState]:
        states = await asyncio.to_thread(self._closed_states)
        for channel in self._storage.list():
            # A deposit that was verified but never made (the call was not
            # answered) leaves an empty record; it is not a channel yet.
            if int(channel.balance) == 0 and int(channel.charged_cumulative_amount) == 0:
                continue
            states[channel.channel_id.lower()] = _channel_state(channel)
        return sorted(states.values(), key=lambda s: s.updated_at)

    async def channel_state(self, channel_id: str) -> ChannelState | None:
        try:
            key = normalize_channel_id(channel_id)
        except ValueError:
            return None
        return next((s for s in await self.list_channels() if s.channel_id == key), None)

    async def credit_channel(self, channel_id: str, amount: int, *, reason: str) -> ChannelState:
        """Lower the channel's charged total by ``amount``.

        Why this is sound. A voucher signs a cumulative ceiling, not a debt:
        the seller may claim any total up to it, and the channel contract only
        ever moves ``claimed`` upwards. Charging less than the payer signed is
        therefore always within the payer's authorization, and the only lower
        bound is what has already been claimed (or sent to the chain in a
        claim whose answer was lost: the persisted claim floor).

        The payer's next voucher still verifies through the SDK's own resync.
        The scheme requires a voucher for exactly ``charged + price``; the
        payer's client still holds the old total, so its first attempt is
        answered with the corrective 402 the SDK builds (the new charged total
        plus the payer's own last signature as proof), the client adopts it
        and signs again. Nothing here bypasses or patches SDK state beyond
        the one field the SDK itself reports back to the payer.

        One consequence, stated in docs/PAYMENTS.md: after a credit a voucher
        the payer signed earlier can equal the next expected total again, so a
        copy of an old request header could be accepted once more. It can
        never charge more than the payer's highest signed ceiling.
        """
        if amount < 0:
            raise CaptureFailed("a credit cannot be negative")
        try:
            key = normalize_channel_id(channel_id)
        except ValueError as e:
            raise CaptureFailed("not a channel id") from e
        store = self._require_store()
        async with self._channel_lock:
            floor = await asyncio.to_thread(store.claim_floor, key)
            now_ms = int(self._now() * 1000)
            outcome: dict[str, Any] = {}

            def lower(current: Channel | None) -> Channel | None:
                if current is None:
                    outcome["error"] = CaptureFailed("unknown channel")
                    return current
                if current.pending_request is not None and current.pending_request.expires_at > now_ms:
                    outcome["error"] = CaptureFailed(
                        "the channel has a payment in flight", retryable=True
                    )
                    return current
                charged = int(current.charged_cumulative_amount)
                lowest = max(int(current.total_claimed), floor)
                if charged - amount < lowest:
                    outcome["error"] = CaptureFailed(
                        f"cannot credit {amount}: only {max(charged - lowest, 0)} atomic units "
                        "are charged and not yet claimed"
                    )
                    return current
                outcome["before"] = charged
                if amount == 0:
                    return current
                nxt = current.copy()
                nxt.charged_cumulative_amount = str(charged - amount)
                return nxt

            result = self._storage.update_channel(key, lower)
            if "error" in outcome:
                raise outcome["error"]
            assert result.channel is not None
            state = _channel_state(result.channel)
            if amount == 0:
                return state
            await asyncio.to_thread(
                store.add_credit, key, amount, outcome["before"], state.charged, reason, self._now()
            )
        self._events.emit(
            "service", "channel_credited",
            f"Credited {_usd(amount)} back to the channel: {reason}.",
            payer=state.payer,
            data={"channel_id": key, "amount": str(amount), "charged_before": str(outcome["before"]),
                  "charged": str(state.charged), "claimed": str(state.claimed), "reason": reason},
        )
        return state

    async def run_billing(self, *, skip_channels: Collection[str] = ()) -> BillingRun:
        try:
            await self._ensure_ready()
            store = self._require_store()
        except GateUnavailable as e:
            return BillingRun([], 0, None, None, [], error=str(e))
        if self._manager is None:
            return BillingRun([], 0, None, None, [], error="batch-settlement is not available")
        try:
            async with self._channel_lock:
                run = await self._run_billing(store, {c.lower() for c in skip_channels})
        except Exception as e:  # the contract: a billing run never raises
            log.exception("billing run failed")
            return BillingRun([], 0, None, None, [], error=f"{type(e).__name__}: {str(e)[:200]}")
        if not (run.claims or run.error or run.claim_transaction or run.settle_transaction):
            return run  # a scheduled run with nothing to claim is not news
        self._events.emit(
            "chain", "billing_run",
            f"Billing run: claimed {_usd(run.total)} across {len(run.claims)} channel(s)"
            + (f"; problem: {run.error}." if run.error else "."),
            data={"total": str(run.total), "claim_transaction": run.claim_transaction,
                  "settle_transaction": run.settle_transaction,
                  "claims": [{"channel_id": c.channel_id, "amount": str(c.amount)} for c in run.claims],
                  "skipped": run.skipped, "error": run.error},
        )
        return run

    async def _run_billing(self, store: PaymentStore, skip: set[str]) -> BillingRun:
        now_ms = int(self._now() * 1000)
        skipped: list[str] = []
        before: dict[str, tuple[str, int]] = {}
        floors: dict[str, int] = {}
        claims: list[ChannelClaim] = []
        for channel in self._storage.list():
            key = channel.channel_id.lower()
            charged = int(channel.charged_cumulative_amount)
            claimed = int(channel.total_claimed)
            pending = channel.pending_request
            if key in skip or (pending is not None and pending.expires_at > now_ms):
                skipped.append(key)
                continue
            if await asyncio.to_thread(store.claim_floor, key) > claimed:
                # An earlier claim was sent and its answer never arrived. Ask
                # the chain what it did; a channel that cannot be reconciled
                # is left out so that it cannot make the whole batch revert.
                try:
                    onchain = await asyncio.to_thread(self._chain.channel_total_claimed, key)
                except ChainUnavailable:
                    skipped.append(key)
                    continue
                if onchain > claimed:
                    # That claim did land. It is billed in this run, since no
                    # earlier run could report it.
                    self._set_claimed(key, onchain)
                    claims.append(ChannelClaim(
                        key, channel.channel_config.payer.lower(), onchain - claimed, onchain
                    ))
                    claimed = onchain
            if charged <= claimed:
                if charged > 0:
                    skipped.append(key)
                continue
            before[key] = (channel.channel_config.payer.lower(), claimed)
            floors[key] = charged

        errors: list[str] = []
        results: list[Any] = []
        if before:
            await asyncio.to_thread(store.raise_claim_floors, floors)
            options = ClaimOptions(
                select_claim_channels=lambda channels, _ctx: [
                    c for c in channels if c.channel_id.lower() in before
                ]
            )
            try:
                results = await self._manager.claim(options)
            except BatchClaimError as e:
                results = e.results
                errors.append(f"claim: {e}")

        for key, (payer, claimed) in before.items():
            channel = self._storage.get(key)
            now_claimed = int(channel.total_claimed) if channel is not None else claimed
            if now_claimed > claimed:
                claims.append(ChannelClaim(key, payer, now_claimed - claimed, now_claimed))
            else:
                skipped.append(key)

        # Claims a cooperative close made since the last run belong to this
        # run's bill too: their calls are paid, only the payout is outstanding.
        close_claims = await asyncio.to_thread(store.unreported_close_claims)
        for row in close_claims:
            claims.append(ChannelClaim(row["channel_id"], row["payer"], row["amount"], row["cumulative"]))

        claim_transaction = results[-1].transaction if results else None
        if claim_transaction is None and close_claims:
            claim_transaction = close_claims[-1]["transaction_hash"]

        settle_transaction: str | None = None
        if claims or await asyncio.to_thread(store.get_flag, "settle_pending"):
            # Claimed money waits in the contract until it is paid out to the
            # seller. The flag survives a failed payout so the next run retries.
            await asyncio.to_thread(store.set_flag, "settle_pending", True)
            try:
                settle_transaction = (await self._manager.settle()).transaction or None
                await asyncio.to_thread(store.set_flag, "settle_pending", False)
            except Exception as e:
                errors.append(f"settle: {type(e).__name__}: {str(e)[:200]}")
        if close_claims:
            await asyncio.to_thread(
                store.mark_close_claims_reported, [row["id"] for row in close_claims]
            )
        return BillingRun(
            claims=claims, total=sum(c.amount for c in claims),
            claim_transaction=claim_transaction, settle_transaction=settle_transaction,
            skipped=skipped, error="; ".join(errors) or None,
        )

    def _set_claimed(self, channel_id: str, claimed: int) -> None:
        def update(current: Channel | None) -> Channel | None:
            if current is None or claimed <= int(current.total_claimed):
                return current
            nxt = current.copy()
            nxt.total_claimed = str(claimed)
            return nxt

        self._storage.update_channel(channel_id, update)

    async def close_channel(
        self, headers: Mapping[str, str], resource: str, *, busy_channels: Collection[str]
    ) -> ChannelClosed:
        await self._ensure_ready()
        store = self._require_store()
        price = Price(
            scheme=BATCH, amount=0, resource=resource,
            description="Close the payment channel and return the unspent deposit.",
            max_timeout_seconds=_CLOSE_TIMEOUT_SECONDS,
        )
        requirements = self._requirements(price)
        try:
            payload = self._read_payload(headers)
        except Exception:
            raise await self._refuse(price, requirements, "malformed_payment") from None
        if payload is None:
            raise PaymentRequiredError(self.challenge(price), "payment_required")
        matched = self._server.find_matching_requirements(requirements, payload)
        if matched is None:
            raise await self._refuse(
                price, requirements, self._mismatch_reason(payload.accepted, requirements[0])
            )
        raw = payload.payload
        try:
            if not is_refund_payload(raw):
                raise ValueError("not a refund request")
            key = normalize_channel_id(str(raw["voucher"]["channelId"]))
        except (KeyError, TypeError, ValueError):
            raise await self._refuse(price, requirements, "malformed_payment") from None
        if key in {c.lower() for c in busy_channels}:
            raise ChannelBusy(key)

        async with self._channel_lock:
            try:
                result = await self._server.verify_payment(payload, matched)
            except PaymentAbortedError as e:
                raise await self._refuse(price, requirements, e.reason, payload=payload) from None
            except Exception as e:
                if _outcome_unknown(e):
                    raise GateUnavailable(f"the facilitator could not verify: {type(e).__name__}") from e
                raise await self._refuse(price, requirements, "verification_failed", payload=payload) from None
            if not result.verify.is_valid:
                raise await self._refuse(
                    price, requirements, result.verify.invalid_reason or "invalid_payment",
                    payload=payload,
                )
            snapshot = self._storage.get(key)
            if snapshot is None:
                raise CaptureFailed("unknown channel")
            try:
                response = await self._server.settle_payment(payload, matched)
            except Exception as e:
                # The refund may have been sent. The payer can ask again: the
                # scheme then reads the channel's real balance from the chain.
                raise CaptureFailed(
                    f"the refund did not complete: {type(e).__name__}: {str(e)[:200]}",
                    retryable=_outcome_unknown(e),
                ) from e
            if not response.success:
                raise CaptureFailed(response.error_reason or "the refund failed")

            charged = int(snapshot.charged_cumulative_amount)
            requested = raw.get("amount")
            refunded = int(requested) if requested is not None else int(snapshot.balance) - charged
            newly_claimed = charged - int(snapshot.total_claimed)
            payer = snapshot.channel_config.payer.lower()
            remaining = self._storage.get(key)
            closed_row = None
            if remaining is None:
                state = ChannelState(
                    channel_id=key, payer=payer, deposit=charged, charged=charged, claimed=charged,
                    voucher_cap=int(snapshot.signed_max_claimable), updated_at=_utc(self._now()),
                    closed=True,
                )
                closed_row = {**_state_dict(state), "closed_at": self._now()}
            else:
                state = _channel_state(remaining)
            claim_row = None
            if newly_claimed > 0:
                claim_row = {"channel_id": key, "payer": payer, "amount": newly_claimed,
                             "cumulative": charged, "transaction": response.transaction or None}
            await asyncio.to_thread(self._record_close, store, closed_row, claim_row, {key: charged})

        self._events.emit(
            "chain", "channel_closed",
            f"Channel closed: {_usd(refunded)} went back to {payer}"
            + (f", {_usd(newly_claimed)} was claimed for the seller." if newly_claimed else "."),
            payer=payer,
            data={"channel_id": key, "refunded": str(refunded), "claimed": str(newly_claimed),
                  "transaction": response.transaction or None},
        )
        return ChannelClosed(
            channel=state, refunded=refunded, transaction=response.transaction or None,
            response_headers={PAYMENT_RESPONSE_HEADER: encode_payment_response_header(response)},
        )

    @staticmethod
    def _record_close(store: PaymentStore, closed: dict[str, Any] | None,
                      claim: dict[str, Any] | None, floors: dict[str, int]) -> None:
        store.raise_claim_floors(floors)
        store.record_close(closed, claim)
        if claim is not None:
            store.set_flag("settle_pending", True)
