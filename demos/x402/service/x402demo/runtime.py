"""The parts of one running service, as the request handlers reach them."""
from __future__ import annotations

from dataclasses import dataclass

import httpx
from starlette.requests import Request

from .billing import Billing
from .contracts import CallDriver, PaymentGate
from .events import Timeline
from .lifecycle import CallManager
from .prepaid import Prepaid
from .rating import RateTable
from .settings import Settings
from .store import Store


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    store: Store
    timeline: Timeline
    rates: RateTable
    gate: PaymentGate
    driver: CallDriver
    calls: CallManager
    prepaid: Prepaid
    billing: Billing
    agent: httpx.AsyncClient


def runtime(request: Request) -> Runtime:
    return request.app.state.runtime
