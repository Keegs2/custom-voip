"""Credentials of the service: the admin token and per-call control tokens."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Mapping


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_control_token() -> tuple[str, str]:
    """``(token, stored hash)``. 256 random bits; only the hash is kept, and a
    plain SHA-256 is enough for a value nobody can guess."""
    token = secrets.token_urlsafe(32)
    return token, _digest(token)


def bearer(headers: Mapping[str, str]) -> str | None:
    scheme, _, value = headers.get("authorization", "").partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value else None


def token_matches(presented: str | None, stored_hash: str | None) -> bool:
    """Constant time, including when either side is missing."""
    ok = hmac.compare_digest(_digest(presented or ""), stored_hash or _digest(""))
    return ok and presented is not None and stored_hash is not None


def secret_matches(presented: str | None, expected: str) -> bool:
    """Constant time; hashing first hides the length of the expected value."""
    ok = hmac.compare_digest(_digest(presented or ""), _digest(expected))
    return ok and presented is not None
