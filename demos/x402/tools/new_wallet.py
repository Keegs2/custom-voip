#!/usr/bin/env python3
"""Make a throwaway TEST wallet for the x402 demo.

    python tools/new_wallet.py --key-file ./agent.key

Prints the wallet's address. The private key is written ONLY to the file you
name, readable by you alone (mode 0600), and is never printed. An existing
file is never overwritten. Use the wallet on Base Sepolia only; never send
real funds to it.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from eth_account import Account


def create(key_file: Path) -> str:
    """Write a new key to ``key_file`` (0600, must not exist) and return the address."""
    account = Account.create()
    descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(account.key.hex().removeprefix("0x") + "\n")
    os.chmod(key_file, 0o600)       # the mode above is subject to the umask only downwards; be explicit
    return account.address


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make a throwaway Base Sepolia test wallet.")
    parser.add_argument("--key-file", required=True, type=Path,
                        help="where to write the private key (must not exist yet)")
    args = parser.parse_args(argv)
    try:
        address = create(args.key_file)
    except FileExistsError:
        print(f"{args.key_file} already exists; choose another path.", file=sys.stderr)
        return 1
    print(f"address:  {address}")
    print(f"key file: {args.key_file} (mode 0600; keep it out of git)")
    print("To put the key in demos/x402/.env without showing it on screen (the agent's wallet")
    print("is X402_AGENT_PRIVATE_KEY, the seller's claim signer is X402_RECEIVER_AUTHORIZER_KEY):")
    print(f"  printf 'X402_AGENT_PRIVATE_KEY=%s\\n' \"$(cat {args.key_file})\" >> .env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
