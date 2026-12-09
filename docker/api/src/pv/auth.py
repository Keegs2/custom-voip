"""Who is calling the public API, and what they may do (contract K6).

Three credentials are accepted, on ``/v2`` only:

* ``Authorization: Bearer <API key>``;
* HTTP Basic with the account SID as user and the API key as password;
* ``Authorization: Bearer <portal session token>`` (the portal uses the same
  routes).

Each resolves to the ``request.state.user`` shape the portal's dependencies
read. An API key is ``role: "machine"`` with ``customer_id``, ``scopes`` and
``key_id``; a session has every scope.

Route modules take their caller from :func:`caller` (or the shorthands
:func:`require_scope` / :data:`session_caller`), never from the token.
"""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Mapping, Optional

from fastapi import Depends, Query, Request
from jose import JWTError

from auth.dependencies import (
    customer_scope_of, get_current_user, get_customer_entitlements, has_api_product,
)
from auth.security import decode_access_token
from db import database as db
from pv import ids, keys
from pv.errors import PVError

MACHINE_ROLE = "machine"
#: Session roles that may change things. ``readonly`` may only read.
_WRITER_ROLES = frozenset({"admin", "user"})
_SESSION_ROLES = _WRITER_ROLES | {"readonly"}
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Read actions that use POST: a ``readonly`` login may call them (the portal
#: has the same exception for its playback tokens).
_READONLY_POSTS = (re.compile(r"^/recordings/[^/]+/media-link\Z"),)

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": 'Bearer realm="v2", Basic realm="v2"'}


def _unauthorized() -> PVError:
    return PVError("unauthorized", headers=_UNAUTHORIZED_HEADERS)


async def authenticate(authorization: Optional[str]) -> Mapping:
    """The principal of an ``Authorization`` header. Raises 401
    ``unauthorized`` for anything else; the answer never says why."""
    scheme, _, value = (authorization or "").partition(" ")
    value = value.strip()
    scheme = scheme.lower()
    principal: Optional[Mapping] = None
    if scheme == "bearer" and value:
        if value.startswith(ids.API_KEY_MARKER):
            principal = await keys.authenticate(value)
        else:
            try:
                principal = decode_access_token(value)
            except JWTError:
                principal = None
            # "machine" is what a key resolves to, never a role a session carries.
            if principal is not None and principal.get("role") not in _SESSION_ROLES:
                principal = None
    elif scheme == "basic" and value:
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            decoded = ""
        account_sid, sep, password = decoded.partition(":")
        if sep and ids.is_account_sid(account_sid):
            principal = await keys.authenticate(password, account_sid)
    if not principal:
        raise _unauthorized()
    return principal


def rate_identity(principal: Mapping) -> str:
    """What the request rate limit counts: the key, or the session's user."""
    if principal.get("role") == MACHINE_ROLE:
        return f"key:{principal['key_id']}"
    return f"user:{principal.get('sub')}"


def requested_customer(principal: Mapping, query_customer_id: Optional[str]) -> Optional[int]:
    """The customer a request acts for, without touching the database: the
    caller's own customer, or for an administrator the ``?customer_id=`` they
    named (None when they named none or it is not a number)."""
    scope = customer_scope_of(dict(principal))
    if scope is not None:
        return int(scope)
    if query_customer_id and query_customer_id.isascii() and query_customer_id.isdigit():
        return int(query_customer_id)
    return None


@dataclass(frozen=True)
class Caller:
    """The authenticated caller of one request."""
    customer_id: int          # the customer the request acts for
    is_admin: bool            # a platform administrator acting for that customer
    is_machine: bool          # an API key
    user_id: Optional[int]    # the portal user, None for an API key
    key_id: Optional[int]


async def gate(request: Request) -> None:
    """Application-level gate, on every authenticated ``/v2`` route:

    * a ``readonly`` login may not use a mutating method (403 ``read_only``),
      except the read actions that happen to be POST;
    * the caller's customer must have the API product (403
      ``product_not_enabled``); platform administrators are exempt.
    """
    principal = getattr(request.state, "user", None)
    if not principal:
        return  # a public route (the OpenAPI document, the hello document)
    role = principal.get("role")
    if request.method in _MUTATING_METHODS and role not in _WRITER_ROLES | {MACHINE_ROLE}:
        path = request.scope.get("path", "")
        root = request.scope.get("root_path", "")
        route = path[len(root):] if root and path.startswith(root) else path
        if not (role == "readonly" and request.method == "POST"
                and any(rx.match(route) for rx in _READONLY_POSTS)):
            raise PVError("read_only")
    scope = customer_scope_of(principal)
    if scope is None:
        return
    if not has_api_product(await get_customer_entitlements(int(scope))):
        raise PVError("product_not_enabled")


def caller(scope: Optional[str] = None, *, session_only: bool = False):
    """Dependency factory: the :class:`Caller` of a route.

    ``scope`` — the scope an API key needs (a key with no scopes listed has
    all of them; a session has all). ``session_only`` — refuse API keys.
    An administrator must name the customer with ``?customer_id=``.
    """
    if scope is not None and scope not in keys.SCOPES:
        raise ValueError(f"unknown scope {scope!r}")

    async def dependency(
        request: Request,
        customer_id: Optional[int] = Query(
            None, ge=1, include_in_schema=False,
            description="Platform administrators only: the customer to act for."),
    ) -> Caller:
        principal = await get_current_user(request)
        role = principal.get("role")
        is_machine = role == MACHINE_ROLE
        if is_machine:
            if session_only:
                raise PVError("session_required")
            granted = principal.get("scopes") or []
            if scope is not None and granted and scope not in granted:
                raise PVError("insufficient_scope", f"This request needs the {scope} scope.")
        own = customer_scope_of(principal)
        if own is not None:
            return Caller(
                customer_id=int(own), is_admin=False, is_machine=is_machine,
                user_id=None if is_machine else _user_id(principal),
                key_id=principal.get("key_id") if is_machine else None,
            )
        if customer_id is None:
            raise PVError("customer_required")
        if await db.fetch_one("SELECT 1 FROM customers WHERE id = $1::int", customer_id) is None:
            raise PVError("customer_not_found")
        return Caller(customer_id=int(customer_id), is_admin=True, is_machine=False,
                      user_id=_user_id(principal), key_id=None)

    return dependency


def _user_id(principal: Mapping) -> Optional[int]:
    sub = str(principal.get("sub") or "")
    return int(sub) if sub.isdigit() else None


def require_scope(scope: str):
    """``Depends(require_scope("calls:read"))`` — the caller, with that scope."""
    return Depends(caller(scope))


#: ``Depends`` for a route any credential may call, whatever its scopes.
any_caller = Depends(caller())

#: ``Depends`` for a route only a signed-in portal user may call.
session_caller = Depends(caller(session_only=True))
