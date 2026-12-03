#!/usr/bin/env python3
"""Show the test ETH and test USDC of an address on Base Sepolia. Read-only.

    python tools/balances.py 0xYourAddress [--rpc-url https://sepolia.base.org]
"""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal

from eth_utils import is_address, to_checksum_address
from web3 import Web3
from x402.mechanisms.evm.constants import ERC20_ALLOWANCE_ABI, PERMIT2_ADDRESS
from x402.mechanisms.evm.default_assets import get_default_asset

NETWORK = "eip155:84532"
CHAIN_ID = 84532
DEFAULT_RPC_URL = "https://sepolia.base.org"
_BALANCE_OF_ABI = [
    {
        "type": "function",
        "name": "balanceOf",
        "stateMutability": "view",
        "inputs": [{"name": "account", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    }
]


def connect(rpc_url: str) -> Web3:
    """A connection that is known to be Base Sepolia, or an error."""
    web3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 15}))
    chain_id = web3.eth.chain_id
    if chain_id != CHAIN_ID:
        raise SystemExit(f"{rpc_url} is chain {chain_id}, not Base Sepolia ({CHAIN_ID}). Refusing.")
    return web3


def read(web3: Web3, address: str) -> dict[str, int]:
    token = to_checksum_address(get_default_asset(NETWORK)["asset"])
    owner = to_checksum_address(address)
    usdc = web3.eth.contract(address=token, abi=_BALANCE_OF_ABI + ERC20_ALLOWANCE_ABI)
    return {
        "eth_wei": web3.eth.get_balance(owner),
        "usdc_atomic": usdc.functions.balanceOf(owner).call(),
        "permit2_allowance_atomic": usdc.functions.allowance(
            owner, to_checksum_address(PERMIT2_ADDRESS)).call(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test ETH and test USDC of an address on Base Sepolia.")
    parser.add_argument("address")
    parser.add_argument("--rpc-url", default=DEFAULT_RPC_URL)
    args = parser.parse_args(argv)
    if not is_address(args.address):
        print("not a 0x address", file=sys.stderr)
        return 2
    values = read(connect(args.rpc_url), args.address)
    print(f"address:           {to_checksum_address(args.address)}")
    print(f"test ETH:          {Decimal(values['eth_wei']) / Decimal(10**18):f}")
    print(f"test USDC:         {Decimal(values['usdc_atomic']) / Decimal(10**6):f}")
    print(f"Permit2 allowance: {Decimal(values['permit2_allowance_atomic']) / Decimal(10**6):f} USDC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
