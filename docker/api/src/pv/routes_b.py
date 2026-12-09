"""The delivery-and-money routes of the public ``/v2`` API (contract K6):
signing secrets, webhook deliveries, recordings and usage.

``routers`` is included by the ``/v2`` application, behind its gateway
(authentication, rate limit, idempotency) and its gate (product, read-only).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from db import database as db
from pv import delivery, ids, signing, usage
from pv import recordings as pv_recordings
from pv.auth import Caller, require_scope, session_caller
from pv.delivery import outbox, worker
from pv.errors import PVError, declare
from pv.pagination import Page, paged
from pv.schemas import Timestamp
from routers import recordings as recording_store

declare("too_many_secrets", 409,
        "Two signing secrets are already active. Retire one before adding another.")
declare("last_secret", 409,
        "This is the only active signing secret. Add a new one before retiring it.")
declare("secret_not_found", 404, "Signing secret not found.")
declare("delivery_not_found", 404, "Webhook delivery not found.")
declare("recording_not_found", 404, "Recording not found.")
declare("recording_unavailable", 409, "The recording has no audio.")
declare("invalid_range", 422, "The date range is not valid.")

#: The longest period one usage request may cover.
MAX_USAGE_DAYS = 366
DEFAULT_USAGE_DAYS = 30


def _money(amount: Decimal) -> str:
    return f"{amount:.4f}"


# ---------------------------------------------------------------------------
# Signing secrets (session only)
# ---------------------------------------------------------------------------

class SigningSecret(BaseModel):
    id: int
    created_at: Timestamp
    retired_at: Optional[Timestamp] = None
    last4: str = Field(description="The last four characters of the secret.")


class NewSigningSecret(SigningSecret):
    secret: str = Field(description="The secret. Shown in this response only.")


class SigningSecretList(BaseModel):
    data: list[SigningSecret]
    next_cursor: Optional[str] = None


def _secret_rule(exc: signing.SecretRuleError) -> PVError:
    return PVError(exc.code, exc.message)


secrets_router = APIRouter(prefix="/signing-secrets", tags=["Signing secrets"])


@secrets_router.get("", response_model=SigningSecretList, summary="List signing secrets")
async def list_signing_secrets(c: Caller = session_caller):
    """Every signing secret of the account, newest first. The secret itself is
    never returned after it was created; ``last4`` identifies it."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        rows = await signing.list_secrets(conn, c.customer_id)
    return {"data": rows, "next_cursor": None}


@secrets_router.post("", response_model=NewSigningSecret, status_code=201,
                     summary="Add a signing secret")
async def create_signing_secret(c: Caller = session_caller):
    """Add a secret. The previous one stays valid, and every request is signed
    with both until one is retired, so a receiver can be switched over without
    a gap. At most two secrets are active (409 ``too_many_secrets``)."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        try:
            created = await signing.create_secret(conn, c.customer_id)
        except signing.SecretRuleError as exc:
            raise _secret_rule(exc) from None
    if created is None:
        raise PVError("customer_not_found")
    return created


@secrets_router.delete("/{secret_id}", response_model=SigningSecret,
                       summary="Retire a signing secret")
async def retire_signing_secret(secret_id: int, c: Caller = session_caller):
    """Retire a secret: requests are no longer signed with it. The last active
    secret cannot be retired (409 ``last_secret``)."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        try:
            retired = await signing.retire_secret(conn, c.customer_id, secret_id)
        except signing.SecretRuleError as exc:
            raise _secret_rule(exc) from None
    if retired is None:
        raise PVError("secret_not_found")
    return retired


# ---------------------------------------------------------------------------
# Webhook deliveries
# ---------------------------------------------------------------------------

class Delivery(BaseModel):
    id: str = Field(description="The delivery id, sent as `X-Crag-Event-Id`.")
    kind: Literal["status", "recording"]
    call_sid: str
    url: str
    event: str
    status: Literal["pending", "delivered", "failed"]
    attempts: int
    last_status_code: Optional[int] = None
    last_latency_ms: Optional[int] = None
    last_error: Optional[str] = None
    created_at: Timestamp
    next_attempt_at: Optional[Timestamp] = None
    delivered_at: Optional[Timestamp] = None


