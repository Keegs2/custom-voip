"""The FastAPI application of the x402 demo service (contract C1)."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .billing import Billing
from .clock import Clock, SystemClock
from .contracts import CallDriver, CallListener, EventSink, PaymentGate
from .errors import ApiError, ChallengeError
from .events import Timeline
from .lifecycle import CallManager
from .prepaid import Prepaid
from .rating import RateTable, RatingError
from .routes import admin, public
from .runtime import Runtime
from .settings import Settings
from .store import Store

log = logging.getLogger("x402demo")

DriverFactory = Callable[[Settings, EventSink, CallListener], CallDriver]

MAX_BODY_BYTES = 64 * 1024
AGENT_TIMEOUT_SECONDS = 30.0
SHUTDOWN_DRAIN_SECONDS = 10.0
_HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}


class BodyTooLarge(Exception):
    pass


class RequestGuard:
    """Refuses request bodies over the limit, declared or streamed, and keeps
    API answers (control tokens, balances) out of caches."""

    def __init__(self, app: ASGIApp):
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
            await _TOO_LARGE(scope, receive, send)
            return
        received = 0
        overflowed = refused = False

        async def limited_receive() -> Message:
            nonlocal received, overflowed
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_BODY_BYTES:
                    overflowed = True
                    raise BodyTooLarge()
            return message

        async def refuse() -> None:
            nonlocal refused
            if not refused:
                refused = True
                await _TOO_LARGE(scope, receive, send)

        async def guarded_send(message: Message) -> None:
            if overflowed:
                # Whatever the application made of the aborted read, the
                # caller is told the real reason, once.
                await refuse()
                return
            if message["type"] == "http.response.start" and scope["path"].startswith("/v1/"):
                message["headers"] = [*message.get("headers", []), (b"cache-control", b"no-store")]
            await send(message)

        try:
            await self._app(scope, limited_receive, guarded_send)
        except BodyTooLarge:
            await refuse()


_TOO_LARGE = JSONResponse(
    {"error": "payload_too_large", "message": f"A request body may be at most {MAX_BODY_BYTES} bytes."},
    status_code=413,
)


def create_app(
    settings: Settings,
    *,
    gate: PaymentGate | None = None,
    driver_factory: DriverFactory | None = None,
) -> FastAPI:
    return build_app(settings, gate=gate, driver_factory=driver_factory, clock=SystemClock())


def build_app(
    settings: Settings,
    *,
    gate: PaymentGate | None,
    driver_factory: DriverFactory | None,
    clock: Clock,
    agent_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """``create_app`` with the clock and the agent transport open to the tests."""
    rates = RateTable.load(settings.rates_file)
    for name in ("open_initial_seconds", "open_extend_seconds"):
        if getattr(settings, name) % rates.increment_seconds:
            raise RatingError(f"{name} must be a multiple of the {rates.increment_seconds}-second billing increment")

    store = Store(settings.data_dir / "service.sqlite3")
    timeline = Timeline(store, clock)
    if gate is None:
        from .payments import build_gate

        gate = build_gate(settings, timeline)
    if driver_factory is None:
        from .calls import build_driver

        driver_factory = build_driver

    billing_lock = asyncio.Lock()
    calls = CallManager(settings, store, gate, timeline, clock, rates, billing_lock)
    driver = driver_factory(settings, timeline, calls)
    calls.bind(driver)
    runtime = Runtime(
        settings=settings,
        store=store,
        timeline=timeline,
        rates=rates,
        gate=gate,
        driver=driver,
        calls=calls,
        prepaid=Prepaid(settings, store, gate, timeline, clock),
        billing=Billing(settings, store, gate, clock, calls, billing_lock),
        agent=httpx.AsyncClient(timeout=AGENT_TIMEOUT_SECONDS, transport=agent_transport),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await store.open()
        await runtime.gate.start()
        await driver.start()
        await calls.recover()
        await runtime.prepaid.recover()
        runtime.billing.start()
        try:
            yield
        finally:
            await runtime.billing.stop()
            # Stopping the driver ends every live call; give their settlement
            # a moment. Whatever is left is finished by the next start.
            await driver.stop()
            await calls.drain(SHUTDOWN_DRAIN_SECONDS)
            calls.stop()
            await runtime.gate.stop()
            await runtime.agent.aclose()
            await timeline.flush()
            await store.close()

    app = FastAPI(title="x402 demo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(RequestGuard)
    _add_error_handlers(app)
    app.include_router(public.router)
    app.include_router(admin.router)
    if settings.web_dir is not None and settings.web_dir.is_dir():
        _serve_page(app, settings.web_dir.resolve())
    return app


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(_: Request, e: ApiError) -> JSONResponse:
        return JSONResponse(e.body(), status_code=e.status, headers=e.headers)

    @app.exception_handler(ChallengeError)
    async def challenge(_: Request, e: ChallengeError) -> JSONResponse:
        c = e.challenge
        return JSONResponse(c.body, status_code=c.status_code, headers=c.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, e: RequestValidationError) -> JSONResponse:
        # Names the field only; the rejected value is never echoed.
        first = e.errors()[0] if e.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", ())[1:])
        message = f"The request is not valid ({where}: {first.get('msg', 'invalid')})." if where else (
            "The request is not valid JSON of the expected shape."
        )
        return JSONResponse({"error": "invalid_request", "message": message}, status_code=400)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, e: HTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(e.status_code, f"http_{e.status_code}")
        return JSONResponse(
            {"error": code, "message": "The request could not be served."},
            status_code=e.status_code,
            headers=getattr(e, "headers", None),
        )

    @app.exception_handler(Exception)
    async def internal_error(_: Request, e: Exception) -> JSONResponse:
        log.error("a request failed", exc_info=e)
        return JSONResponse(
            {"error": "internal_error", "message": "The service hit an unexpected problem."}, status_code=500
        )


def _serve_page(app: FastAPI, root: Path) -> None:
    index = root / "index.html"

    def resolve(path: str) -> Path:
        candidate = (root / path).resolve()
        if path and candidate.is_relative_to(root) and candidate.is_file():
            return candidate
        return index

    @app.get("/{path:path}", include_in_schema=False)
    async def page(path: str) -> FileResponse:
        if path == "health" or path == "v1" or path.startswith("v1/"):
            raise ApiError(404, "not_found", "There is no such route.")
        return FileResponse(await asyncio.to_thread(resolve, path))
