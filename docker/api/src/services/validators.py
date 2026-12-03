"""Write-time AND use-time validation of customer-supplied values that reach
FreeSWITCH (contract C4, docs/UNIFIED_REMEDIATION_CONTRACTS.md).

A customer's ``voice_url`` / ``status_callback`` / ``webhook_url`` is stored in
the database and later interpolated into an ESL command (``originate {…}``,
``uuid_setvar``) or handed to the voice engine. FreeSWITCH parses ``{a=b,c=d}``
channel-variable blocks, ``${var}`` expansions, quotes and ``|`` separators, so
any of those characters in the value is a command/variable injection. The same
rules are applied twice:

* when the value is WRITTEN (the Pydantic models call these validators), and
* immediately before it is INTERPOLATED (``esl_client`` calls
  :func:`assert_esl_safe_url` / :func:`assert_esl_token`), because rows written
  before this validation existed are still in the table.

Everything here is a pure function (no DB, no FastAPI) so it is unit-testable.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlsplit

#: Characters never allowed in a URL that reaches FreeSWITCH. The contract
#: names ``, { } ' " ` |``; ``$`` ``[`` ``]`` ``\`` ``<`` ``>`` are refused as
#: well because FreeSWITCH expands ``${var}`` / ``$${var}`` and dial strings
#: treat ``[...]`` as per-leg variables. All whitespace and control characters
#: are refused separately.
FORBIDDEN_URL_CHARS = frozenset(",{}'\"`|$[]\\<>")

_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20\x7f-\x9f  ]")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+\Z")

MAX_URL_LENGTH = 2048

#: Token allowed as a bare ESL variable value (traffic grade, carrier name …).
_ESL_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-+:@/]{1,128}\Z")
#: A FreeSWITCH channel uuid / our call id.
_UUID_RE = re.compile(r"^[A-Za-z0-9\-]{1,64}\Z")
_DIGITS_RE = re.compile(r"^[0-9]+\Z")


class UnsafeValueError(ValueError):
    """A value failed the C4 character/shape rules."""


def validate_callback_url(value: Optional[str], field: str = "url", *,
                          required: bool = False) -> Optional[str]:
    """Validate an http(s) URL that will reach FreeSWITCH.

    Returns the stripped URL, or None for an empty optional value. Raises
    :class:`UnsafeValueError` (a ``ValueError``, so Pydantic turns it into a
    422) when the value is not a clean http(s) URL.
    """
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if required:
            raise UnsafeValueError(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise UnsafeValueError(f"{field} must be a string")
    v = value.strip()
    if len(v) > MAX_URL_LENGTH:
        raise UnsafeValueError(f"{field} is too long (max {MAX_URL_LENGTH} characters)")
    if _CONTROL_OR_SPACE_RE.search(v):
        raise UnsafeValueError(f"{field} must not contain whitespace or control characters")
    bad = sorted(set(v) & FORBIDDEN_URL_CHARS)
    if bad:
        raise UnsafeValueError(
            f"{field} contains characters that are not allowed: {' '.join(bad)}"
        )
    try:
        parts = urlsplit(v)
    except ValueError:
        raise UnsafeValueError(f"{field} is not a valid URL")
    if parts.scheme not in ("http", "https"):
        raise UnsafeValueError(f"{field} must be an http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise UnsafeValueError(f"{field} must not contain credentials")
    hostname = parts.hostname or ""
    if not hostname or not _HOST_RE.match(hostname) or hostname.startswith((".", "-")):
        raise UnsafeValueError(f"{field} must have a valid host")
    try:
        parts.port  # noqa: B018 — raises ValueError on a non-numeric/oversized port
    except ValueError:
        raise UnsafeValueError(f"{field} has an invalid port")
    return v


def is_safe_callback_url(value: Optional[str]) -> bool:
    """Non-raising form of :func:`validate_callback_url` for a required URL."""
    try:
        return validate_callback_url(value, required=True) is not None
    except UnsafeValueError:
        return False


def assert_esl_safe_url(value: Optional[str], field: str = "url") -> str:
    """Use-time check: return ``value`` if it may be interpolated into an ESL
    command, '' for an empty value; raise :class:`UnsafeValueError` otherwise."""
    return validate_callback_url(value, field) or ""


def assert_esl_token(value, field: str = "value") -> str:
    """Use-time check for a bare token interpolated into an ESL variable block
    (no spaces, commas, braces, quotes, ``$`` …)."""
    v = "" if value is None else str(value)
    if not _ESL_TOKEN_RE.match(v):
        raise UnsafeValueError(f"{field} contains characters that are not allowed")
    return v


def assert_esl_uuid(value, field: str = "uuid") -> str:
    v = "" if value is None else str(value)
    if not _UUID_RE.match(v):
        raise UnsafeValueError(f"{field} is not a valid call id")
    return v


def assert_digits(value, field: str = "value", *, max_len: int = 32) -> str:
    """Digits only (member ids, extension numbers)."""
    v = "" if value is None else str(value)
    if not _DIGITS_RE.match(v) or len(v) > max_len:
        raise UnsafeValueError(f"{field} must be digits only")
    return v


#: Characters that must never appear in customer TEXT rendered into TwiML that
#: FreeSWITCH executes (prompt text, menu labels). Mirrors the telephony-side
#: sanitizer: ``$ { } ` | [ ]`` plus CR / LF / NUL.
FORBIDDEN_TEXT_CHARS = frozenset("${}`|[]\r\n\x00")


def validate_flow_text(value: Optional[str], field: str = "text", *,
                       max_len: int = 4000) -> Optional[str]:
    """Validate a customer text value of a hosted call flow (a ``<Say>`` body,
    a label). Returns the value unchanged; raises :class:`UnsafeValueError`."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise UnsafeValueError(f"{field} must be text")
    if len(value) > max_len:
        raise UnsafeValueError(f"{field} is too long (max {max_len} characters)")
    bad = sorted(set(value) & FORBIDDEN_TEXT_CHARS)
    if bad:
        shown = " ".join(repr(c)[1:-1] for c in bad)
        raise UnsafeValueError(f"{field} contains characters that are not allowed: {shown}")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
        raise UnsafeValueError(f"{field} contains control characters")
    return value
