"""Every environment variable of the x402 demo, in one place.

ORCHESTRATOR-OWNED. No team edits this file or reads ``os.environ`` itself;
ask for a new setting instead. ``Settings.from_env()`` is the only reader.

Safety rules enforced here, before anything starts:

* Test network only. Anything but Base Sepolia refuses to start: real money
  needs counsel sign-off first (docs/PAYMENTS_SYSTEM_DESIGN.md, section 1).
* Real phone calls (``X402_CALL_DRIVER=esl``) need an explicit destination
  allow-list, so a public pay-per-call endpoint can never be used to dial
  arbitrary numbers.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping

from .contracts import ATOMIC_PER_USD

BASE_SEPOLIA = "eip155:84532"
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
_E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")
_PRIVATE_KEY = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")


class SettingsError(RuntimeError):
    """A setting is missing or unsafe. The message names the variable only,
    never its value."""


def usd_to_atomic(value: str | Decimal) -> int:
    """Exact decimal USD -> atomic units. Rejects more than 6 decimal places."""
    try:
        d = Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError("not a decimal amount") from e
    scaled = d * ATOMIC_PER_USD
    if d < 0 or scaled != scaled.to_integral_value():
        raise ValueError("amount must be non-negative with at most 6 decimal places")
    return int(scaled)


def atomic_to_usd(amount: int) -> str:
    """Atomic units -> a plain decimal string with 6 places, e.g. ``"0.060000"``."""
    sign = "-" if amount < 0 else ""
    whole, frac = divmod(abs(int(amount)), ATOMIC_PER_USD)
    return f"{sign}{whole}.{frac:06d}"


@dataclass(frozen=True)
class Settings:
    # --- payments -----------------------------------------------------------
    network: str                    # X402_NETWORK (only eip155:84532)
    facilitator_url: str            # X402_FACILITATOR_URL
    pay_to: str                     # X402_PAY_TO: the seller's receiving address
    receiver_authorizer_key: str | None  # X402_RECEIVER_AUTHORIZER_KEY (test key; batch-settlement)
    rpc_url: str                    # X402_RPC_URL: Base Sepolia JSON-RPC (read-only uses)
    public_url: str                 # X402_PUBLIC_URL: base of resource URLs in challenges
    topup_amounts: tuple[int, ...]  # X402_TOPUP_AMOUNTS_USD, atomic
    billing_run_seconds: int        # X402_BILLING_RUN_SECONDS (0 = manual only)
    # --- service ------------------------------------------------------------
    data_dir: Path                  # X402_DATA_DIR
    admin_token: str                # X402_ADMIN_TOKEN (>= 24 chars)
    agent_url: str                  # X402_AGENT_URL: the agent's control API, proxied under /v1/admin/agent
    web_dir: Path | None            # X402_WEB_DIR: built page, served at /
    rates_file: Path | None         # X402_RATES_FILE (None = the packaged rates.json)
    # --- calls --------------------------------------------------------------
    call_driver: str                # X402_CALL_DRIVER: simulated | esl
    max_call_seconds: int           # X402_MAX_CALL_SECONDS
    ring_timeout_seconds: int       # X402_RING_TIMEOUT_SECONDS
    max_concurrent_calls: int       # X402_MAX_CONCURRENT_CALLS
    open_initial_seconds: int       # X402_OPEN_INITIAL_SECONDS: first paid block of an open call
    open_extend_seconds: int        # X402_OPEN_EXTEND_SECONDS: each later paid block
    open_max_lead_seconds: int      # X402_OPEN_MAX_LEAD_SECONDS: how far ahead a block may be bought
    open_grace_seconds: int         # X402_OPEN_GRACE_SECONDS: slack before a lapsed call is cut
    open_min_deposit: int           # X402_OPEN_MIN_DEPOSIT_USD, atomic
    # --- real calls over ESL (X402_CALL_DRIVER=esl) ---------------------------
    esl_host: str                   # X402_ESL_HOST
    esl_port: int                   # X402_ESL_PORT
    esl_password: str               # X402_ESL_PASSWORD
    esl_sbc_proxy: str              # X402_ESL_SBC_PROXY: host:port the bridge goes through
    esl_caller_id: str              # X402_ESL_CALLER_ID: E.164 the calls are placed from
    esl_customer_id: int | None     # X402_ESL_CUSTOMER_ID: sandbox customer the CDR belongs to
    allowed_destinations: tuple[str, ...]  # X402_ALLOWED_DESTINATIONS: E.164 list

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return (e.get(name) or default).strip()

        def integer(name: str, default: int, lo: int, hi: int) -> int:
            raw = get(name, str(default))
            try:
                v = int(raw)
            except ValueError as ex:
                raise SettingsError(f"{name} must be a whole number") from ex
            if not lo <= v <= hi:
                raise SettingsError(f"{name} must be between {lo} and {hi}")
            return v

        def usd(name: str, default: str) -> int:
            try:
                return usd_to_atomic(get(name, default))
            except ValueError as ex:
                raise SettingsError(f"{name} must be a dollar amount with at most 6 decimals") from ex

        network = get("X402_NETWORK", BASE_SEPOLIA)
        if network != BASE_SEPOLIA:
            raise SettingsError(
                "X402_NETWORK must be eip155:84532 (Base Sepolia). This demo is test-network only."
            )

        pay_to = get("X402_PAY_TO")
        if not _ADDRESS.match(pay_to):
            raise SettingsError("X402_PAY_TO must be a 0x address (the seller's test wallet)")

        key = get("X402_RECEIVER_AUTHORIZER_KEY") or None
        if key is not None and not _PRIVATE_KEY.match(key):
            raise SettingsError("X402_RECEIVER_AUTHORIZER_KEY must be a 32-byte hex key")

        admin_token = get("X402_ADMIN_TOKEN")
        if len(admin_token) < 24:
            raise SettingsError("X402_ADMIN_TOKEN must be at least 24 characters")

        try:
            topups = tuple(
                usd_to_atomic(p) for p in get("X402_TOPUP_AMOUNTS_USD", "1,5,10").split(",") if p.strip()
            )
        except ValueError as ex:
            raise SettingsError("X402_TOPUP_AMOUNTS_USD must be a comma list of dollar amounts") from ex
        if not topups or any(t <= 0 for t in topups):
            raise SettingsError("X402_TOPUP_AMOUNTS_USD must list at least one positive amount")

        driver = get("X402_CALL_DRIVER", "simulated")
        if driver not in ("simulated", "esl"):
            raise SettingsError("X402_CALL_DRIVER must be simulated or esl")

        allowed = tuple(p.strip() for p in get("X402_ALLOWED_DESTINATIONS").split(",") if p.strip())
        if any(not _E164.match(a) for a in allowed):
            raise SettingsError("X402_ALLOWED_DESTINATIONS must be a comma list of E.164 numbers")

        esl_customer_raw = get("X402_ESL_CUSTOMER_ID")
        try:
            esl_customer_id = int(esl_customer_raw) if esl_customer_raw else None
        except ValueError as ex:
            raise SettingsError("X402_ESL_CUSTOMER_ID must be a whole number") from ex

        esl_caller_id = get("X402_ESL_CALLER_ID")
        if driver == "esl":
            if not allowed:
                raise SettingsError(
                    "X402_ALLOWED_DESTINATIONS is required with X402_CALL_DRIVER=esl "
                    "(real calls only go to numbers you list)"
                )
            for name in ("X402_ESL_HOST", "X402_ESL_PASSWORD", "X402_ESL_SBC_PROXY"):
                if not get(name):
                    raise SettingsError(f"{name} is required with X402_CALL_DRIVER=esl")
            if not _E164.match(esl_caller_id):
                raise SettingsError("X402_ESL_CALLER_ID must be an E.164 number with X402_CALL_DRIVER=esl")
            if esl_customer_id is None:
                raise SettingsError("X402_ESL_CUSTOMER_ID is required with X402_CALL_DRIVER=esl")

        web_dir = get("X402_WEB_DIR")
        rates_file = get("X402_RATES_FILE")

        s = cls(
            network=network,
            facilitator_url=get("X402_FACILITATOR_URL", "https://x402.org/facilitator").rstrip("/"),
            pay_to=pay_to,
            receiver_authorizer_key=key,
            rpc_url=get("X402_RPC_URL", "https://sepolia.base.org"),
            public_url=get("X402_PUBLIC_URL", "http://localhost:8402").rstrip("/"),
            topup_amounts=topups,
            billing_run_seconds=integer("X402_BILLING_RUN_SECONDS", 300, 0, 86400),
            data_dir=Path(get("X402_DATA_DIR", "./data")),
            admin_token=admin_token,
            agent_url=get("X402_AGENT_URL", "http://localhost:8403").rstrip("/"),
            web_dir=Path(web_dir) if web_dir else None,
            rates_file=Path(rates_file) if rates_file else None,
            call_driver=driver,
            max_call_seconds=integer("X402_MAX_CALL_SECONDS", 600, 6, 3600),
            ring_timeout_seconds=integer("X402_RING_TIMEOUT_SECONDS", 30, 5, 60),
            max_concurrent_calls=integer("X402_MAX_CONCURRENT_CALLS", 2, 1, 20),
            open_initial_seconds=integer("X402_OPEN_INITIAL_SECONDS", 30, 6, 600),
            open_extend_seconds=integer("X402_OPEN_EXTEND_SECONDS", 30, 6, 600),
            open_max_lead_seconds=integer("X402_OPEN_MAX_LEAD_SECONDS", 60, 6, 600),
            open_grace_seconds=integer("X402_OPEN_GRACE_SECONDS", 3, 0, 30),
            open_min_deposit=usd("X402_OPEN_MIN_DEPOSIT_USD", "1"),
            esl_host=get("X402_ESL_HOST"),
            esl_port=integer("X402_ESL_PORT", 8021, 1, 65535),
            esl_password=get("X402_ESL_PASSWORD"),
            esl_sbc_proxy=get("X402_ESL_SBC_PROXY"),
            esl_caller_id=esl_caller_id,
            esl_customer_id=esl_customer_id,
            allowed_destinations=allowed,
        )
        return s

    def __repr__(self) -> str:  # never print secrets
        return (
            f"Settings(network={self.network!r}, call_driver={self.call_driver!r}, "
            f"public_url={self.public_url!r}, data_dir={str(self.data_dir)!r})"
        )


@dataclass(frozen=True)
class AgentSettings:
    """The buyer side (demos/x402/agent). Separate process, separate wallet."""

    private_key: str                # X402_AGENT_PRIVATE_KEY (TEST wallet only)
    service_url: str                # X402_SERVICE_URL
    admin_token: str                # X402_ADMIN_TOKEN (to post its events and guard its control API)
    network: str                    # X402_NETWORK (only eip155:84532)
    rpc_url: str                    # X402_RPC_URL
    max_deposit: int                # X402_AGENT_MAX_DEPOSIT_USD, atomic: most it will put in a channel
    max_payment: int                # X402_AGENT_MAX_PAYMENT_USD, atomic: most it will sign for one request
    port: int                       # X402_AGENT_PORT
    data_dir: Path                  # X402_AGENT_DATA_DIR

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AgentSettings":
        e = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return (e.get(name) or default).strip()

        network = get("X402_NETWORK", BASE_SEPOLIA)
        if network != BASE_SEPOLIA:
            raise SettingsError("X402_NETWORK must be eip155:84532 (Base Sepolia)")
        key = get("X402_AGENT_PRIVATE_KEY")
        if not _PRIVATE_KEY.match(key):
            raise SettingsError("X402_AGENT_PRIVATE_KEY must be a 32-byte hex key (a TEST wallet)")
        admin_token = get("X402_ADMIN_TOKEN")
        if len(admin_token) < 24:
            raise SettingsError("X402_ADMIN_TOKEN must be at least 24 characters")
        try:
            max_deposit = usd_to_atomic(get("X402_AGENT_MAX_DEPOSIT_USD", "2"))
            max_payment = usd_to_atomic(get("X402_AGENT_MAX_PAYMENT_USD", "10"))
            port = int(get("X402_AGENT_PORT", "8403"))
        except ValueError as ex:
            raise SettingsError("X402_AGENT_MAX_DEPOSIT_USD / _MAX_PAYMENT_USD / _PORT are not valid") from ex
        return cls(
            private_key=key,
            service_url=get("X402_SERVICE_URL", "http://localhost:8402").rstrip("/"),
            admin_token=admin_token,
            network=network,
            rpc_url=get("X402_RPC_URL", "https://sepolia.base.org"),
            max_deposit=max_deposit,
            max_payment=max_payment,
            port=port,
            data_dir=Path(get("X402_AGENT_DATA_DIR", "./agent-data")),
        )

    def __repr__(self) -> str:
        return f"AgentSettings(service_url={self.service_url!r}, network={self.network!r})"
