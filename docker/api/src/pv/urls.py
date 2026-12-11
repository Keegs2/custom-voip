"""Customer URLs of the public API: instruction documents and callbacks.

A URL a customer gives is fetched later by the platform (the engine, the
callback worker), so it is checked when it is written:

* a clean http(s) URL (``services.validators.validate_callback_url``: no
  whitespace, no control characters, none of ``, { } ' " ` | $ [ ] \\ < >``,
  no credentials);
* never the platform's own internal address, except the customer's own hosted
  call flow (the only internal URL a customer legitimately holds);
* never a loopback, private or link-local host.

The fetchers check again at use, where the host is resolved.
"""
from __future__ import annotations

from typing import Optional

from db import database as db
from pv.errors import PVError
from pv.flows import urls as flow_urls
from services import hosted_flows
from services.validators import UnsafeValueError, validate_callback_url


async def check(url: Optional[str], field: str, customer_id: int, is_admin: bool, *,
                required: bool = False) -> Optional[str]:
    """The URL, cleaned, or None for an empty optional one. Raises 422
    ``invalid_url``. An administrator may name a private host (the sandbox's
    own test servers), never another customer's hosted flow."""
    try:
        value = validate_callback_url(url, field, required=required)
    except UnsafeValueError as exc:
        raise PVError("invalid_url", str(exc)) from None
    if value is None:
        return None
    if flow_urls.is_flow_document_url(value):
        # Only the server writes a flow's document URL (a number or a call is
        # given a flow with flow_id); nobody submits one by hand.
        raise PVError("invalid_url", f"{field} is not allowed; to use a flow, send flow_id")
    if hosted_flows.is_internal_url(value):
        flow_id = hosted_flows.hosted_flow_id(value)
        owner = None
        if flow_id is not None:
            owner = await db.fetch_one(
                "SELECT customer_id FROM ivr_flows WHERE id = $1::int", flow_id)
        if owner is None or int(owner["customer_id"]) != int(customer_id):
            raise PVError(
                "invalid_url",
                f"{field} must be a public URL or one of this account's hosted flows")
        return value
    if not is_admin:
        try:
            hosted_flows.assert_public_customer_url(value, field)
        except UnsafeValueError as exc:
            raise PVError("invalid_url", str(exc)) from None
    return value


def for_timeline(url: str) -> str:
    """A URL as the timeline shows it: the query string cut after 256
    characters (contract K3)."""
    head, sep, query = url.partition("?")
    return head + sep + query[:256]
