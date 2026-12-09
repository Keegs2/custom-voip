"""Webhook signing for Programmable Voice (contract K5) and the customer's
signing secrets (contract K6, ``/v2/signing-secrets``).

Every request the platform sends to a customer URL carries both headers:

* ``X-Revup-Signature`` — the legacy scheme (``services/webhook_signing.py``,
  ``docs/WEBHOOK_SIGNING.md``), computed with the newest secret.
* ``X-Crag-Signature: t=<unix seconds>,v1=<hex>[,v1=<hex>]`` — one ``v1`` per
  unretired secret, newest first, each
  ``HMAC-SHA256(secret, "<t>." + payload)`` in lower-case hex. ``payload`` is
  the exact request body for POST and the exact request URL for GET.

The FreeSWITCH engine implements the same scheme in Lua. Both sides are tested
against ``tests/fixtures/pv_signature_vectors.json``.

A secret value leaves this module only twice: in the return value of
:func:`create_secret` (shown to the customer once) and in
:func:`active_secrets` (for the signer). It is never logged.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Mapping, Optional, Sequence

from services.webhook_signing import SIGNATURE_HEADER as REVUP_SIGNATURE_HEADER
from services.webhook_signing import compute_signature, generate_secret

CRAG_SIGNATURE_HEADER = "X-Crag-Signature"
EVENT_ID_HEADER = "X-Crag-Event-Id"
CALL_SID_HEADER = "X-Crag-Call-Sid"

#: A customer may hold this many unretired secrets (the old and the new one
#: during a rotation).
MAX_ACTIVE_SECRETS = 2


def crag_signature(secrets: Sequence[str], t: int, payload: bytes) -> str:
    """The ``X-Crag-Signature`` value for ``payload`` at unix time ``t``."""
    prefix = f"{int(t)}.".encode("ascii")
    parts = [f"t={int(t)}"]
    for secret in secrets:
        digest = hmac.new(secret.encode("utf-8"), prefix + payload, hashlib.sha256)
        parts.append(f"v1={digest.hexdigest()}")
    return ",".join(parts)


def signature_headers(
    secrets: Sequence[str],
    *,
    method: str,
    url: str,
    body: bytes,
    params: Mapping[str, str],
    t: int,
) -> dict[str, str]:
    """Both signature headers for one outbound request.

    ``secrets`` are the customer's unretired secrets, newest first; with none
    the request goes out unsigned and the result is empty. ``url`` is the URL
    exactly as sent (for GET, including the query string) and ``params`` are
    the decoded form fields of ``body`` (ignored for GET).
    """
    if not secrets:
        return {}
    if method.upper() == "GET":
        payload, legacy_params = url.encode("utf-8"), {}
    else:
        payload, legacy_params = body, params
    return {
        REVUP_SIGNATURE_HEADER: compute_signature(secrets[0], url, legacy_params),
        CRAG_SIGNATURE_HEADER: crag_signature(secrets, t, payload),
    }


# ---------------------------------------------------------------------------
# Signing secrets (pv_signing_secrets, script 50)
# ---------------------------------------------------------------------------

class SecretRuleError(Exception):
    """A lifecycle rule refused the change. ``code`` is the API error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _public(row: Mapping) -> dict:
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
        "last4": row["last4"],
    }


_PUBLIC_COLUMNS = "id, created_at, retired_at, right(secret, 4) AS last4"


async def active_secrets(conn, customer_id: int) -> list[str]:
    """The customer's unretired secrets, newest first (for the signer only)."""
    rows = await conn.fetch(
        """SELECT secret FROM pv_signing_secrets
            WHERE customer_id = $1::int AND retired_at IS NULL
            ORDER BY created_at DESC, id DESC""",
        customer_id)
    return [r["secret"] for r in rows]


async def list_secrets(conn, customer_id: int) -> list[dict]:
    """Every secret of the customer, newest first, without the value."""
    rows = await conn.fetch(
        f"""SELECT {_PUBLIC_COLUMNS} FROM pv_signing_secrets
             WHERE customer_id = $1::int
             ORDER BY created_at DESC, id DESC""",
        customer_id)
    return [_public(r) for r in rows]


async def _lock_customer(conn, customer_id: int) -> bool:
    """Serialise secret changes of one customer (the caller's transaction)."""
    return await conn.fetchval(
        "SELECT TRUE FROM customers WHERE id = $1::int FOR UPDATE", customer_id) is True


async def create_secret(conn, customer_id: int) -> Optional[dict]:
    """Add a secret while the previous one stays valid.

    Returns the public shape plus ``secret`` (the only time the value is
    returned), or None when the customer does not exist. Raises
    :class:`SecretRuleError` ``too_many_secrets`` when two are already active.
    """
    async with conn.transaction():
        if not await _lock_customer(conn, customer_id):
            return None
        active = await conn.fetchval(
            """SELECT count(*) FROM pv_signing_secrets
                WHERE customer_id = $1::int AND retired_at IS NULL""",
            customer_id)
        if active >= MAX_ACTIVE_SECRETS:
            raise SecretRuleError(
                "too_many_secrets",
                "Two signing secrets are already active. Retire one before adding another.")
        secret = generate_secret()
        row = await conn.fetchrow(
            f"""INSERT INTO pv_signing_secrets (customer_id, secret)
                VALUES ($1::int, $2::text)
             RETURNING {_PUBLIC_COLUMNS}""",
            customer_id, secret)
    return {**_public(row), "secret": secret}


async def retire_secret(conn, customer_id: int, secret_id: int) -> Optional[dict]:
    """Retire one secret; never the customer's last active one.

    Returns the public shape, or None when the customer has no such secret.
    Retiring an already retired secret changes nothing and returns it.
    """
    async with conn.transaction():
        if not await _lock_customer(conn, customer_id):
            return None
        row = await conn.fetchrow(
            f"""SELECT {_PUBLIC_COLUMNS} FROM pv_signing_secrets
                 WHERE id = $1::bigint AND customer_id = $2::int""",
            secret_id, customer_id)
        if row is None:
            return None
        if row["retired_at"] is not None:
            return _public(row)
        active = await conn.fetchval(
            """SELECT count(*) FROM pv_signing_secrets
                WHERE customer_id = $1::int AND retired_at IS NULL""",
            customer_id)
        if active <= 1:
            raise SecretRuleError(
                "last_secret",
                "This is the only active signing secret. Add a new one before retiring it.")
        row = await conn.fetchrow(
            f"""UPDATE pv_signing_secrets SET retired_at = NOW()
                 WHERE id = $1::bigint
             RETURNING {_PUBLIC_COLUMNS}""",
            secret_id)
    return _public(row)
