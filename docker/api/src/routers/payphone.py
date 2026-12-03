"""Payphone: the x402 payments demo, reached from the portal (admin only).

Contract: docs/PAYPHONE_TAB_CONTRACT.md (P2). Every route is an entry in a
fixed table: the upstream method and path are chosen here, never taken from
the caller. Only the listed path and query parameters are read, each one
validated; no header of the caller is forwarded. The upstream call itself, the
token and the error mapping live in ``services/payphone.py``.

Access: ``require_admin`` on the whole router, plus the writer gate it is
mounted behind in ``main.py``.
"""
from typing import Optional

import orjson
from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse, Response

from auth.dependencies import require_admin
from services import payphone as service

router = APIRouter(dependencies=[Depends(require_admin)])

RUN_BODY_MAX_BYTES = 16 * 1024
# The demo keeps its ids in SQLite: a signed 64-bit integer.
MAX_ROW_ID = 2**63 - 1
EVENTS_LIMIT_MAX = 500
CALLS_LIMIT_MAX = 200


def _error(exc: service.PayphoneError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content=exc.body())


async def _proxy(
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Optional[int]]] = None,
    body: Optional[bytes] = None,
    timeout: float = service.READ_TIMEOUT_SECONDS,
) -> Response:
    """The demo's answer for ``method path``, or the proxy's own error."""
    sent = {name: value for name, value in (params or {}).items() if value is not None}
    try:
        reply = await service.send(method, path, params=sent, body=body, timeout=timeout)
    except service.PayphoneError as exc:
        return _error(exc)
    return Response(content=reply.body, status_code=reply.status, media_type="application/json")


async def _read_run_request(request: Request) -> dict:
    """The JSON object of ``POST /demo/agent/run``, read with a hard size cap."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > RUN_BODY_MAX_BYTES:
            raise service.PayphoneError(
                413, "body_too_large", "The request is larger than 16 KiB."
            )
        chunks.append(chunk)
    try:
        parsed = orjson.loads(b"".join(chunks))
    except orjson.JSONDecodeError:
        parsed = None
    if not isinstance(parsed, dict):
        raise service.PayphoneError(422, "invalid_body", "The request must be a JSON object.")
    return parsed


def _client_ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


@router.get("/status")
async def payphone_status():
    """Whether Payphone is configured and the demo answers. Never an error."""
    return await service.status()


@router.get("/demo/health")
async def demo_health():
    return await _proxy("GET", service.PATH_HEALTH)


@router.get("/demo/info")
async def demo_info():
    return await _proxy("GET", service.PATH_INFO)


@router.get("/demo/accounts/{address}")
async def demo_account(address: str = Path(pattern=f"^{service.ADDRESS}$")):
    return await _proxy("GET", service.account_path(address))


@router.get("/demo/events")
async def demo_events(
    after: Optional[int] = Query(None, ge=0, le=MAX_ROW_ID),
    limit: Optional[int] = Query(None, ge=1, le=EVENTS_LIMIT_MAX),
):
    return await _proxy("GET", service.PATH_EVENTS, params={"after": after, "limit": limit})


@router.get("/demo/calls")
async def demo_calls(
    limit: Optional[int] = Query(None, ge=1, le=CALLS_LIMIT_MAX),
    offset: Optional[int] = Query(None, ge=0, le=MAX_ROW_ID),
):
    return await _proxy("GET", service.PATH_CALLS, params={"limit": limit, "offset": offset})


@router.get("/demo/calls/{call_id}")
async def demo_call(call_id: str = Path(pattern=f"^{service.CALL_ID}$")):
    return await _proxy("GET", service.call_path(call_id))


@router.get("/demo/channels")
async def demo_channels():
    return await _proxy("GET", service.PATH_CHANNELS)


@router.get("/demo/billing-runs")
async def demo_billing_runs():
    return await _proxy("GET", service.PATH_BILLING_RUNS)


@router.post("/demo/billing-runs")
async def demo_run_billing(request: Request, admin: dict = Depends(require_admin)):
    """Run billing now. The caller's body is not read: the demo takes none."""
    response = await _proxy(
        "POST", service.PATH_BILLING_RUNS, timeout=service.RUN_TIMEOUT_SECONDS
    )
    await service.record_audit(
        "payphone_billing_run", actor=admin, scenario=None,
        outcome_status=response.status_code, ip=_client_ip(request),
    )
    return response


@router.get("/demo/summary")
async def demo_summary():
    return await _proxy("GET", service.PATH_SUMMARY)


@router.get("/demo/agent/status")
async def demo_agent_status():
    return await _proxy("GET", service.PATH_AGENT_STATUS)


@router.post("/demo/agent/run")
async def demo_agent_run(request: Request, admin: dict = Depends(require_admin)):
    """Start an agent scenario. The JSON object is passed through as it is."""
    try:
        run_request = await _read_run_request(request)
    except service.PayphoneError as exc:
        return _error(exc)
    response = await _proxy(
        "POST", service.PATH_AGENT_RUN,
        body=orjson.dumps(run_request), timeout=service.RUN_TIMEOUT_SECONDS,
    )
    await service.record_audit(
        "payphone_agent_run", actor=admin, scenario=service.scenario_of(run_request),
        outcome_status=response.status_code, ip=_client_ip(request),
    )
    return response


@router.get("/demo/agent/runs/{run_id}")
async def demo_agent_run_detail(run_id: str = Path(pattern=f"^{service.RUN_ID}$")):
    return await _proxy("GET", service.agent_run_path(run_id))
