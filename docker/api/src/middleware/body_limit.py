"""Request-body size caps for upload routes, enforced BEFORE the body is read.

FastAPI parses a multipart body (spooling every file) before the route handler
or any dependency runs, so a size check inside the handler happens only after
the whole upload was already received. This pure-ASGI middleware enforces the
cap at the transport:

1. ``Content-Length`` larger than the cap -> 413 at once, body never read.
2. Otherwise the body is counted as it streams in (covers chunked uploads and
   a missing ``Content-Length``); the moment it exceeds the cap the stream is
   cut and the client gets 413.

Rules are ``(method, compiled path regex, max bytes)``; the path is matched
with an optional ``/v1`` prefix removed. Routes without a rule are untouched.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Optional

# Room for multipart boundaries and the small text fields sent with a file.
MULTIPART_OVERHEAD = 64 * 1024


class BodySizeLimitMiddleware:
    def __init__(self, app, rules: Iterable[tuple[str, "re.Pattern[str]", int]]):
        self.app = app
        self.rules = list(rules)

    def limit_for(self, method: str, path: str) -> Optional[int]:
        bare = path[3:] if path.startswith("/v1/") else path
        for rule_method, regex, max_bytes in self.rules:
            if rule_method == method and regex.match(bare):
                return max_bytes
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("method", ""), scope.get("path", ""))
        if limit is None:
            await self.app(scope, receive, send)
            return

        declared = None
        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break
        if declared is not None and declared > limit:
            await _send_413(send, limit)
            return

        state = {"received": 0, "too_large": False, "responded": False}

        async def limited_receive():
            if state["too_large"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["received"] += len(message.get("body") or b"")
                if state["received"] > limit:
                    # Stop feeding the application; it sees a disconnect.
                    state["too_large"] = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if state["too_large"]:
                # Whatever the application tries to answer after the cut is
                # replaced by one 413.
                if not state["responded"]:
                    state["responded"] = True
                    await _send_413(send, limit)
                return
            if message["type"] == "http.response.start":
                state["responded"] = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not state["too_large"]:
                raise
        if state["too_large"] and not state["responded"]:
            state["responded"] = True
            await _send_413(send, limit)


async def _send_413(send, limit: int) -> None:
    body = json.dumps({
        "detail": f"Upload is too large (limit {limit // (1024 * 1024)} MB)"
    }).encode()
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"connection", b"close"),
        ],
    })
    await send({"type": "http.response.body", "body": body})
