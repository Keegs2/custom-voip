"""An offline stand-in for the facilitator and the chain behind it.

``FakeChain`` is a ledger (test USDC balances, spent nonces, payment
channels). ``FakeFacilitator`` implements the SDK's ``FacilitatorClient``
interface over it and enforces what the real contracts enforce, with real
EIP-712 signature recovery on every signed object: the ERC-3009 transfer and
deposit authorizations, the Permit2 ``upto`` permit, the EIP-2612 permit,
channel vouchers, and the receiver-authorizer's claim and refund signatures.

It is deliberately not a model of the facilitator's internals (simulation,
gas, receipts); only of the rules that decide whether money may move.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from eth_account import Account
from eth_account.messages import encode_typed_data
from x402.extensions.eip2612_gas_sponsoring import EIP2612_GAS_SPONSORING_KEY
from x402.mechanisms.evm.batch_settlement.constants import (
    CLAIM_BATCH_TYPES,
    ERC3009_DEPOSIT_COLLECTOR_ADDRESS,
    RECEIVE_AUTHORIZATION_TYPES,
    REFUND_TYPES,
)
from x402.mechanisms.evm.batch_settlement.encoding import build_erc3009_deposit_nonce
from x402.mechanisms.evm.batch_settlement.facilitator.utils import (
    validate_channel_config,
    verify_batch_settlement_voucher_typed_data,
)
from x402.mechanisms.evm.batch_settlement.types import ChannelConfig
from x402.mechanisms.evm.batch_settlement.utils import (
    coerce_bytes32,
    compute_channel_id,
    get_batch_settlement_eip712_domain,
)
from x402.mechanisms.evm.constants import (
    EIP2612_PERMIT_TYPES,
    PERMIT2_ADDRESS,
    UPTO_PERMIT2_WITNESS_TYPES,
    X402_UPTO_PERMIT2_PROXY_ADDRESS,
)
from x402.mechanisms.evm.eip712 import build_typed_data_for_signing
from x402.mechanisms.evm.signers import EthAccountSigner
from x402.mechanisms.evm.types import ExactEIP3009Authorization
from x402.schemas import (
    PaymentPayload,
    PaymentRequirements,
    SettleResponse,
    SupportedKind,
    SupportedResponse,
    VerifyResponse,
)

from x402demo.payments.chain import ChainUnavailable

NETWORK = "eip155:84532"
CHAIN_ID = 84532
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
FACILITATOR_ADDRESS = "0xd407e409E34E0b9afb99EcCeb609bDbcD5e7f1bf"


def _recover(domain: dict[str, Any], types: dict[str, Any], message: dict[str, Any], signature: str) -> str:
    signable = encode_typed_data(domain_data=domain, message_types=types, message_data=message)
    return Account.recover_message(signable, signature=bytes.fromhex(signature.removeprefix("0x"))).lower()


@dataclass
class FakeChannel:
    balance: int = 0
    claimed: int = 0
    refund_nonce: int = 0


@dataclass
class FakeChain:
    usdc: dict[str, int] = field(default_factory=dict)
    permit2_approved: set[str] = field(default_factory=set)
    eip3009_used: set[tuple[str, str]] = field(default_factory=set)
    permit2_used: set[tuple[str, int]] = field(default_factory=set)
    eip2612_nonces: dict[str, int] = field(default_factory=dict)
    channels: dict[str, FakeChannel] = field(default_factory=dict)
    unsettled: dict[str, int] = field(default_factory=dict)   # claimed, not yet paid out, per receiver
    transactions: list[str] = field(default_factory=list)

    def fund(self, address: str, amount: int) -> None:
        self.usdc[address.lower()] = self.balance(address) + amount

    def balance(self, address: str) -> int:
        return self.usdc.get(address.lower(), 0)

    def move(self, sender: str, receiver: str, amount: int) -> None:
        if self.balance(sender) < amount:
            raise ValueError("insufficient_funds")
        self.usdc[sender.lower()] = self.balance(sender) - amount
        self.usdc[receiver.lower()] = self.balance(receiver) + amount

    def channel(self, channel_id: str) -> FakeChannel:
        return self.channels.setdefault(channel_id.lower(), FakeChannel())

    def transaction(self) -> str:
        tx = "0x" + f"{len(self.transactions) + 1:064x}"
        self.transactions.append(tx)
        return tx


class FakeChainReader:
    """The gate's read-only chain view, over the same ledger."""

    def __init__(self, chain: FakeChain):
        self._chain = chain
        self.down = False

    def _check(self) -> None:
        if self.down:
            raise ChainUnavailable("rpc down")

    def eip3009_nonce_used(self, token: str, authorizer: str, nonce: str) -> bool:
        self._check()
        return (authorizer.lower(), nonce.lower()) in self._chain.eip3009_used

    def permit2_nonce_used(self, owner: str, nonce: int) -> bool:
        self._check()
        return (owner.lower(), nonce) in self._chain.permit2_used

    def channel_total_claimed(self, channel_id: str) -> int:
        self._check()
        return self._chain.channel(channel_id).claimed


