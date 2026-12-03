"""One read-only question for the chain: how much test USDC an address holds."""
from __future__ import annotations

from eth_utils import to_checksum_address
from web3 import Web3
from x402.mechanisms.evm.default_assets import get_default_asset

_BALANCE_OF_ABI = [
    {
        "type": "function",
        "name": "balanceOf",
        "stateMutability": "view",
        "inputs": [{"name": "account", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    }
]


def usdc_balance(rpc_url: str, network: str, address: str) -> int | None:
    """Atomic units of test USDC, or None when the RPC does not answer."""
    token = get_default_asset(network)["asset"]
    web3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 8}))
    try:
        contract = web3.eth.contract(address=to_checksum_address(token), abi=_BALANCE_OF_ABI)
        return int(contract.functions.balanceOf(to_checksum_address(address)).call())
    except Exception:
        return None
