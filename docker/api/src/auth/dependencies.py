"""
FastAPI dependency functions for authentication and authorization.

Contract: docs/UNIFIED_REMEDIATION_CONTRACTS.md C5.

* ``get_current_user`` / ``require_admin`` / ``get_customer_filter`` — session
  and tenant scope. Administrator power comes from the ROLE only: a platform
  administrator may have a home customer (``customer_id`` set on an ``admin``
  token, docs/ADMIN_HOME_CUSTOMER_CONTRACT.md) and is still unfiltered.
* ``get_comms_customer`` — the customer the caller's own unified-comms life
  (softphone, chat, presence, documents) is in: a tenant's customer, or an
  administrator's home customer.
* ``role: "machine"`` — an API key of the public ``/v2`` API
  (docs/PV_FOUNDATION_CONTRACT.md K6). It exists only inside the ``/v2``
  application: the portal's middleware never accepts a key, so no route here
  is reached with it. Were one to arrive anyway, it is scoped to its customer
  by ``get_customer_filter`` and refused by ``require_admin`` and by the
  writer gate (``machine`` is not a writer role).
* ``require_writer`` — 403 for ``readonly`` (and any unknown role) on mutating
  routes. ``mutations_require_writer`` is the router-level form: it applies the
  same rule to every POST/PUT/PATCH/DELETE of a router except the short,
  explicit list of read-like or personal routes in ``READONLY_ALLOWED``.
* product gates — ``require_ucaas`` / ``require_api_product`` /
  ``require_trunk_product`` / ``require_rcf_product``: 403
  ``{"detail": "product_not_enabled"}`` when the caller's customer does not have
  the product. Platform admins are exempt.
"""
from __future__ import annotations

import re
import time
from typing import Optional

from fastapi import Request, HTTPException


async def get_current_user(request: Request) -> dict:
    """
    Read the authenticated user from request.state (set by auth middleware).
    Returns the decoded JWT claims as a dict.
    Raises 401 if no user is attached to the request.
    """
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


async def require_admin(request: Request) -> dict:
    """
    Require that the current user has the 'admin' role.
    Returns the user dict if authorized, raises 403 otherwise.
    """
    user = await get_current_user(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ---------------------------------------------------------------------------
# Writer role (C5)
# ---------------------------------------------------------------------------

#: Roles that may make changes on tenant-reachable write routes. ``readonly``
#: never writes; unknown or missing roles fail closed.
WRITER_ROLES = frozenset({"admin", "user"})
MSG_READONLY_WRITE = "Read-only accounts can't change this."
MSG_WRITE_NOT_ALLOWED = "Your account can't change this."

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Mutating-METHOD routes a ``readonly`` login may still call: they are either
#: read actions that use POST (short-lived playback tokens) or act only on the
#: caller's own personal state (presence, chat messaging, read receipts, the
#: caller's own calendar connection). Matched against the request path with the
#: optional ``/v1`` prefix removed. Everything else that mutates is refused.
READONLY_ALLOWED: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    # read actions that happen to be POST
    ("POST", re.compile(r"^/recordings/\d+/playback-token$")),
    ("POST", re.compile(r"^/voicemail/messages/\d+/playback-token$")),
    ("POST", re.compile(r"^/voicemail/greetings/\d+/playback-token$")),
    # own presence
    ("PUT", re.compile(r"^/presence(/heartbeat)?$")),
    # chat: messaging itself is not an admin-like action
    ("POST", re.compile(r"^/chat/conversations$")),
    ("POST", re.compile(r"^/chat/conversations/\d+/messages$")),
    ("PUT", re.compile(r"^/chat/conversations/\d+/messages/\d+$")),
    ("PUT", re.compile(r"^/chat/messages/\d+$")),
    ("DELETE", re.compile(r"^/chat/conversations/\d+/messages/\d+$")),
    ("PUT", re.compile(r"^/chat/conversations/\d+/read$")),
    ("POST", re.compile(r"^/chat/conversations/\d+/typing$")),
    ("POST", re.compile(r"^/chat/upload$")),
    # the caller's own calendar connection
    ("DELETE", re.compile(r"^/calendar/connections/[A-Za-z0-9_-]+$")),
    # the caller's own microphone / camera / screen share in a meeting they
    # are in (a read-only login may join meetings; the route acts only on the
    # member of the caller's own call)
    ("POST", re.compile(r"^/conferences/\d+/me$")),
    # the caller's own softphone call (a read-only login may place calls):
    # add a person, stop the ringing, own mute / hold in a conference
    ("POST", re.compile(r"^/softphone/calls/[0-9a-f-]{36}/participants$")),
    ("DELETE", re.compile(r"^/softphone/calls/[0-9a-f-]{36}/participants/pending$")),
    ("PUT", re.compile(r"^/softphone/calls/[0-9a-f-]{36}/conference/me$")),
)


