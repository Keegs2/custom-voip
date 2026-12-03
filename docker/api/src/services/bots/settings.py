"""Build-a-Bot environment (contract B1, B8, B9).

Every value is read when it is needed (never cached at import), so an operator
fixing the environment and the tests both see the current value. An EMPTY
value is treated exactly like an unset one, and every setting has a safe
default: the product is off, email is off.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


def env_str(name: str, default: str = "") -> str:
    """The stripped value of ``name``; ``default`` when unset or blank."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    """An integer setting clamped to ``lo..hi``; ``default`` when unset/invalid."""
    raw = env_str(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, value))


def env_flag(name: str, default: bool) -> bool:
    """A true/false setting for the transport options (``SMTP_STARTTLS``)."""
    raw = env_str(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# B1 / B9
# ---------------------------------------------------------------------------
def bots_enabled() -> bool:
    """``BOTS_ENABLED`` — only exactly ``true`` enables the product."""
    return os.getenv("BOTS_ENABLED") == "true"


def transcript_retention_days() -> int:
    """``BOTS_TRANSCRIPT_RETENTION_DAYS`` (default 90, 1..3650)."""
    return env_int("BOTS_TRANSCRIPT_RETENTION_DAYS", 90, lo=1, hi=3650)


def outbound_concurrency() -> int:
    """``BOTS_OUTBOUND_CONCURRENCY`` — calls at once per customer (default 2, 1..50)."""
    return env_int("BOTS_OUTBOUND_CONCURRENCY", 2, lo=1, hi=50)


# ---------------------------------------------------------------------------
# B8 — email
# ---------------------------------------------------------------------------
def collections_email_to() -> list[str]:
    """``BOTS_COLLECTIONS_EMAIL_TO`` — comma list; empty = the platform admins."""
    raw = env_str("BOTS_COLLECTIONS_EMAIL_TO")
    return [part.strip() for part in raw.split(",") if part.strip()]


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    username: str
    password: str
    sender: str
    starttls: bool


def smtp_settings() -> Optional[SmtpSettings]:
    """The SMTP transport, or None when ``SMTP_HOST`` is unset (email off).

    ``SMTP_FROM`` falls back to ``SMTP_USERNAME``; with neither there is no
    usable sender and email counts as not configured."""
    host = env_str("SMTP_HOST")
    if not host:
        return None
    username = env_str("SMTP_USERNAME")
    sender = env_str("SMTP_FROM") or username
    if not sender:
        return None
    return SmtpSettings(
        host=host,
        port=env_int("SMTP_PORT", 587, lo=1, hi=65535),
        username=username,
        password=os.getenv("SMTP_PASSWORD") or "",
        sender=sender,
        starttls=env_flag("SMTP_STARTTLS", True),
    )


def email_configured() -> bool:
    return smtp_settings() is not None
