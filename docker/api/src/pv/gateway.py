"""The front door of the ``/v2`` application (contract K6 conventions).

One ASGI middleware, in this order for every request:

1. a request id (``X-Request-Id`` on every response, in every error);
2. authentication (``pv.auth``) — before any gate, 401 for anything else;
3. the request rate limit of the key or session (fails closed);
4. ``Idempotency-Key`` on POST.

It is the only place these happen, so a route added to ``/v2`` later, by any
team, gets all four.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional
from urllib.parse import parse_qs

from fastapi.responses import ORJSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pv import auth, idempotency, limits
from pv.errors import PVError, REQUEST_ID_HEADER, error_response

logger = logging.getLogger(__name__)

#: Routes that carry no credential (relative to the ``/v2`` mount).
PUBLIC_PATHS = frozenset({"/openapi.json", "/hello"})

#: Routes the call engine fetches, which check their own proof (the ingest
#: secret, a signature and the account): a flow's instruction documents.
PUBLIC_PREFIXES = ("/flow-doc/",)

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})

#: POST routes whose response carries a secret that is shown once. Their
#: response is never stored for an idempotent replay.
SECRET_RESPONSE_PATHS = frozenset({"/keys", "/signing-secrets"})

#: Largest body the API reads. Every ``/v2`` body is a small JSON document.
MAX_BODY_BYTES = 256 * 1024


def _route_path(scope: Scope) -> str:
    path = scope.get("path", "")
    root = scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root):]
    return path or "/"


class Gateway:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = "req_" + uuid.uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        extra_headers: dict[str, str] = {REQUEST_ID_HEADER: request_id}
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in extra_headers.items():
                    headers[name] = value
            await send(message)

        try:
            await self._handle(scope, receive, send_with_headers, extra_headers)
        except PVError as exc:
            response = error_response(exc.code, exc.message, request_id, headers=exc.headers)
            await response(scope, receive, send_with_headers)
        except Exception:  # noqa: BLE001 — the last handler: answer the envelope, never a trace
            logger.exception("Unhandled error on %s %s (request %s)",
                             scope.get("method"), _route_path(scope), request_id)
            if started:
                raise
            response = error_response("internal_error", None, request_id)
            await response(scope, receive, send_with_headers)

    async def _handle(self, scope: Scope, receive: Receive, send: Send,
                      extra_headers: dict[str, str]) -> None:
        method = scope["method"]
        path = _route_path(scope)
        if method == "OPTIONS" or path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        principal = await auth.authenticate(headers.get("authorization"))
        scope["state"]["user"] = dict(principal)

        limit, remaining = await limits.check_request_rate(auth.rate_identity(principal))
        extra_headers["X-RateLimit-Limit"] = str(limit)
        extra_headers["X-RateLimit-Remaining"] = str(remaining)

        if method not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return
        body = await _read_body(receive)
        receive = _replay_body(body, receive)

        key = headers.get(idempotency.HEADER)
        query = scope.get("query_string", b"")
        named = parse_qs(query.decode("latin-1")).get("customer_id", [None])[0]
        customer_id = auth.requested_customer(principal, named)
        if method != "POST" or key is None or customer_id is None:
            # (An administrator who named no customer is refused by the route.)
            await self.app(scope, receive, send)
            return

        idempotency.check_key(key)
        stored = await idempotency.begin(
            customer_id, key, idempotency.request_hash(method, path, query, body))
        if stored is not None:
            if stored.response is None:
                raise PVError("response_not_stored")
            replay = ORJSONResponse(status_code=stored.status_code, content=stored.response,
                                    headers={idempotency.REPLAYED_HEADER: "true"})
            await replay(scope, receive, send)
            return

        status: Optional[int] = None
        chunks: list[bytes] = []

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
            await send(message)

        await self.app(scope, receive, capture)
        if status is None:
            return
        if 200 <= status < 300:
            kept = b"" if path in SECRET_RESPONSE_PATHS else b"".join(chunks)
            await idempotency.finish(customer_id, key, status, kept)
        elif status < 500 or status == 503:
            await idempotency.release(customer_id, key)
        else:
            logger.error("POST %s answered %s: its Idempotency-Key stays claimed", path, status)


async def _read_body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise PVError("body_too_large")
        chunks.append(chunk)
        if not message.get("more_body"):
            break
    return b"".join(chunks)


def _replay_body(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay
