"""The ``/v2`` error envelope and the catalogue of error codes (contract K6).

Every error of the public API is

    {"error": {"code": "...", "message": "...", "request_id": "...", "doc_url": "..."}}

``code`` is stable: clients branch on it, so a code is never renamed or reused
for another meaning. Every code the API can answer is declared in
:data:`CATALOGUE`; raising an undeclared code is a programming error.
"""
from __future__ import annotations

from typing import Mapping, Optional

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import ORJSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

REQUEST_ID_HEADER = "X-Request-Id"

#: Where an error code is documented (the portal's API reference).
DOC_URL = "/docs/programmable-voice/errors#{code}"

#: code -> (HTTP status, default message)
CATALOGUE: dict[str, tuple[int, str]] = {
    # authentication and authorisation
    "unauthorized": (401, "Missing or invalid credentials."),
    "forbidden": (403, "This credential may not do that."),
    "insufficient_scope": (403, "The API key does not have the scope this request needs."),
    "session_required": (403, "This request needs a signed-in portal user; an API key cannot make it."),
    "read_only": (403, "Read-only accounts can't change this."),
    "product_not_enabled": (403, "Programmable Voice is not enabled for this account."),
    "account_not_active": (403, "The account is not active."),
    "customer_required": (400, "An administrator must name the customer with ?customer_id=."),
    "customer_not_found": (404, "Customer not found."),
    # request shape
    "invalid_request": (422, "The request is not valid."),
    "invalid_cursor": (400, "The cursor is not valid."),
    "invalid_url": (422, "The URL is not allowed."),
    "invalid_from_number": (422, "'from' must be an enabled Programmable Voice number of this account."),
    "body_too_large": (413, "The request body is too large."),
    "not_found": (404, "Not found."),
    "method_not_allowed": (405, "Method not allowed."),
    "conflict": (409, "The request conflicts with the current state."),
    # conventions
    "idempotency_key_reused": (409, "This Idempotency-Key was used with a different request."),
    "idempotency_key_invalid": (400, "Idempotency-Key must be 1 to 255 printable ASCII characters."),
    "request_in_progress": (409, "A request with this Idempotency-Key is still being processed."),
    "response_not_stored": (409, "This request already succeeded. Its response held a secret, "
                                 "which is shown once and never stored, so it cannot be replayed."),
    "rate_limited": (429, "Too many requests."),
    "limits_unavailable": (503, "Limits cannot be checked right now; the request was refused."),
    # calls
    "destination_not_allowed": (422, "Calls to this destination are not allowed."),
    "emergency_not_supported": (422, "Emergency calls are not supported on Programmable Voice."),
    "call_rate_limited": (429, "Too many calls are being placed; slow down."),
    "concurrency_limit_reached": (429, "The account has reached its concurrent call limit."),
    "insufficient_balance": (402, "The account balance does not cover this call."),
    "call_not_found": (404, "Call not found."),
    "call_not_active": (409, "The call has ended."),
    "call_not_in_progress": (409, "The call is not in progress."),
    "switch_unavailable": (503, "The call could not be reached right now."),
    # numbers
    "number_not_found": (404, "Number not found."),
    "number_not_assigned": (403, "The number is not assigned to this account."),
    "number_pending": (409, "The number is pending approval and cannot be used yet."),
    "number_in_use": (409, "The number is already used by a product."),
    # keys
    "key_not_found": (404, "API key not found."),
    "too_many_keys": (409, "The account holds the maximum number of active API keys."),
    # signing secrets
    "too_many_secrets": (409, "The account already has two active signing secrets."),
    "last_secret": (409, "The last signing secret cannot be retired."),
    # the platform
    "internal_error": (500, "Something went wrong on our side."),
}

#: Fallback code for an ``HTTPException`` raised by shared portal code.
_STATUS_CODES: dict[int, str] = {
    400: "invalid_request", 401: "unauthorized", 402: "insufficient_balance",
    403: "forbidden", 404: "not_found", 405: "method_not_allowed", 409: "conflict",
    413: "body_too_large", 422: "invalid_request", 429: "rate_limited",
    503: "limits_unavailable",
}


class PVError(Exception):
    """An error of the public API. ``code`` must be in :data:`CATALOGUE`."""

    def __init__(self, code: str, message: Optional[str] = None, *,
                 headers: Optional[Mapping[str, str]] = None):
        status, default = CATALOGUE[code]
        self.code = code
        self.status_code = status
        self.message = message or default
        self.headers = dict(headers or {})
        super().__init__(f"{code}: {self.message}")


def declare(code: str, status: int, message: str) -> None:
    """Add a code to the catalogue (used by the other ``/v2`` route modules).
    Declaring a code again with another status is refused."""
    existing = CATALOGUE.get(code)
    if existing is not None and existing[0] != status:
        raise ValueError(f"error code {code!r} is already declared with status {existing[0]}")
    CATALOGUE.setdefault(code, (status, message))


def envelope(code: str, message: str, request_id: str) -> dict:
    return {"error": {
        "code": code,
        "message": message,
        "request_id": request_id,
        "doc_url": DOC_URL.format(code=code),
    }}


def error_response(code: str, message: Optional[str], request_id: str, *,
                   status_code: Optional[int] = None,
                   headers: Optional[Mapping[str, str]] = None) -> ORJSONResponse:
    status, default = CATALOGUE[code]
    out = dict(headers or {})
    out[REQUEST_ID_HEADER] = request_id
    return ORJSONResponse(
        status_code=status_code or status,
        content=envelope(code, message or default, request_id),
        headers=out,
    )


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


async def _pv_error(request: Request, exc: PVError) -> ORJSONResponse:
    return error_response(exc.code, exc.message, request_id_of(request), headers=exc.headers)


async def _http_exception(request: Request, exc: StarletteHTTPException) -> ORJSONResponse:
    """An ``HTTPException`` from shared portal code (scope helpers, number
    ownership) or from the router itself (404 / 405)."""
    detail = exc.detail
    if isinstance(detail, str) and detail in CATALOGUE and CATALOGUE[detail][0] == exc.status_code:
        return error_response(detail, None, request_id_of(request))
    code = _STATUS_CODES.get(exc.status_code, "internal_error")
    message = detail if isinstance(detail, str) and exc.status_code < 500 else None
    if exc.status_code in (404, 405) and detail in ("Not Found", "Method Not Allowed"):
        message = None
    return error_response(code, message, request_id_of(request), status_code=exc.status_code,
                          headers=getattr(exc, "headers", None))


async def _validation_error(request: Request, exc: RequestValidationError) -> ORJSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path"))
    text = str(first.get("msg", "invalid value")).removeprefix("Value error, ")
    message = f"{where}: {text}" if where else text
    return error_response("invalid_request", message, request_id_of(request))


def install(app) -> None:
    """Register the handlers that turn every failure a route raises into the
    envelope. (An unexpected exception is answered by ``pv.gateway``.)"""
    app.add_exception_handler(PVError, _pv_error)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(HTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