class DeliveryAttempt(BaseModel):
    attempt: int
    at: Timestamp
    status_code: Optional[int] = None
    latency_ms: Optional[int] = None
    error: Optional[str] = None


class DeliveryDetail(Delivery):
    method: Literal["POST", "GET"]
    request_body: str = Field(description="The form-encoded parameters that were sent.")
    last_response_body: Optional[str] = Field(
        None, description="The first 2 KiB of the last response body.")
    replay_of: Optional[str] = None
    attempt_log: list[DeliveryAttempt]


class DeliveryList(BaseModel):
    data: list[Delivery]
    next_cursor: Optional[str] = None


def _delivery_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise PVError("delivery_not_found") from None


deliveries_router = APIRouter(prefix="/webhooks/deliveries", tags=["Webhook deliveries"])


@deliveries_router.get("", response_model=DeliveryList, summary="List webhook deliveries")
async def list_deliveries(
    call_sid: Optional[str] = Query(None, description="Only deliveries of this call."),
    status: Optional[Literal["pending", "delivered", "failed"]] = Query(None),
    kind: Optional[Literal["status", "recording"]] = Query(None),
    page: Page = Depends(),
    c: Caller = require_scope("webhooks:read"),
):
    """The callbacks queued for the account's status-callback URLs, newest
    first, with the result of the last attempt."""
    if call_sid is not None and not ids.is_call_sid(call_sid):
        return {"data": [], "next_cursor": None}
    before = page.position[0] if page.position else None
    if before is not None and not isinstance(before, int):
        raise PVError("invalid_cursor")
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        rows = await outbox.list_deliveries(
            conn, c.customer_id, call_sid=call_sid, status=status, kind=kind,
            before_seq=before, limit=page.limit)
    return paged(rows, page.limit, lambda r: [r["seq"]], outbox.public)


@deliveries_router.get("/{delivery_id}", response_model=DeliveryDetail,
                       summary="Get a webhook delivery")
async def get_delivery(delivery_id: str, c: Caller = require_scope("webhooks:read")):
    """One delivery with the request body that was sent, the first 2 KiB of
    the last response and every attempt."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        found = await outbox.get_delivery(conn, c.customer_id, _delivery_id(delivery_id))
    if found is None:
        raise PVError("delivery_not_found")
    return found


@deliveries_router.post("/{delivery_id}/replay", response_model=Delivery, status_code=201,
                        summary="Replay a webhook delivery")
async def replay_delivery(delivery_id: str, c: Caller = require_scope("webhooks:write")):
    """Queue the same payload again as a new delivery (a new id, the same
    parameters). It is signed with the secrets active when it is sent."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        row = await outbox.replay(conn, c.customer_id, _delivery_id(delivery_id), worker.clock())
    if row is None:
        raise PVError("delivery_not_found")
    return outbox.public(row)


# ---------------------------------------------------------------------------
# Recordings
# ---------------------------------------------------------------------------

class Recording(BaseModel):
    id: str = Field(description="The recording SID: `RE` + 32 hex.")
    call_sid: str
    status: Literal["available", "unavailable", "deleted"]
    duration_seconds: Optional[int] = None
    created_at: Timestamp


class RecordingList(BaseModel):
    data: list[Recording]
    next_cursor: Optional[str] = None


class MediaLink(BaseModel):
    url: str = Field(description="A link to the audio that needs no credential.")
    expires_in: int = Field(description="Seconds until the link stops working.")


async def _owned_recording(c: Caller, recording_id: str) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        rec = await pv_recordings.get_recording(conn, c.customer_id, recording_id)
    if rec is None:
        raise PVError("recording_not_found")
    return rec


def _actor(request: Request, c: Caller) -> dict:
    """Who the recording audit rows name: the portal user, or the API key."""
    if c.is_machine:
        return {"sub": f"key:{c.key_id}", "email": None}
    principal = request.state.user
    return {"sub": principal.get("sub"), "email": principal.get("email")}


recordings_router = APIRouter(prefix="/recordings", tags=["Recordings"])