class FakeRpcSigner(EthAccountSigner):
    """The SDK's wallet signer plus the three contract reads the client
    schemes make, answered from the ledger instead of an RPC."""

    def __init__(self, account: Any, chain: FakeChain):
        super().__init__(account)
        self._chain = chain

    def read_contract(self, address: str, abi: Any, function_name: str, *args: Any) -> Any:
        if function_name == "channels":
            raw = args[0]
            key = raw if isinstance(raw, str) else "0x" + bytes(raw).hex()
            channel = self._chain.channel(key)
            return (channel.balance, channel.claimed)
        if function_name == "allowance":
            return 2**255 if str(args[0]).lower() in self._chain.permit2_approved else 0
        if function_name == "nonces":
            return self._chain.eip2612_nonces.get(str(args[0]).lower(), 0)
        raise NotImplementedError(function_name)


class FakeFacilitator:
    """``FacilitatorClient`` with scriptable outages.

    ``outage = "before"``: the next settle fails before anything happens.
    ``outage = "after"``: the next settle does its work and then the answer
    is lost, which is the case a capture must survive without paying twice.
    ``outage_on`` limits either to one batch-settlement action.
    """

    def __init__(self, chain: FakeChain, *, extensions: tuple[str, ...] = (EIP2612_GAS_SPONSORING_KEY,)):
        self.chain = chain
        self.extensions = list(extensions)
        self.outage: str | None = None
        self.outage_on: str | None = None       # only for this payload type ("claim", "settle", ...)
        self.verify_outage = False
        self.supported_outage = False
        self.settle_calls: list[dict[str, Any]] = []
        self.verify_calls = 0

    # -- FacilitatorClient ----------------------------------------------------
    def get_supported(self) -> SupportedResponse:
        if self.supported_outage:
            raise httpx.ConnectError("facilitator unreachable")
        return SupportedResponse(
            kinds=[
                SupportedKind(x402_version=2, scheme="exact", network=NETWORK),
                SupportedKind(x402_version=2, scheme="upto", network=NETWORK,
                              extra={"facilitatorAddress": FACILITATOR_ADDRESS}),
                SupportedKind(x402_version=2, scheme="batch-settlement", network=NETWORK),
            ],
            extensions=self.extensions,
        )

    async def verify(self, payload: PaymentPayload, requirements: PaymentRequirements) -> VerifyResponse:
        self.verify_calls += 1
        if self.verify_outage:
            raise httpx.ConnectError("facilitator unreachable")
        try:
            payer, extra = self._check(payload, requirements)
        except Invalid as e:
            return VerifyResponse(is_valid=False, invalid_reason=e.reason, payer=e.payer)
        return VerifyResponse(is_valid=True, payer=payer, extra=extra)

    async def settle(self, payload: PaymentPayload, requirements: PaymentRequirements) -> SettleResponse:
        outage = None
        if self.outage_on in (None, payload.payload.get("type")):
            outage, self.outage, self.outage_on = self.outage, None, None
        if outage == "before":
            raise httpx.ConnectError("facilitator unreachable")
        self.settle_calls.append({"scheme": requirements.scheme, "amount": requirements.amount,
                                  "type": payload.payload.get("type")})
        try:
            response = self._settle(payload, requirements)
        except Invalid as e:
            return SettleResponse(success=False, error_reason=e.reason, transaction="",
                                  network=NETWORK, payer=e.payer)
        if outage == "after":
            raise httpx.ReadTimeout("the answer was lost")
        return response

    # -- rules ----------------------------------------------------------------
    def _check(self, payload: PaymentPayload, req: PaymentRequirements) -> tuple[str, dict[str, Any] | None]:
        raw = payload.payload
        if req.network != NETWORK or payload.accepted.network != NETWORK:
            raise Invalid("network_mismatch")
        if req.scheme == "exact":
            return self._check_exact(raw, req), None
        if req.scheme == "upto":
            return self._check_upto(payload, req), None
        kind = raw.get("type")
        if kind == "deposit":
            return self._check_deposit(raw, req)
        if kind in ("voucher", "refund"):
            return self._check_voucher(raw, req)
        raise Invalid("invalid_payload_type")

    def _check_exact(self, raw: dict[str, Any], req: PaymentRequirements) -> str:
        auth = raw["authorization"]
        payer = str(auth["from"]).lower()
        domain, types, _primary, message = build_typed_data_for_signing(
            ExactEIP3009Authorization(
                from_address=auth["from"], to=auth["to"], value=auth["value"],
                valid_after=auth["validAfter"], valid_before=auth["validBefore"], nonce=auth["nonce"],
            ),
            CHAIN_ID, req.asset, req.extra["name"], req.extra["version"],
        )
        domain_dict = {"name": domain.name, "version": domain.version, "chainId": domain.chain_id,
                       "verifyingContract": domain.verifying_contract}
        if _recover(domain_dict, types, message, raw["signature"]) != payer:
            raise Invalid("invalid_signature", payer)
        if str(auth["to"]).lower() != req.pay_to.lower():
            raise Invalid("recipient_mismatch", payer)
        if int(auth["value"]) != int(req.amount):
            raise Invalid("authorization_value_mismatch", payer)
        now = time.time()
        if int(auth["validBefore"]) < now + 6 or int(auth["validAfter"]) > now:
            raise Invalid("authorization_expired", payer)
        if (payer, str(auth["nonce"]).lower()) in self.chain.eip3009_used:
            raise Invalid("nonce_already_used", payer)
        if self.chain.balance(payer) < int(req.amount):
            raise Invalid("insufficient_funds", payer)
        return payer

    def _check_upto(self, payload: PaymentPayload, req: PaymentRequirements) -> str:
        raw = payload.payload
        permit = raw["permit2Authorization"]
        payer = str(permit["from"]).lower()
        message = {
            "permitted": {"token": permit["permitted"]["token"], "amount": int(permit["permitted"]["amount"])},
            "spender": permit["spender"],
            "nonce": int(permit["nonce"]),
            "deadline": int(permit["deadline"]),
            "witness": {"to": permit["witness"]["to"], "facilitator": permit["witness"]["facilitator"],
                        "validAfter": int(permit["witness"]["validAfter"])},
        }
        domain = {"name": "Permit2", "chainId": CHAIN_ID, "verifyingContract": PERMIT2_ADDRESS}
        if _recover(domain, UPTO_PERMIT2_WITNESS_TYPES, message, raw["signature"]) != payer:
            raise Invalid("invalid_signature", payer)
        if permit["spender"].lower() != X402_UPTO_PERMIT2_PROXY_ADDRESS.lower():
            raise Invalid("invalid_spender", payer)
        if permit["witness"]["to"].lower() != req.pay_to.lower():
            raise Invalid("recipient_mismatch", payer)
        if permit["witness"]["facilitator"].lower() != FACILITATOR_ADDRESS.lower():
            raise Invalid("facilitator_mismatch", payer)
        if permit["permitted"]["token"].lower() != req.asset.lower():
            raise Invalid("asset_mismatch", payer)
        if int(req.amount) > int(permit["permitted"]["amount"]):
            raise Invalid("amount_exceeds_permitted", payer)
        if int(permit["deadline"]) < time.time():
            raise Invalid("permit2_deadline_expired", payer)
        if (payer, int(permit["nonce"])) in self.chain.permit2_used:
            raise Invalid("nonce_already_used", payer)
        if self.chain.balance(payer) < int(req.amount):
            raise Invalid("insufficient_funds", payer)
        if payer not in self.chain.permit2_approved:
            self._check_eip2612(payload, payer, req, int(permit["permitted"]["amount"]))
        return payer

    def _check_eip2612(self, payload: PaymentPayload, payer: str, req: PaymentRequirements, needed: int) -> None:
        info = ((payload.extensions or {}).get(EIP2612_GAS_SPONSORING_KEY) or {}).get("info")
        if not info:
            raise Invalid("permit2_allowance_required", payer)
        domain = {"name": req.extra["name"], "version": req.extra["version"], "chainId": CHAIN_ID,
                  "verifyingContract": req.asset}
        message = {"owner": info["from"], "spender": info["spender"], "value": int(info["amount"]),
                   "nonce": int(info["nonce"]), "deadline": int(info["deadline"])}
        if (
            _recover(domain, EIP2612_PERMIT_TYPES, message, info["signature"]) != payer
            or info["spender"].lower() != PERMIT2_ADDRESS.lower()
            or int(info["amount"]) < needed
            or int(info["nonce"]) != self.chain.eip2612_nonces.get(payer, 0)
            or int(info["deadline"]) < time.time()
        ):
            raise Invalid("eip2612_invalid_signature", payer)

    def _channel_config(self, raw: dict[str, Any], req: PaymentRequirements) -> tuple[ChannelConfig, str, str]:
        config = ChannelConfig.from_dict(raw["channelConfig"])
        channel_id = str(raw["voucher"]["channelId"])
        payer = config.payer.lower()
        error = validate_channel_config(config, channel_id, req)
        if error:
            raise Invalid(error, payer)
        return config, channel_id, payer

    def _voucher_ok(self, config: ChannelConfig, voucher: dict[str, Any]) -> bool:
        return verify_batch_settlement_voucher_typed_data(
            None, channel_id=str(voucher["channelId"]),  # type: ignore[arg-type]
            max_claimable_amount=str(voucher["maxClaimableAmount"]),
            payer_authorizer=config.payer_authorizer, payer=config.payer,
            signature=voucher["signature"], chain_id=CHAIN_ID,
        )

    @staticmethod
    def _state(channel_id: str, channel: FakeChannel) -> dict[str, Any]:
        return {"channelId": channel_id, "balance": str(channel.balance),
                "totalClaimed": str(channel.claimed), "withdrawRequestedAt": 0,
                "refundNonce": str(channel.refund_nonce)}

    def _check_voucher(self, raw: dict[str, Any], req: PaymentRequirements) -> tuple[str, dict[str, Any]]:
        config, channel_id, payer = self._channel_config(raw, req)
        if not self._voucher_ok(config, raw["voucher"]):
            raise Invalid("invalid_batch_settlement_evm_voucher_signature", payer)
        channel = self.chain.channel(channel_id)
        if channel.balance == 0:
            raise Invalid("invalid_batch_settlement_evm_channel_not_found", payer)
        ceiling = int(raw["voucher"]["maxClaimableAmount"])
        if ceiling > channel.balance:
            raise Invalid("invalid_batch_settlement_evm_cumulative_exceeds_balance", payer)
        is_refund = raw.get("type") == "refund"
        floor = channel.claimed if is_refund else channel.claimed + int(req.amount)
        if ceiling < floor or (not is_refund and ceiling <= channel.claimed):
            raise Invalid("invalid_batch_settlement_evm_cumulative_below_claimed", payer)
        return payer, self._state(channel_id, channel)

    def _check_deposit(self, raw: dict[str, Any], req: PaymentRequirements) -> tuple[str, dict[str, Any]]:
        config, channel_id, payer = self._channel_config(raw, req)
        if not self._voucher_ok(config, raw["voucher"]):
            raise Invalid("invalid_batch_settlement_evm_voucher_signature", payer)
        auth = raw["deposit"]["authorization"]["erc3009Authorization"]
        amount = int(raw["deposit"]["amount"])
        nonce = build_erc3009_deposit_nonce(channel_id, auth["salt"])
        domain = {"name": req.extra["name"], "version": req.extra["version"], "chainId": CHAIN_ID,
                  "verifyingContract": req.asset}
        message = {"from": config.payer, "to": ERC3009_DEPOSIT_COLLECTOR_ADDRESS, "value": amount,
                   "validAfter": int(auth["validAfter"]), "validBefore": int(auth["validBefore"]),
                   "nonce": coerce_bytes32(nonce)}
        if _recover(domain, RECEIVE_AUTHORIZATION_TYPES, message, auth["signature"]) != payer:
            raise Invalid("invalid_batch_settlement_evm_receive_authorization_signature", payer)
        if int(auth["validBefore"]) < time.time() + 6:
            raise Invalid("invalid_batch_settlement_evm_payload_authorization_valid_before", payer)
        if (payer, nonce.lower()) in self.chain.eip3009_used:
            raise Invalid("nonce_already_used", payer)
        if self.chain.balance(payer) < amount:
            raise Invalid("invalid_batch_settlement_evm_insufficient_balance", payer)
        channel = self.chain.channel(channel_id)
        ceiling = int(raw["voucher"]["maxClaimableAmount"])
        if ceiling > channel.balance + amount:
            raise Invalid("invalid_batch_settlement_evm_cumulative_exceeds_balance", payer)
        if ceiling < channel.claimed + int(req.amount):
            raise Invalid("invalid_batch_settlement_evm_cumulative_below_claimed", payer)
        return payer, self._state(channel_id, channel)

    def _settle(self, payload: PaymentPayload, req: PaymentRequirements) -> SettleResponse:
        raw = payload.payload
        chain = self.chain
        if req.scheme == "exact":
            payer = self._check_exact(raw, req)
            chain.move(payer, req.pay_to, int(req.amount))
            chain.eip3009_used.add((payer, str(raw["authorization"]["nonce"]).lower()))
            return self._done(payer, req.amount)
        if req.scheme == "upto":
            payer = self._check_upto(payload, req)
            chain.move(payer, req.pay_to, int(req.amount))
            chain.permit2_used.add((payer, int(raw["permit2Authorization"]["nonce"])))
            if payer not in chain.permit2_approved:
                chain.eip2612_nonces[payer] = chain.eip2612_nonces.get(payer, 0) + 1
            return self._done(payer, req.amount)

        kind = raw.get("type")
        if kind == "deposit":
            payer, _ = self._check_deposit(raw, req)
            channel_id = str(raw["voucher"]["channelId"])
            amount = int(raw["deposit"]["amount"])
            chain.usdc[payer] = chain.balance(payer) - amount
            chain.channel(channel_id).balance += amount
            salt = raw["deposit"]["authorization"]["erc3009Authorization"]["salt"]
            chain.eip3009_used.add((payer, build_erc3009_deposit_nonce(channel_id, salt).lower()))
            return self._done(payer, str(amount),
                              extra={"channelState": self._state(channel_id, chain.channel(channel_id))})
        if kind == "claim":
            self._apply_claims(raw["claims"], raw.get("claimAuthorizerSignature"))
            return self._done(None, None)
        if kind == "settle":
            receiver = str(raw["receiver"]).lower()
            owed = chain.unsettled.get(receiver, 0)
            if owed == 0:
                raise Invalid("invalid_batch_settlement_evm_nothing_to_settle")
            chain.unsettled[receiver] = 0
            chain.usdc[receiver] = chain.balance(receiver) + owed
            return self._done(None, str(owed))
        if kind == "refund":
            return self._refund(raw)
        raise Invalid("invalid_batch_settlement_evm_payload_type")

    def _apply_claims(self, claims: list[dict[str, Any]], signature: str | None) -> None:
        if not signature:
            raise Invalid("invalid_batch_settlement_evm_authorizer_not_configured")
        entries = []
        parsed = []
        for claim in claims:
            config = ChannelConfig.from_dict(claim["voucher"]["channel"])
            channel_id = compute_channel_id(config, CHAIN_ID)
            ceiling = int(claim["voucher"]["maxClaimableAmount"])
            total = int(claim["totalClaimed"])
            entries.append({"channelId": coerce_bytes32(channel_id), "maxClaimableAmount": ceiling,
                            "totalClaimed": total})
            parsed.append((config, channel_id, ceiling, total, claim["signature"]))
        signer = _recover(get_batch_settlement_eip712_domain(CHAIN_ID), CLAIM_BATCH_TYPES,
                          {"claims": entries}, signature)
        # The whole batch reverts when any entry is bad. An entry that claims no
        # more than is already claimed changes nothing, which is how the SDK's
        # own facilitator code treats it (max of the old and new totals).
        for config, channel_id, ceiling, total, voucher_signature in parsed:
            channel = self.chain.channel(channel_id)
            voucher = {"channelId": channel_id, "maxClaimableAmount": ceiling, "signature": voucher_signature}
            if (
                signer != config.receiver_authorizer.lower()
                or not self._voucher_ok(config, voucher)
                or total > ceiling
                or total > channel.balance
            ):
                raise Invalid("invalid_batch_settlement_evm_claim_simulation_failed")
        for config, channel_id, _ceiling, total, _sig in parsed:
            channel = self.chain.channel(channel_id)
            if total <= channel.claimed:
                continue
            receiver = config.receiver.lower()
            self.chain.unsettled[receiver] = self.chain.unsettled.get(receiver, 0) + total - channel.claimed
            channel.claimed = total

    def _refund(self, raw: dict[str, Any]) -> SettleResponse:
        config = ChannelConfig.from_dict(raw["channelConfig"])
        channel_id = compute_channel_id(config, CHAIN_ID)
        channel = self.chain.channel(channel_id)
        amount = int(raw["amount"])
        message = {"channelId": coerce_bytes32(channel_id), "nonce": int(raw["refundNonce"]), "amount": amount}
        signature = raw.get("refundAuthorizerSignature")
        if (
            not signature
            or _recover(get_batch_settlement_eip712_domain(CHAIN_ID), REFUND_TYPES, message, signature)
            != config.receiver_authorizer.lower()
            or int(raw["refundNonce"]) != channel.refund_nonce
        ):
            raise Invalid("invalid_batch_settlement_evm_refund_authorizer_signature")
        if raw.get("claims"):
            self._apply_claims(raw["claims"], raw.get("claimAuthorizerSignature"))
        if amount <= 0 or amount > channel.balance - channel.claimed:
            raise Invalid("invalid_batch_settlement_evm_refund_simulation_failed")
        channel.balance -= amount
        channel.refund_nonce += 1
        payer = config.payer.lower()
        self.chain.usdc[payer] = self.chain.balance(payer) + amount
        return self._done(payer, str(amount), extra={"channelState": self._state(channel_id, channel)})

    def _done(self, payer: str | None, amount: str | None, *, extra: dict[str, Any] | None = None) -> SettleResponse:
        return SettleResponse(success=True, transaction=self.chain.transaction(), network=NETWORK,
                              payer=payer, amount=amount, extra=extra)


class Invalid(Exception):
    def __init__(self, reason: str, payer: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.payer = payer
