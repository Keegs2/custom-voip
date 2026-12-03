#!/usr/bin/env python3
"""The one approval the demo can need, and normally does not.

A capped call is paid with the ``upto`` scheme, which moves test USDC through
the Permit2 contract. Permit2 must be allowed to spend the payer's USDC. The
public test facilitator offers gas sponsoring (``eip2612GasSponsoring``): the
agent then signs that permission off-chain with each payment and the
facilitator submits it, so NO transaction and NO test ETH are needed.

This tool is the fallback for a facilitator that does not sponsor:

    python tools/permit2_allowance.py 0xAgentAddress                 # show it
    python tools/permit2_allowance.py 0xAgentAddress --approve --key-file ./agent.key

``--approve`` sends one ``approve`` transaction from the wallet in the key
file, on Base Sepolia only (the chain id is checked first), and needs a
little test ETH for gas. The key is read from the file and never printed.
"""
from __future__ import annotations

import argparse
import stat
import sys
from decimal import Decimal
from pathlib import Path

from eth_account import Account
from eth_utils import is_address, to_checksum_address
from x402.mechanisms.evm.constants import PERMIT2_ADDRESS
from x402.mechanisms.evm.default_assets import get_default_asset

from balances import CHAIN_ID, DEFAULT_RPC_URL, NETWORK, connect, read

_APPROVE_ABI = [
    {
        "type": "function",
        "name": "approve",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "spender", "type": "address"}, {"name": "amount", "type": "uint256"}],
        "outputs": [{"name": "", "type": "bool"}],
    }
]


def load_key(key_file: Path) -> Account:
    mode = stat.S_IMODE(key_file.stat().st_mode)
    if mode & 0o077:
        raise SystemExit(f"{key_file} is readable by others (mode {mode:o}); run: chmod 600 {key_file}")
    return Account.from_key(key_file.read_text().strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show or grant Permit2's USDC allowance (Base Sepolia).")
    parser.add_argument("address")
    parser.add_argument("--rpc-url", default=DEFAULT_RPC_URL)
    parser.add_argument("--approve", action="store_true", help="send the approve transaction")
    parser.add_argument("--key-file", type=Path, help="private key file of the address (for --approve)")
    parser.add_argument("--amount-usd", default="100", help="allowance to grant (default 100)")
    args = parser.parse_args(argv)
    if not is_address(args.address):
        print("not a 0x address", file=sys.stderr)
        return 2
    owner = to_checksum_address(args.address)
    web3 = connect(args.rpc_url)
    allowance = read(web3, owner)["permit2_allowance_atomic"]
    print(f"Permit2 allowance of {owner}: {Decimal(allowance) / Decimal(10**6):f} USDC")
    if not args.approve:
        return 0

    if args.key_file is None:
        print("--approve needs --key-file", file=sys.stderr)
        return 2
    account = load_key(args.key_file)
    if account.address != owner:
        print("the key file does not belong to that address", file=sys.stderr)
        return 2
    amount = int(Decimal(args.amount_usd) * 10**6)
    token = web3.eth.contract(
        address=to_checksum_address(get_default_asset(NETWORK)["asset"]), abi=_APPROVE_ABI)
    transaction = token.functions.approve(to_checksum_address(PERMIT2_ADDRESS), amount).build_transaction({
        "from": owner, "chainId": CHAIN_ID, "nonce": web3.eth.get_transaction_count(owner),
    })
    signed = account.sign_transaction(transaction)
    tx_hash = web3.eth.send_raw_transaction(signed.raw_transaction)
    print(f"approve sent: https://sepolia.basescan.org/tx/{web3.to_hex(tx_hash)}")
    receipt = web3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
    print("confirmed" if receipt["status"] == 1 else "REVERTED")
    return 0 if receipt["status"] == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
