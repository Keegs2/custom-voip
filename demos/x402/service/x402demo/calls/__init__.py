"""Call drivers: how a paid call is actually placed.

``simulated`` runs the call in this process; ``esl`` places a real call on
the sandbox FreeSWITCH. See docs/TELEPHONY.md.
"""
from __future__ import annotations

from ..contracts import CallDriver, CallListener, EventSink
from ..settings import Settings, SettingsError
from .esl_driver import EslDriver
from .simulated import SimulatedDriver

__all__ = ["build_driver", "EslDriver", "SimulatedDriver"]


def build_driver(settings: Settings, events: EventSink, listener: CallListener) -> CallDriver:
    """``events`` is part of the factory contract and is not used: the service
    writes the call's timeline itself from what the listener is told, and
    every switch fact it needs travels in ``CallEnded.detail``."""
    if settings.call_driver == "simulated":
        return SimulatedDriver(listener)
    if settings.call_driver == "esl":
        return EslDriver(settings, listener)
    raise SettingsError("X402_CALL_DRIVER must be simulated or esl")
