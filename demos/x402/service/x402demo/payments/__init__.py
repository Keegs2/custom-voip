"""Payments for the x402 demo: the seller's ``PaymentGate`` on the x402 SDK."""
from __future__ import annotations

from x402.http import FacilitatorConfig, HTTPFacilitatorClient

from ..contracts import EventSink, PaymentGate
from ..settings import Settings
from .chain import Web3ChainReader
from .gate import X402Gate

_FACILITATOR_TIMEOUT_SECONDS = 45.0


def build_gate(settings: Settings, events: EventSink) -> PaymentGate:
    """The gate for the configured facilitator. Nothing is contacted here;
    ``start()`` does that."""
    facilitator = HTTPFacilitatorClient(
        FacilitatorConfig(url=settings.facilitator_url, timeout=_FACILITATOR_TIMEOUT_SECONDS)
    )
    return X402Gate(
        settings, events, facilitator=facilitator, chain=Web3ChainReader(settings.rpc_url)
    )


__all__ = ["build_gate", "X402Gate"]
