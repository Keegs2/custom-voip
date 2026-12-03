"""Shared-secret authentication for FreeSWITCH → API endpoints (contract C2).

The media/CDR/voicemail/recording ingest endpoints, the hosted call-flow
webhook and the mod_xml_curl directory are JWT-EXEMPT in the auth middleware
because FreeSWITCH calls them without a user token. They are authenticated with
one shared secret instead.

CONTRACT (shared with the FreeSWITCH/Lua side, docs/UNIFIED_REMEDIATION_CONTRACTS.md C2):
  * The API reads the secret from env ``INGEST_SHARED_SECRET``.
  * FreeSWITCH sends it on every FS → API HTTP call as the header
    ``X-Ingest-Secret``. The two modules that cannot add a header —
    mod_xml_curl (directory) and mod_json_cdr (CDR ingest) — send it as the
    HTTP Basic password of the user ``freeswitch``. Both forms are accepted
    by :func:`ingest_secret_ok`.
  * Comparison is constant-time (:func:`hmac.compare_digest`).
  * FAIL CLOSED: when ``INGEST_SHARED_SECRET`` is unset or shorter than
    :data:`MIN_SECRET_CHARS` characters, EVERY protected route answers 503.
    There is no "dev mode" that lets unauthenticated calls in.
  * The secret (and any provided header value) is never logged and never
    returned in a REST response body.

Two ways to use it:

    # 1. dependency (new routes)
    @router.post("/x", dependencies=[Depends(require_ingest_secret)])

    # 2. inline (existing handlers that build their own response)
    if not ingest_secret_ok(request):
        return ingest_auth_error()      # 503 unconfigured / 401 wrong secret
"""
from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.responses import ORJSONResponse

logger = logging.getLogger(__name__)

#: Header FreeSWITCH sends the shared secret in.
INGEST_SECRET_HEADER = "X-Ingest-Secret"

#: HTTP Basic username FreeSWITCH presents where it cannot send a custom
#: header: mod_xml_curl (the directory) and mod_json_cdr (CDR ingest).
INGEST_BASIC_USER = "freeswitch"

#: Minimum usable length of INGEST_SHARED_SECRET (contract C2).
MIN_SECRET_CHARS = 32

_logged_unconfigured = False


def ingest_secret() -> Optional[str]:
    """The configured ingest secret, or None when it is unset or too short.

    Read from the environment on every call (cheap) so a test or an operator
    fixing the environment never sees a stale import-time copy."""
    value = os.getenv("INGEST_SHARED_SECRET", "") or ""
    if len(value) < MIN_SECRET_CHARS:
        return None
    return value


def ingest_secret_configured() -> bool:
    """True iff INGEST_SHARED_SECRET is set and long enough to be used."""
    return ingest_secret() is not None


def secret_matches(provided: Optional[str]) -> bool:
    """Constant-time compare of ``provided`` with the configured secret.

    False when the secret is not configured (fail closed) or ``provided`` is
    missing. Compares bytes so a non-ASCII value is a clean mismatch, never a
    TypeError."""
    secret = ingest_secret()
    if secret is None or not provided:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8", "surrogateescape"),
        secret.encode("utf-8", "surrogateescape"),
    )


def _log_unconfigured(path: str) -> None:
    global _logged_unconfigured
    if not _logged_unconfigured:
        logger.error(
            "INGEST_SHARED_SECRET is unset or shorter than %d characters — "
            "rejecting FreeSWITCH call to %s with 503 (fail closed). Set the "
            "same value for the API and FreeSWITCH.",
            MIN_SECRET_CHARS, path,
        )
        _logged_unconfigured = True


def basic_secret_matches(authorization: Optional[str]) -> bool:
    """True iff ``authorization`` is ``Basic`` for user ``freeswitch`` with the
    ingest secret as the password (constant time, both parts always compared).

    This is the form mod_xml_curl and mod_json_cdr send: neither module can add
    a custom header. False when the secret is not configured (fail closed) or
    the header is missing or malformed."""
    if not authorization:
        return False
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != "basic" or not encoded.strip():
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    user_ok = hmac.compare_digest(
        username.encode("utf-8"), INGEST_BASIC_USER.encode("utf-8"),
    )
    pass_ok = secret_matches(password)
    return user_ok and pass_ok


def ingest_secret_ok(request) -> bool:
    """True iff the request proves it is FreeSWITCH, in either accepted form:

    * the ``X-Ingest-Secret`` header (Lua / curl callers), or
    * ``Authorization: Basic`` for user ``freeswitch`` with the secret as the
      password (mod_json_cdr, mod_xml_curl).

    False when the secret is not configured (fail closed) or neither form is
    present and correct. Pair with :func:`ingest_auth_error`."""
    if not ingest_secret_configured():
        _log_unconfigured(getattr(getattr(request, "url", None), "path", "?"))
        return False
    headers = request.headers
    if secret_matches(headers.get(INGEST_SECRET_HEADER)):
        return True
    return basic_secret_matches(headers.get("authorization"))


#: Query parameter a FreeSWITCH media WebSocket may carry the secret in
#: (mod_audio_stream cannot set a header on every build).
WS_SECRET_PARAM = "k"


def ws_ingest_secret_ok(websocket) -> bool:
    """Constant-time check of the ingest secret on a FreeSWITCH media
    WebSocket (``/ws/media/{uuid}``). The ``X-Ingest-Secret`` header is
    preferred (keeps the secret out of access logs); the ``k`` query parameter
    is the fallback. Fail closed when the secret is not configured."""
    if not ingest_secret_configured():
        _log_unconfigured(getattr(getattr(websocket, "url", None), "path", "?"))
        return False
    provided = (websocket.headers.get("x-ingest-secret")
                or websocket.query_params.get(WS_SECRET_PARAM) or "")
    return secret_matches(provided)


def ingest_auth_error() -> ORJSONResponse:
    """Response for a rejected FreeSWITCH call.

    * 503 when the API has no usable secret configured (fail closed).
    * 401 when the header is missing or wrong.

    This does NOT violate the "always 200 to avoid FS retry storms" rule for
    /cdrs/ingest: that rule covers PROCESSING errors (FS sent valid data, we
    ack). A caller without the secret is not the trusted FreeSWITCH.
    """
    if not ingest_secret_configured():
        return ORJSONResponse(
            status_code=503,
            content={"status": "error", "detail": "ingest authentication is not configured"},
        )
    return ORJSONResponse(
        status_code=401,
        content={"status": "error", "detail": "invalid or missing ingest secret"},
    )


async def require_ingest_secret(request: Request) -> None:
    """FastAPI dependency form: 503 when unconfigured, 401 when wrong."""
    if ingest_secret_ok(request):
        return
    if not ingest_secret_configured():
        raise HTTPException(status_code=503, detail="ingest authentication is not configured")
    raise HTTPException(status_code=401, detail="invalid or missing ingest secret")
