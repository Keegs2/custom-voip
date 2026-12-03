"""Admin routes: the page's view of the demo, and the proxy to the agent."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from ..errors import ApiError
from ..events import AGENT_KINDS
from ..runtime import runtime
from ..security import bearer, secret_matches
from ..views import billing_run_view, call_view, channel_view, money

_CALL_ID = re.compile(r"^call_[0-9a-f]{20}$")
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
_FORWARDED_HEADERS = ("content-type", "accept")


def require_admin(request: Request) -> None:
    if not secret_matches(bearer(request.headers), runtime(request).settings.admin_token):
        raise ApiError(401, "unauthorized", "The admin token is required.", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/v1/admin", dependencies=[Depends(require_admin)])


class AgentEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: StrictStr
    summary: StrictStr = Field(min_length=1, max_length=500)
    call_id: StrictStr | None = None
    payer: StrictStr | None = None
    data: dict[str, Any] | None = None


@router.get("/events")
async def list_events(
    request: Request, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)
) -> dict[str, Any]:
    return await runtime(request).timeline.page(after, limit)


@router.post("/events", status_code=201)
async def add_event(request: Request, body: AgentEvent) -> dict[str, Any]:
    if body.kind not in AGENT_KINDS:
        raise ApiError(422, "invalid_kind", "The agent may only add its own kinds of event.")
    if body.call_id is not None and not _CALL_ID.match(body.call_id):
        raise ApiError(422, "invalid_call_id", "call_id is not a call id.")
    if body.payer is not None and not _ADDRESS.match(body.payer):
        raise ApiError(422, "invalid_payer", "payer is not a 0x address.")
    return await runtime(request).timeline.record(
        "agent",
        body.kind,
        body.summary,
        call_id=body.call_id,
        payer=body.payer.lower() if body.payer else None,
        data=body.data,
    )


@router.get("/calls")
async def list_calls(
    request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)
) -> dict[str, Any]:
    rows = await runtime(request).store.query(
        "SELECT * FROM calls ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?", (limit, offset)
    )
    return {"calls": [call_view(r) for r in rows]}


@router.get("/calls/{call_id}")
async def get_call(request: Request, call_id: str) -> dict[str, Any]:
    row = await runtime(request).calls.find(call_id)
    if row is None:
        raise ApiError(404, "not_found", "There is no such call.")
    return call_view(row)


@router.get("/channels")
async def list_channels(request: Request) -> list[dict[str, Any]]:
    rt = runtime(request)
    active = await rt.calls.active_by_channel()
    return [channel_view(c, active.get(c.channel_id)) for c in await rt.gate.list_channels()]


@router.get("/billing-runs")
async def list_billing_runs(request: Request) -> dict[str, Any]:
    return {"billing_runs": await runtime(request).billing.list()}


@router.post("/billing-runs")
async def run_billing(request: Request) -> dict[str, Any]:
    run = await runtime(request).billing.run("manual")
    assert run is not None  # only a scheduled run may leave no record
    return run


@router.get("/summary")
async def summary(request: Request) -> dict[str, Any]:
    rt = runtime(request)
    totals = await rt.store.one(
        "SELECT"
        " (SELECT COUNT(*) FROM ledger WHERE kind = 'topup') AS exact_count,"
        " (SELECT COALESCE(SUM(amount), 0) FROM ledger WHERE kind = 'topup') AS exact_amount,"
        " (SELECT COUNT(*) FROM calls WHERE mode = 'capped' AND settlement_status = 'settled') AS upto_count,"
        " (SELECT COALESCE(SUM(charged), 0) FROM calls WHERE mode = 'capped'"
        "   AND settlement_status = 'settled') AS upto_amount,"
        " (SELECT COUNT(*) FROM calls WHERE mode = 'open'"
        "   AND settlement_status IN ('pending', 'settled')) AS batch_count,"
        " (SELECT COALESCE(SUM(rated), 0) FROM calls WHERE mode = 'open'"
        "   AND settlement_status IN ('pending', 'settled')) AS batch_amount"
    )
    assert totals is not None
    states = {"ringing": 0, "active": 0, "ended": 0}
    for row in await rt.store.query("SELECT state, COUNT(*) AS n FROM calls GROUP BY state"):
        states[row["state"]] = row["n"]
    last = await rt.store.one("SELECT * FROM billing_runs ORDER BY id DESC LIMIT 1")
    unclaimed = sum(c.unclaimed for c in await rt.gate.list_channels())
    return {
        "schemes": {
            "exact": {"count": totals["exact_count"], **money("amount", totals["exact_amount"])},
            "upto": {"count": totals["upto_count"], **money("amount", totals["upto_amount"])},
            "batch-settlement": {"count": totals["batch_count"], **money("amount", totals["batch_amount"])},
        },
        "calls": states,
        **money("unclaimed", unclaimed),
        "last_billing_run": billing_run_view(last) if last else None,
    }


@router.api_route("/agent/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def agent_proxy(request: Request, path: str) -> Response:
    """Forward to the agent's control API, which is not published itself."""
    rt = runtime(request)
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ApiError(404, "not_found", "There is no such agent path.")
    headers = {name: request.headers[name] for name in _FORWARDED_HEADERS if name in request.headers}
    headers["authorization"] = f"Bearer {rt.settings.admin_token}"
    try:
        upstream = await rt.agent.request(
            request.method,
            f"{rt.settings.agent_url}/agent/{quote(path, safe='/')}",
            params=list(request.query_params.multi_items()),
            content=await request.body(),
            headers=headers,
        )
    except httpx.HTTPError:
        raise ApiError(502, "agent_unreachable", "The agent could not be reached.") from None
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )
