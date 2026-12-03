"""Entry point: ``uvicorn x402demo.main:create --factory --workers 1``.

A factory, so importing this module reads no environment. One worker only:
call timers and call locks live in the process.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI

from .app import create_app
from .settings import Settings


def create() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app(Settings.from_env())
