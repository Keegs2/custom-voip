"""Identifiers of the public API (contract K1).

* account SID  ``AC`` + 32 lower-case hex (``customers.account_sid``)
* call SID     ``CA`` + the FreeSWITCH channel UUID without dashes
* API key      ``crag_live_<prefix>_<secret>``: 12 + 40 characters of
               ``[A-Za-z0-9]``. Only the prefix and ``sha256(secret)`` are
               stored; the key itself exists in the creating response only.
* event id     a UUIDv4 string
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
import uuid
from typing import NamedTuple, Optional

ACCOUNT_SID_RE = re.compile(r"^AC[0-9a-f]{32}\Z")
CALL_SID_RE = re.compile(r"^CA[0-9a-f]{32}\Z")
API_KEY_RE = re.compile(r"^crag_live_([A-Za-z0-9]{12})_([A-Za-z0-9]{40})\Z")
API_KEY_MARKER = "crag_live_"

_KEY_ALPHABET = string.ascii_letters + string.digits

#: Namespace of the event ids the API derives itself, so that every worker
#: derives the SAME id for the same fact and the insert deduplicates them.
_DERIVED_EVENT_NAMESPACE = uuid.UUID("6f0d5c1e-8a53-4c4e-9d0b-5b2f3a1c7e90")


def is_account_sid(value: object) -> bool:
    return isinstance(value, str) and ACCOUNT_SID_RE.match(value) is not None


def is_call_sid(value: object) -> bool:
    return isinstance(value, str) and CALL_SID_RE.match(value) is not None


def new_call_uuid() -> str:
    """The channel UUID the API chooses for a call it places (dashed)."""
    return str(uuid.uuid4())


def call_sid_from_uuid(call_uuid: str) -> str:
    """``CA`` + the channel UUID without dashes. Raises ValueError for
    anything that is not a UUID."""
    return "CA" + uuid.UUID(str(call_uuid)).hex


def call_uuid_from_sid(call_sid: str) -> str:
    """The dashed channel UUID of a call SID. Raises ValueError."""
    if not is_call_sid(call_sid):
        raise ValueError("not a call SID")
    return str(uuid.UUID(call_sid[2:]))


def new_event_id() -> str:
    return str(uuid.uuid4())


def derived_event_id(call_sid: str, fact: str) -> str:
    """The id of an event the API derives from a channel event or decides
    itself (one per call and fact, the same on every worker)."""
    return str(uuid.uuid5(_DERIVED_EVENT_NAMESPACE, f"{call_sid}:{fact}"))


class ParsedKey(NamedTuple):
    prefix: str
    secret: str


def generate_api_key() -> tuple[str, str, str]:
    """A new key: ``(full key, prefix, sha256(secret) hex)``."""
    prefix = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(12))
    secret = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(40))
    return f"{API_KEY_MARKER}{prefix}_{secret}", prefix, hash_secret(secret)


def parse_api_key(value: object) -> Optional[ParsedKey]:
    """The prefix and secret of a well-formed key, or None."""
    if not isinstance(value, str):
        return None
    m = API_KEY_RE.match(value)
    return ParsedKey(m.group(1), m.group(2)) if m else None


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def secret_matches(secret: str, stored_hash: str) -> bool:
    """Constant-time comparison of ``sha256(secret)`` with the stored hash."""
    return hmac.compare_digest(hash_secret(secret), str(stored_hash))