def _strip_version(path: str) -> str:
    return path[3:] if path.startswith("/v1/") else path


def readonly_allowed(method: str, path: str) -> bool:
    """True when a ``readonly`` login may call this mutating-method route."""
    bare = _strip_version(path).rstrip("/") or "/"
    return any(m == method and rx.match(bare) for m, rx in READONLY_ALLOWED)


def _writer_denial(role) -> HTTPException:
    detail = MSG_READONLY_WRITE if role == "readonly" else MSG_WRITE_NOT_ALLOWED
    return HTTPException(status_code=403, detail=detail)


async def require_writer(request: Request) -> dict:
    """Require a role that may write (``admin`` or ``user``); 403 otherwise.

    Use on a tenant-reachable mutation. It does not scope anything: ownership
    stays with ``get_customer_filter`` / the route's own tenant predicate.
    Returns the user dict.
    """
    user = await get_current_user(request)
    role = user.get("role")
    if role in WRITER_ROLES:
        return user
    raise _writer_denial(role)


async def mutations_require_writer(request: Request) -> None:
    """Router-level writer gate (mounted on every router in main.py).

    * GET/HEAD/OPTIONS — never gated here.
    * A request with no session only reaches a handler through one of the
      middleware's explicit exemptions (login, FreeSWITCH ingest-secret routes,
      signed-token streams, the public onboarding form); those authenticate
      themselves and are not a tenant login, so there is no role to check.
    * Otherwise a mutating method needs a writer role unless the route is on
      ``READONLY_ALLOWED``. New mutating routes are therefore gated by default.
    """
    if request.method not in _MUTATING_METHODS:
        return
    user = getattr(request.state, "user", None)
    if not user:
        return
    role = user.get("role")
    if role in WRITER_ROLES:
        return
    if role == "readonly" and readonly_allowed(request.method, request.url.path):
        return
    raise _writer_denial(role)


def customer_scope_of(user: dict) -> int | None:
    """The customer a caller is scoped to: None for an administrator (no
    filter, with or without a home customer: the role decides), the caller's
    own customer for everyone else, including an API key (``role:
    "machine"``, docs/PV_FOUNDATION_CONTRACT.md K6).

    SECURITY (HIGH-4): fails CLOSED. A non-admin with a missing/null
    ``customer_id`` is DENIED (403) rather than returning None. Returning None for
    a non-admin is indistinguishable from the admin "no filter" sentinel, so every
    tenant-scoped endpoint (cdrs / customers / bots / lco / toll-free / ...)
    would treat it as "see everything" — a cross-tenant read. Real tenant tokens
    always carry a customer_id, so this never rejects a legitimate caller; only a
    malformed/forged non-admin token with no tenant scope is refused.
    """
    if user.get("role") == "admin":
        return None
    customer_id = user.get("customer_id")
    if customer_id is None:
        raise HTTPException(
            status_code=403,
            detail="Token is missing a customer scope",
        )
    return customer_id


async def get_customer_filter(request: Request) -> int | None:
    """
    Return the customer_id the current user is scoped to
    (:func:`customer_scope_of`): None for admins, the caller's customer for
    regular users, for row-level filtering.
    """
    return customer_scope_of(await get_current_user(request))


async def get_comms_customer(request: Request) -> int | None:
    """Return the customer the caller's OWN unified-comms life is in.

    * ``user`` / ``readonly`` — their customer (fails closed like
      ``get_customer_filter`` when the token has none).
    * ``admin`` with a home customer — the home customer: in personal,
      per-customer features (softphone, chat, presence, documents) they act as
      one of its users.
    * ``admin`` without a home customer — None.

    This is not an authorisation filter. Routes where an administrator sees or
    changes every customer use ``get_customer_filter``.
    """
    user = await get_current_user(request)
    customer_id = user.get("customer_id")
    if customer_id is not None:
        return int(customer_id)
    if user.get("role") == "admin":
        return None
    raise HTTPException(status_code=403, detail="Token is missing a customer scope")


