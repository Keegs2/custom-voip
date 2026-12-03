"""The agent's wallet: an x402 client that signs within two hard limits.

* It never signs a request priced above ``max_payment``.
* It never lets a payment channel hold more than ``max_deposit``.

Both are enforced here, before the SDK builds anything to sign, and do not
depend on what the service asks for. The private key is used to build the
signer and is not kept, logged or returned anywhere else.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from x402 import x402Client
from x402.mechanisms.evm.batch_settlement.client import (
    BatchSettlementClientContext,
    BatchSettlementDepositStrategyContext,
    BatchSettlementEvmScheme,
    BatchSettlementEvmSchemeOptions,
    FileChannelStorageOptions,
    FileClientChannelStorage,
)
from x402.mechanisms.evm.default_assets import get_default_asset
from x402.mechanisms.evm.exact import ExactEvmClientScheme
from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.mechanisms.evm.upto import UptoEvmClientScheme
from x402.schemas.hooks import AbortResult, PaymentCreatedContext, PaymentCreationContext

from x402demo.settings import atomic_to_usd

BATCH = "batch-settlement"

Emit = Callable[[str, str, dict[str, Any]], Awaitable[None]]


class SpendingLimitExceeded(Exception):
    """The agent refused to sign: the request is above one of its limits."""


def redact(value: Any) -> Any:
    """A copy safe to show: every signature is cut to 10 characters."""
    if isinstance(value, dict):
        return {
            k: (v[:10] + "…" if "signature" in k.lower() and isinstance(v, str) else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


@dataclass
class Wallet:
    address: str
    client: x402Client
    channels: BatchSettlementEvmScheme
    storage: FileClientChannelStorage
    max_payment: int
    max_deposit: int
    last_channel_id: str | None = None
    refusal: SpendingLimitExceeded | None = None

    def channel(self) -> tuple[str, BatchSettlementClientContext] | None:
        """The channel this wallet last paid through, as the wallet sees it."""
        if self.last_channel_id is None:
            return None
        context = self.storage.get(self.last_channel_id)
        return (self.last_channel_id, context) if context is not None else None

    def take_refusal(self) -> SpendingLimitExceeded | None:
        refusal, self.refusal = self.refusal, None
        return refusal


def build_wallet(
    signer: ClientEvmSigner,
    *,
    network: str,
    max_payment: int,
    max_deposit: int,
    data_dir: Path,
    emit: Emit,
) -> Wallet:
    storage = FileClientChannelStorage(FileChannelStorageOptions(directory=data_dir))
    wallet: Wallet

    def deposit_strategy(context: BatchSettlementDepositStrategyContext) -> str:
        """Size a channel deposit: what the service suggests, but the channel
        never holds more than ``max_deposit`` in total."""
        room = max_deposit - int(context.current_balance)
        needed = int(context.minimum_deposit_amount)
        if needed > room:
            wallet.refusal = SpendingLimitExceeded(
                f"a deposit of ${atomic_to_usd(needed)} would put more than "
                f"${atomic_to_usd(max_deposit)} in the channel"
            )
            raise wallet.refusal
        return str(min(int(context.deposit_amount), room))

    channels = BatchSettlementEvmScheme(
        signer,
        BatchSettlementEvmSchemeOptions(storage=storage, deposit_strategy=deposit_strategy),
    )
    client = x402Client()
    client.register(network, ExactEvmClientScheme(signer))
    client.register(network, UptoEvmClientScheme(signer))
    client.register(network, channels)
    # The SDK's built-in cap filters offers silently, before any hook runs. The
    # agent's limits are enforced in ``before`` instead, where a refusal can be
    # reported with its reason; it also pins the one asset the agent pays in.
    client.set_spend_controls(False)
    asset = get_default_asset(network)["asset"].lower()

    wallet = Wallet(
        address=signer.address, client=client, channels=channels, storage=storage,
        max_payment=max_payment, max_deposit=max_deposit,
    )

    async def before(context: PaymentCreationContext) -> AbortResult | None:
        requirement = context.selected_requirements
        amount = int(requirement.amount)
        await emit(
            "agent_challenge",
            f"The service asks for ${atomic_to_usd(amount)} by {requirement.scheme}.",
            {"scheme": requirement.scheme, "network": requirement.network, "amount": requirement.amount,
             "asset": requirement.asset, "payTo": requirement.pay_to,
             "maxTimeoutSeconds": requirement.max_timeout_seconds},
        )
        if requirement.network != network or requirement.asset.lower() != asset:
            wallet.refusal = SpendingLimitExceeded(
                "the service asked to be paid in something other than test USDC on Base Sepolia"
            )
            return AbortResult(reason="asset_not_allowed")
        if amount > max_payment:
            wallet.refusal = SpendingLimitExceeded(
                f"${atomic_to_usd(amount)} is above the agent's limit of "
                f"${atomic_to_usd(max_payment)} for one payment"
            )
            return AbortResult(reason="above_agent_payment_limit")
        return None

    async def after(context: PaymentCreatedContext) -> None:
        requirement = context.selected_requirements
        raw = context.payment_payload.payload
        if requirement.scheme == BATCH:
            wallet.last_channel_id = str(raw["voucher"]["channelId"]).lower()
        await emit(
            "agent_signed",
            f"The agent signed a {requirement.scheme} payment of up to "
            f"${atomic_to_usd(int(requirement.amount))}.",
            {"scheme": requirement.scheme, "amount": requirement.amount, "payload": redact(raw)},
        )

    client.on_before_payment_creation(before)
    client.on_after_payment_creation(after)
    return wallet
