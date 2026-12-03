"""Shared helpers for the API remediation tests (no live stack).

* puts ``docker/api/src`` on the import path and sets the two secrets the API
  needs at import / call time (test values only);
* mints session tokens with the API's own ``create_access_token``;
* gives an in-process HTTP client (``httpx`` ASGI transport — no server, no
  lifespan, so no Redis / FreeSWITCH is needed).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
API_SRC = REPO / "docker" / "api" / "src"
if str(API_SRC) not in sys.path:
    sys.path.insert(0, str(API_SRC))

# Test-only values. JWT_SECRET_KEY must exist before auth.security is imported.
os.environ.setdefault("JWT_SECRET_KEY", "unit-test-jwt-secret-not-a-real-secret-000")

#: A 40-character ingest secret for tests (>= the 32-character minimum).
INGEST_SECRET = "unit-test-ingest-secret-0123456789abcdef"


def session_token(sub: int = 1, role: str = "user", customer_id=1, **extra) -> str:
    from auth.security import create_access_token
    return create_access_token(
        {"sub": str(sub), "email": f"u{sub}@test.example", "role": role,
         "customer_id": customer_id, **extra}
    )


def bearer(sub: int = 1, role: str = "user", customer_id=1) -> dict:
    return {"Authorization": f"Bearer {session_token(sub, role, customer_id)}"}


def admin_headers(sub: int = 9000) -> dict:
    return bearer(sub, "admin", None)


def app():
    import main
    return main.app


def client():
    """An httpx.AsyncClient bound to the app (use inside ``async with``)."""
    import httpx
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app()), base_url="http://api.test"
    )