@recordings_router.get("", response_model=RecordingList, summary="List recordings")
async def list_recordings(
    call_sid: Optional[str] = Query(None, description="Only recordings of this call."),
    page: Page = Depends(),
    c: Caller = require_scope("recordings:read"),
):
    """Recordings of the account's Programmable Voice calls, newest first."""
    if call_sid is not None and not ids.is_call_sid(call_sid):
        return {"data": [], "next_cursor": None}
    before = page.position[0] if page.position else None
    if before is not None and not isinstance(before, int):
        raise PVError("invalid_cursor")
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        rows = await pv_recordings.list_recordings(
            conn, c.customer_id, call_sid=call_sid, before=before, limit=page.limit)
    return paged(rows, page.limit, lambda r: [r["id"]], pv_recordings.public)


@recordings_router.get("/{recording_id}", response_model=Recording, summary="Get a recording")
async def get_recording(recording_id: str, c: Caller = require_scope("recordings:read")):
    return pv_recordings.public(await _owned_recording(c, recording_id))


@recordings_router.post("/{recording_id}/media-link", response_model=MediaLink,
                        summary="Get a short-lived link to the audio")
async def recording_media_link(recording_id: str, request: Request,
                               c: Caller = require_scope("recordings:read")):
    """A link to the recording's audio that is valid for ``expires_in``
    seconds and for this recording only. It carries its own token: fetch it
    without credentials."""
    rec = await _owned_recording(c, recording_id)
    if not rec.get("object_key"):
        raise PVError("recording_unavailable")
    token = recording_store._mint_playback_token(rec["id"], rec["customer_id"], _actor(request, c))
    return {
        "url": f"{delivery.public_base_url()}/v1/recordings/{rec['id']}/stream?t={token}",
        "expires_in": recording_store.RECORDING_PLAYBACK_TTL,
    }


@recordings_router.delete("/{recording_id}", response_model=Recording,
                          summary="Delete a recording")
async def delete_recording(recording_id: str, request: Request, c: Caller = session_caller):
    """Erase the recording's audio for good. The recording stays listed with
    status ``deleted``."""
    rec = await _owned_recording(c, recording_id)
    await recording_store.erase_recording(
        rec, actor=_actor(request, c), ip=request.client.host if request.client else None)
    return pv_recordings.public(await _owned_recording(c, recording_id))


# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------

class UsageDay(BaseModel):
    date: str
    calls: int
    billed_seconds: int
    amount: str


class UsageTotals(BaseModel):
    calls: int
    billed_seconds: int
    amount: str


class Usage(BaseModel):
    from_: str = Field(alias="from")
    to: str
    group_by: Literal["day"]
    currency: str
    data: list[UsageDay]
    totals: UsageTotals

    model_config = {"populate_by_name": True}


usage_router = APIRouter(prefix="/usage", tags=["Usage"])


@usage_router.get("", response_model=Usage, response_model_by_alias=True, summary="Get usage")
async def get_usage(
    from_: Optional[date] = Query(
        None, alias="from", description="First day (UTC), `YYYY-MM-DD`. Default: 30 days ago."),
    to: Optional[date] = Query(None, description="Last day (UTC), inclusive. Default: today."),
    group_by: Literal["day"] = Query("day"),
    c: Caller = require_scope("usage:read"),
):
    """Calls, billed seconds and the amount charged per UTC day, and the
    totals for the period (at most 366 days). A call counts on the day it was
    created; ``amount`` is the sum of the calls' ``price``."""
    last = to or worker.clock().date()
    first = from_ or last - timedelta(days=DEFAULT_USAGE_DAYS - 1)
    if first > last or (last - first).days >= MAX_USAGE_DAYS:
        raise PVError("invalid_range", f"'from' must not be after 'to', and the period "
                                       f"may cover at most {MAX_USAGE_DAYS} days.")
    start = datetime.combine(first, time.min, tzinfo=timezone.utc)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=timezone.utc)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        result = await usage.daily_usage(conn, c.customer_id, start, end)
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "group_by": group_by,
        "currency": result["currency"],
        "data": [{**d, "amount": _money(d["amount"])} for d in result["data"]],
        "totals": {**result["totals"], "amount": _money(result["totals"]["amount"])},
    }


#: Included by the ``/v2`` application.
routers = [secrets_router, deliveries_router, recordings_router, usage_router]
