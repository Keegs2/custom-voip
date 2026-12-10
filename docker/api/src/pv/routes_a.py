"""The API-A routes of the public API (contract K6): account, calls, numbers
and API keys. Handlers stay thin; the rules live in ``pv.calls``,
``pv.numbers`` and ``pv.keys``.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from db import database as db
from pv import calls, dispatcher, hello, ids, keys, limits, numbers, policy
from pv.auth import Caller, any_caller, require_scope, session_caller
from pv.errors import PVError
from pv.pagination import Page, paged
from pv.schemas import (
    Account, AttachableNumberList, Call, CallAction, CallCreate, CallDirection, CallEventList, CallList, CallStatus,
    ErrorBody, HangupAction, Key, KeyCreate, KeyCreated, KeyList, Number, NumberCreate,
    NumberDeleted, NumberList, NumberUpdate, RedirectAction, call_out, key_out, number_out,
)

#: The error answers every route can give, for the reference.
ERROR_RESPONSES = {
    status: {"model": ErrorBody, "description": description}
    for status, description in {
        400: "The request cannot be read.",
        401: "Missing or invalid credentials.",
        403: "The credential may not do this.",
        404: "No such resource in this account.",
        409: "The request conflicts with the current state, or with its Idempotency-Key.",
        422: "A value is not valid.",
        429: "A rate limit was exceeded; see Retry-After.",
        503: "Limits or the call engine cannot be reached; nothing was done.",
    }.items()
}

router = APIRouter(responses=ERROR_RESPONSES)


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------

@router.get("/account", response_model=Account, tags=["Account"],
            summary="The account: identifier, limits, pricing")
async def get_account(c: Caller = any_caller):
    row = await db.fetch_one(
        """SELECT c.account_sid, c.name, c.status, c.cpm_limit, c.max_concurrent_calls,
                  c.international_calling_enabled, t.cps_limit, t.per_call_fee,
                  COALESCE(c.balance, 0) + COALESCE(c.credit_limit, 0) AS available
             FROM customers c
             LEFT JOIN cps_tiers t ON t.id = c.api_tier_id
            WHERE c.id = $1::int""",
        c.customer_id,
    )
    if row is None:
        raise PVError("customer_not_found")
    fee = row["per_call_fee"]      # no tier, no fee
    return {
        "account_sid": row["account_sid"],
        "name": row["name"],
        "status": row["status"],
        "limits": {
            "calls_per_second": int(row["cps_limit"] or limits.DEFAULT_CALLS_PER_SECOND),
            "calls_per_minute": int(row["cpm_limit"] or limits.DEFAULT_CALLS_PER_MINUTE),
            "concurrent_calls": int(row["max_concurrent_calls"] or 0),
            "max_call_seconds": calls.MAX_CALL_SECONDS,
        },
        "pricing": {"per_call_fee": format(fee if fee is not None else Decimal(0), "f"),
                    "currency": "USD"},
        "balance": {"available": format(row["available"], "f"), "currency": "USD"},
        "features": {
            "international_calling": bool(row["international_calling_enabled"]),
            "emergency_calling": False,
        },
        "hello_url": hello.url_for(row["account_sid"]),
    }


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

@router.post("/calls", response_model=Call, status_code=201, tags=["Calls"],
             summary="Place a call",
             responses={402: {"model": ErrorBody, "description": "The balance does not cover the call."}})
async def create_call(body: CallCreate, c: Caller = require_scope("calls:write")):
    """Queues the call and answers at once with the call in `queued`. The call
    is placed in the background; follow it with GET /v2/calls/{call_sid}, its
    events, or status callbacks. A call that cannot be placed ends `failed`
    with a `failure_reason`."""
    if (body.url is None) == (body.flow_id is None):
        raise PVError("invalid_request", "Send url or flow_id, one of the two.")
    if body.flow_draft:
        if body.flow_id is None:
            raise PVError("invalid_request", "flow_draft: needs flow_id")
        if c.is_machine:
            raise PVError("session_required")       # the builder's test call
    call = await calls.create_call(
        c.customer_id, c.is_admin,
        from_number=body.from_, to=body.to, url=body.url, method=body.method,
        flow_id=body.flow_id, flow_draft=body.flow_draft,
        fallback_url=body.fallback_url, status_callback=body.status_callback,
        status_callback_events=body.status_callback_events,
        timeout=body.timeout, time_limit=body.time_limit,
    )
    dispatcher.kick()
    return call_out(call)


def _number_filter(value: Optional[str], name: str) -> Optional[str]:
    if value is None:
        return None
    if policy.digits_of(value) is None:
        raise PVError("invalid_request", f"{name}: must be a phone number")
    return calls.e164_of(value)


@router.get("/calls", response_model=CallList, tags=["Calls"], summary="List calls, newest first")
async def list_calls(
    status: Optional[CallStatus] = None,
    direction: Optional[CallDirection] = None,
    from_: Optional[str] = Query(None, alias="from", max_length=32),
    to: Optional[str] = Query(None, max_length=32),
    number: Optional[str] = Query(None, max_length=32,
                                  description="The account's number the call used."),
    parent_call_sid: Optional[str] = Query(None, max_length=34),
    started_after: Optional[datetime] = None,
    started_before: Optional[datetime] = None,
    page: Page = Depends(),
    c: Caller = require_scope("calls:read"),
):
    if parent_call_sid is not None and not ids.is_call_sid(parent_call_sid):
        raise PVError("invalid_request", "parent_call_sid: not a call SID")
    if number is not None and policy.digits_of(number) is None:
        raise PVError("invalid_request", "number: must be a phone number")
    rows = await calls.list_calls(
        c.customer_id, status=status, direction=direction,
        from_number=_number_filter(from_, "from"), to_number=_number_filter(to, "to"),
        number=calls.did_spellings(number) if number is not None else None,
        parent_call_sid=parent_call_sid,
        started_after=started_after, started_before=started_before,
        limit=page.limit, position=page.position,
    )
    return paged(rows, page.limit, calls.call_position, call_out)


@router.get("/calls/{call_sid}", response_model=Call, tags=["Calls"], summary="One call")
async def get_call(call_sid: str, c: Caller = require_scope("calls:read")):
    call = await calls.find_call(call_sid, c.customer_id)
    return call_out(call, quality=await calls.call_quality(call),
                    legs=await calls.child_legs(call_sid, c.customer_id))


@router.get("/calls/{call_sid}/events", response_model=CallEventList, tags=["Calls"],
            summary="A call's timeline, oldest first")
async def list_call_events(call_sid: str, page: Page = Depends(),
                           c: Caller = require_scope("calls:read")):
    await calls.find_call(call_sid, c.customer_id)
    after = page.position[0] if page.position else None
    if after is not None and not isinstance(after, int):
        raise PVError("invalid_cursor")
    rows = await calls.list_events(call_sid, c.customer_id, page.limit, after)
    return paged(rows, page.limit, lambda r: [r["seq"]], calls.event_out)


@router.post("/calls/{call_sid}/actions", response_model=Call, tags=["Calls"],
             summary="Hang up, redirect or send digits to a live call")
async def call_action(call_sid: str, body: CallAction = Body(...),
                      c: Caller = require_scope("calls:write")):
    """Works for inbound calls and for calls placed through the API.
    `redirect` and `send_digits` need a call that is in progress."""
    call = await calls.find_call(call_sid, c.customer_id)
    if isinstance(body, HangupAction):
        await calls.hangup(call)
    elif isinstance(body, RedirectAction):
        await calls.redirect(call, c.is_admin, body.url, body.method)
    else:
        await calls.send_digits(call, body.digits)
    return call_out(await calls.find_call(call_sid, c.customer_id))


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

@router.get("/numbers", response_model=NumberList, tags=["Numbers"],
            summary="The account's Programmable Voice numbers")
async def list_numbers(page: Page = Depends(), c: Caller = require_scope("numbers:read")):
    before = page.position[0] if page.position else None
    if before is not None and not isinstance(before, int):
        raise PVError("invalid_cursor")
    rows = await numbers.list_numbers(c.customer_id, page.limit, before)
    return paged(rows, page.limit, lambda r: [r["id"]], number_out)


@router.post("/numbers", response_model=Number, status_code=201, tags=["Numbers"],
             summary="Attach a number assigned to the account")
async def attach_number(body: NumberCreate, c: Caller = require_scope("numbers:write")):
    row = await numbers.attach_number(
        c.customer_id, c.is_admin, body.did, voice_url=body.voice_url, flow_id=body.flow_id,
        voice_method=body.voice_method, fallback_url=body.fallback_url,
        status_callback=body.status_callback,
        status_callback_events=body.status_callback_events, enabled=body.enabled,
        user_id=c.user_id, key_id=c.key_id,
    )
    return number_out(row)


@router.get("/numbers/attachable", response_model=AttachableNumberList, tags=["Numbers"],
            summary="Numbers assigned to the account that can be attached")
async def list_attachable_numbers(c: Caller = require_scope("numbers:read")):
    return {"data": await numbers.attachable_numbers(c.customer_id), "next_cursor": None}


@router.get("/numbers/{did}", response_model=Number, tags=["Numbers"], summary="One number")
async def get_number(did: str, c: Caller = require_scope("numbers:read")):
    return number_out(await numbers.get_number(c.customer_id, did))


@router.patch("/numbers/{did}", response_model=Number, tags=["Numbers"],
              summary="Change a number's settings")
async def update_number(did: str, body: NumberUpdate,
                        c: Caller = require_scope("numbers:write")):
    row = await numbers.update_number(c.customer_id, c.is_admin, did,
                                      body.model_dump(exclude_unset=True),
                                      user_id=c.user_id, key_id=c.key_id)
    return number_out(row)


@router.delete("/numbers/{did}", response_model=NumberDeleted, tags=["Numbers"],
               summary="Detach a number")
async def detach_number(did: str, c: Caller = require_scope("numbers:write")):
    row = await numbers.detach_number(c.customer_id, did, user_id=c.user_id, key_id=c.key_id)
    return {"did": row["did"], "deleted": True}


# ---------------------------------------------------------------------------
# API keys (a signed-in portal user only: a key cannot manage keys)
# ---------------------------------------------------------------------------

@router.get("/keys", response_model=KeyList, tags=["API keys"], summary="List API keys")
async def list_keys(page: Page = Depends(), c: Caller = session_caller):
    before = page.position[0] if page.position else None
    if before is not None and not isinstance(before, int):
        raise PVError("invalid_cursor")
    rows = await keys.list_keys(c.customer_id, page.limit, before)
    return paged(rows, page.limit, lambda r: [r["id"]], key_out)


@router.post("/keys", response_model=KeyCreated, status_code=201, tags=["API keys"],
             summary="Create an API key")
async def create_key(body: KeyCreate, c: Caller = session_caller):
    """The answer carries the full key in `key`. It is shown this once: only
    its hash is stored."""
    row, full_key = await keys.create_key(
        c.customer_id, keys.clean_name(body.name), keys.clean_scopes(body.scopes),
        keys.clean_expiry(body.expires_at), c.user_id,
    )
    return {**key_out(row), "key": full_key}


@router.delete("/keys/{key_id}", response_model=Key, tags=["API keys"],
               summary="Revoke an API key")
async def revoke_key(key_id: int, c: Caller = session_caller):
    """The key stops working at once."""
    return key_out(await keys.revoke_key(c.customer_id, key_id))
