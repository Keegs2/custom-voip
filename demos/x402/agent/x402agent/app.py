"""The agent's control API (port 8403). Every route but the health probe
needs the admin token; the service proxies here under /v1/admin/agent."""
from __future__ import annotations

import hmac
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agent import Agent, Busy


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TopupParams(_Params):
    amount_usd: str = Field(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6})?$")


class CappedCallParams(_Params):
    to: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    max_seconds: int = Field(ge=6, le=3600)
    talk_seconds: float = Field(ge=0, le=3600)
    sim: dict[str, Any] | None = None


class OpenCallParams(_Params):
    to: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    talk_seconds: float = Field(ge=0, le=3600)
    sim: dict[str, Any] | None = None
    stop_paying_after: int | None = Field(default=None, ge=0, le=1000)


class CloseChannelParams(_Params):
    pass


PARAMS: dict[str, type[_Params]] = {
    "topup": TopupParams,
    "capped_call": CappedCallParams,
    "open_call": OpenCallParams,
    "close_channel": CloseChannelParams,
}


class RunRequest(_Params):
    scenario: Literal["topup", "capped_call", "open_call", "close_channel"]
    params: dict[str, Any] = Field(default_factory=dict)


def scenario_action(agent: Agent, scenario: str, params: dict[str, Any]):
    """Validate ``params`` and return the coroutine factory for the scenario.
    Raises ``pydantic.ValidationError``."""
    values = PARAMS[scenario].model_validate(params).model_dump()
    return lambda: getattr(agent, scenario)(**values)


def create_app(agent: Agent, admin_token: str) -> FastAPI:
    app = FastAPI(title="x402 demo agent", docs_url=None, redoc_url=None, openapi_url=None)

    def admin(authorization: str = Header(default="")) -> None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), admin_token.encode()):
            raise HTTPException(status_code=401, detail="admin token required")

    @app.exception_handler(HTTPException)
    async def problem(_request, exc: HTTPException) -> JSONResponse:
        codes = {401: "unauthorized", 404: "not_found", 409: "busy", 422: "invalid_params"}
        return JSONResponse(
            {"error": codes.get(exc.status_code, "error"), "message": str(exc.detail)},
            status_code=exc.status_code,
        )

    @app.get("/agent/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/agent/status", dependencies=[Depends(admin)])
    async def status() -> dict[str, Any]:
        return await agent.status()

    @app.post("/agent/run", status_code=202, dependencies=[Depends(admin)])
    async def run(request: RunRequest) -> dict[str, str]:
        try:
            action = scenario_action(agent, request.scenario, request.params)
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "params"
            raise HTTPException(status_code=422, detail=f"{where}: {first['msg']}") from None
        try:
            return {"run_id": agent.start(request.scenario, action)}
        except Busy:
            raise HTTPException(status_code=409, detail="a run is already in progress") from None

    @app.get("/agent/runs/{run_id}", dependencies=[Depends(admin)])
    async def get_run(run_id: str) -> dict[str, Any]:
        found = agent.run(run_id)
        if found is None:
            raise HTTPException(status_code=404, detail="no such run")
        return found

    return app
