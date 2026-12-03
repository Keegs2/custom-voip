"""Public routes. Payment is the only credential; a call is reached only with
the control token that was returned once when it was placed."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from ..contracts import SimOptions
from ..errors import ApiError, authorize
from ..runtime import runtime
from ..security import bearer, token_matches
from ..settings import usd_to_atomic
from ..store import Row
from ..views import call_view, money
from . import respond

router = APIRouter()

_CALL_ID = re.compile(r"^call_[0-9a-f]{20}$")
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SimBody(_Body):
    outcome: Literal["answer", "no_answer", "busy", "failed"] = "answer"
    ring_seconds: float = Field(2.0, ge=0, le=120)
    remote_hangup_after: float | None = Field(None, gt=0, le=3600)


class CallBody(_Body):
    to: StrictStr = Field(max_length=32)
    mode: Literal["capped", "open"]
    max_seconds: StrictInt | None = None
    sim: SimBody | None = None


class TopupBody(_Body):
    amount_usd: StrictStr | StrictInt


async def _owned_call(request: Request, call_id: str) -> Row:
    """The call, for the holder of its control token. An unknown call and a
    wrong token get the same answer, so calls cannot be discovered."""
    row = await runtime(request).calls.find(call_id) if _CALL_ID.match(call_id) else None
    if not token_matches(bearer(request.headers), row["token_hash"] if row else None):
        raise ApiError(
            401, "unauthorized", "The control token of this call is required.", headers={"WWW-Authenticate": "Bearer"}
        )
    assert row is not None
    return row


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    rt = runtime(request)
    gate, driver = await asyncio.gather(rt.gate.health(), rt.driver.health())
    return {"ok": bool(gate.get("ok")) and bool(driver.get("ok")), "gate": gate, "driver": driver}


@router.get("/v1/info")
async def info(request: Request) -> dict[str, Any]:
    rt = runtime(request)
    s = rt.settings
    return {
        "network": s.network,
        "asset": {"symbol": "USDC", "decimals": 6},
        "pay_to": s.pay_to,
        "facilitator_url": s.facilitator_url,
        "driver": rt.driver.name,
        "limits": {
            "max_call_seconds": s.max_call_seconds,
            "ring_timeout_seconds": s.ring_timeout_seconds,
            "max_concurrent_calls": s.max_concurrent_calls,
            "open_initial_seconds": s.open_initial_seconds,
            "open_extend_seconds": s.open_extend_seconds,
            "open_max_lead_seconds": s.open_max_lead_seconds,
            "open_grace_seconds": s.open_grace_seconds,
            **money("open_min_deposit", s.open_min_deposit),
        },
        "topup_amounts": [money("amount", amount) for amount in s.topup_amounts],
        "rates": rt.rates.view(),
    }


@router.get("/v1/quote")
async def quote(
    request: Request,
    to: str = Query(max_length=32),
    mode: Literal["capped", "open"] = Query(),
    max_seconds: int | None = Query(None),
) -> dict[str, Any]:
    calls = runtime(request).calls
    # An unescaped "+" in a query string arrives as a space.
    number = to.strip()
    if not number.startswith("+"):
        number = "+" + number
    return calls.quote(calls.plan(number, mode, max_seconds, None))


@router.post("/v1/topup")
async def topup(request: Request, body: TopupBody) -> JSONResponse:
    rt = runtime(request)
    try:
        amount = usd_to_atomic(str(body.amount_usd))
    except ValueError:
        amount = 0
    if amount not in rt.settings.topup_amounts:
        raise ApiError(422, "invalid_amount", "Choose one of the top-up amounts listed by /v1/info.")
    return respond(await rt.prepaid.topup(request.headers, amount))


@router.get("/v1/accounts/{address}")
async def account(request: Request, address: str) -> dict[str, Any]:
    if not _ADDRESS.match(address):
        raise ApiError(422, "invalid_address", "An account is a 0x address of 40 hex digits.")
    return await runtime(request).prepaid.account(address.lower())


@router.post("/v1/calls")
async def place_call(request: Request, body: CallBody) -> JSONResponse:
    rt = runtime(request)
    sim = SimOptions(**body.sim.model_dump()) if body.sim is not None else None
    plan = rt.calls.plan(body.to, body.mode, body.max_seconds, sim)
    rt.calls.ensure_capacity()
    auth = await authorize(rt.gate, request.headers, plan.price)
    return respond(await rt.calls.start_call(plan, auth))


@router.get("/v1/calls/{call_id}")
async def get_call(request: Request, call_id: str) -> dict[str, Any]:
    return call_view(await _owned_call(request, call_id))


@router.post("/v1/calls/{call_id}/hangup")
async def hangup_call(request: Request, call_id: str) -> dict[str, Any]:
    await _owned_call(request, call_id)
    return call_view(await runtime(request).calls.hangup(call_id))


@router.post("/v1/calls/{call_id}/extend")
async def extend_call(request: Request, call_id: str) -> JSONResponse:
    await _owned_call(request, call_id)
    return respond(await runtime(request).calls.extend(call_id, request.headers))


@router.post("/v1/channels/close")
async def close_channel(request: Request) -> JSONResponse:
    return respond(await runtime(request).billing.close_channel(request.headers))