# ---------------------------------------------------------------------------
# Server-side product gates (C5)
# ---------------------------------------------------------------------------

PRODUCT_NOT_ENABLED = "product_not_enabled"

#: customer_id -> (monotonic expiry, entitlements dict | None). A short TTL so
#: an entitlement change by an admin applies within seconds without a DB read
#: on every request.
_ENTITLEMENT_TTL_SECONDS = 10.0
_entitlement_cache: dict[int, tuple[float, Optional[dict]]] = {}


def clear_entitlement_cache() -> None:
    """Drop cached entitlements (tests; and after an admin edits a customer)."""
    _entitlement_cache.clear()


async def get_customer_entitlements(customer_id: int) -> Optional[dict]:
    """``{account_type, ucaas_enabled, voicemail_enabled, bots_enabled,
    status}`` for a customer, or None when the customer does not exist."""
    now = time.monotonic()
    hit = _entitlement_cache.get(customer_id)
    if hit and hit[0] > now:
        return hit[1]
    from db import database as db
    row = await db.fetch_one(
        """SELECT account_type, ucaas_enabled, voicemail_enabled, bots_enabled, status
           FROM customers WHERE id = $1::int""",
        int(customer_id),
    )
    ent = dict(row) if row else None
    if len(_entitlement_cache) > 4096:
        _entitlement_cache.clear()
    _entitlement_cache[customer_id] = (now + _ENTITLEMENT_TTL_SECONDS, ent)
    return ent


def has_ucaas(ent: Optional[dict]) -> bool:
    """UCaaS predicate — the single server-side definition (mirrors the UI's
    ``entitlements.ts``): account type ``ucaas``/``hybrid`` or the add-on flag."""
    if not ent:
        return False
    return ent.get("account_type") in ("ucaas", "hybrid") or bool(ent.get("ucaas_enabled"))


def has_api_product(ent: Optional[dict]) -> bool:
    return bool(ent) and ent.get("account_type") in ("api", "hybrid")


def has_trunk_product(ent: Optional[dict]) -> bool:
    return bool(ent) and ent.get("account_type") in ("trunk", "hybrid")


def has_rcf_product(ent: Optional[dict]) -> bool:
    return bool(ent) and ent.get("account_type") in ("rcf", "hybrid")


def _product_gate(predicate):
    async def gate(request: Request) -> None:
        # No session: the request came through a middleware exemption that
        # authenticates itself (FreeSWITCH ingest secret, a signed stream
        # token, the OAuth callback). The product gate is about tenant logins.
        user = getattr(request.state, "user", None)
        if not user:
            return
        if user.get("role") == "admin":
            return
        customer_id = user.get("customer_id")
        if customer_id is None:
            raise HTTPException(status_code=403, detail=PRODUCT_NOT_ENABLED)
        ent = await get_customer_entitlements(int(customer_id))
        if not predicate(ent):
            raise HTTPException(status_code=403, detail=PRODUCT_NOT_ENABLED)
    return gate


def has_voicemail(ent: Optional[dict]) -> bool:
    """Voicemail keeps its own rule: the standalone ``voicemail_enabled``
    entitlement, or UCaaS (whose extensions have mailboxes)."""
    return bool(ent) and (bool(ent.get("voicemail_enabled")) or has_ucaas(ent))


def has_bots(ent: Optional[dict]) -> bool:
    """Build-a-Bot (contract B1): the per-customer ``bots_enabled`` entitlement,
    set by a platform admin. Independent of the account type."""
    return bool(ent) and bool(ent.get("bots_enabled"))


require_ucaas = _product_gate(has_ucaas)
require_bots = _product_gate(has_bots)
require_voicemail = _product_gate(has_voicemail)
require_api_product = _product_gate(has_api_product)
require_trunk_product = _product_gate(has_trunk_product)
require_rcf_product = _product_gate(has_rcf_product)


async def require_bots_switch(request: Request) -> None:
    """Build-a-Bot kill switch (B1): with ``BOTS_ENABLED`` not exactly
    ``true`` every gated ``/bots`` route answers 404, as if it did not exist."""
    from services.bots.settings import bots_enabled
    if not bots_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


async def customer_has_ucaas(customer_id: Optional[int]) -> bool:
    """Non-raising UCaaS check for code that is not a route dependency (the
    WebSocket ticket handlers)."""
    if customer_id is None:
        return False
    return has_ucaas(await get_customer_entitlements(int(customer_id)))
