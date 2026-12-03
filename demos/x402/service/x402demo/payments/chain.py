"""Read-only views of Base Sepolia the gate needs to resolve an uncertain
settlement. Nothing here signs or sends a transaction.

Each method answers one yes/no (or one number) question and raises
``ChainUnavailable`` when the RPC cannot be reached, so the caller can tell
"no" from "do not know".
"""
from __future__ import annotations

from typing import Any, Protocol

from eth_utils import to_checksum_address
from web3 import Web3
from x402.mechanisms.evm.batch_settlement.abi import BATCH_SETTLEMENT_ABI
from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS
from x402.mechanisms.evm.constants import PERMIT2_ADDRESS

_AUTHORIZATION_STATE_ABI = [
    {
        "type": "function",
        "name": "authorizationState",
        "stateMutability": "view",
        "inputs": [
            {"name": "authorizer", "type": "address"},
            {"name": "nonce", "type": "bytes32"},
        ],
        "outputs": [{"name": "", "type": "bool"}],
    }
]
_NONCE_BITMAP_ABI = [
    {
        "type": "function",
        "name": "nonceBitmap",
        "stateMutability": "view",
        "inputs": [
            {"name": "owner", "type": "address"},
            {"name": "wordPos", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    }
]


class ChainUnavailable(Exception):
    """The RPC endpoint did not answer."""


class ChainReader(Protocol):
    def eip3009_nonce_used(self, token: str, authorizer: str, nonce: str) -> bool: ...
    def permit2_nonce_used(self, owner: str, nonce: int) -> bool: ...
    def channel_total_claimed(self, channel_id: str) -> int: ...


class Web3ChainReader:
    def __init__(self, rpc_url: str, *, timeout_seconds: float = 10.0):
        self._w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": timeout_seconds}))

    def _call(self, address: str, abi: list[dict[str, Any]], function: str, *args: Any) -> Any:
        contract = self._w3.eth.contract(address=to_checksum_address(address), abi=abi)
        try:
            return getattr(contract.functions, function)(*args).call()
        except Exception as e:
            raise ChainUnavailable(f"{function} could not be read: {type(e).__name__}") from e

    def eip3009_nonce_used(self, token: str, authorizer: str, nonce: str) -> bool:
        """Has this ERC-3009 authorization already moved the money?"""
        raw = bytes.fromhex(nonce.removeprefix("0x"))
        return bool(
            self._call(token, _AUTHORIZATION_STATE_ABI, "authorizationState",
                       to_checksum_address(authorizer), raw)
        )

    def permit2_nonce_used(self, owner: str, nonce: int) -> bool:
        """Has this Permit2 permit already been spent? Permit2 keeps unordered
        nonces as a bitmap: word ``nonce >> 8``, bit ``nonce & 0xff``."""
        word = self._call(PERMIT2_ADDRESS, _NONCE_BITMAP_ABI, "nonceBitmap",
                          to_checksum_address(owner), nonce >> 8)
        return bool((int(word) >> (nonce & 0xFF)) & 1)

    def channel_total_claimed(self, channel_id: str) -> int:
        raw = bytes.fromhex(channel_id.removeprefix("0x"))
        result = self._call(BATCH_SETTLEMENT_ADDRESS, BATCH_SETTLEMENT_ABI, "channels", raw)
        return int(result[1])
