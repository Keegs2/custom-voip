"""What a request handler can answer with besides plain JSON."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .contracts import GateUnavailable, PaymentGate, PaymentRequired, Authorization, Challenge, Price

RETRY_AFTER_SECONDS = "5"


class ApiError(Exception):
    """``{"error": code, "message": message}`` with the given status."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = dict(headers or {})
        self.extra = dict(extra or {})

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message, **self.extra}


class ChallengeError(Exception):
    """Answer with the gate's HTTP 402, unchanged."""

    def __init__(self, challenge: Challenge):
        super().__init__("payment required")
        self.challenge = challenge


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)


def unavailable(code: str, message: str) -> ApiError:
    return ApiError(503, code, message, headers={"Retry-After": RETRY_AFTER_SECONDS})


async def authorize(gate: PaymentGate, headers: Mapping[str, str], price: Price) -> Authorization:
    """``gate.authorize`` with its two refusals turned into HTTP answers."""
    try:
        return await gate.authorize(headers, price)
    except PaymentRequired as e:
        raise ChallengeError(e.challenge) from None
    except GateUnavailable:
        raise unavailable(
            "payment_unavailable", "The payment network cannot be reached right now. Nothing was charged."
        ) from None
