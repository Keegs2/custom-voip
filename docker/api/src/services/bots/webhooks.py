"""The developer completion webhook (contract B3 ``completion_webhook_url``).

After each conversation of a developer bot the result (B6 shape; the
transcript only when the bot has ``include_transcript``) is POSTed as JSON to
the bot's URL, from the outbox, by the worker.

Signature (``X-Revup-Signature``) with the customer's existing webhook signing
secret: ``base64(HMAC_SHA256(secret, url + raw_body))`` — the platform's
signing string (``services/webhook_signing.py``: the URL followed by the
parameters) where the parameters are the raw JSON body. A receiver verifies by
recomputing it over the exact bytes it received.

The URL is re-checked at send time (https, public address, DNS resolved to a
public address), and redirects are not followed.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
from typing import Awaitable, Callable

from db import database as db
from services.bots import outbox
from services.bots.store import jsonb
from services.webhook_signing import SIGNATURE_HEADER, is_safe_webhook_url

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10.0
USER_AGENT = "Granite-CRAG-Build-a-Bot/1"


def sign(secret: str, url: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), url.encode("utf-8") + body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


async def _http_post(url: str, body: bytes, headers: dict) -> int:
    import httpx
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        response = await client.post(url, content=body, headers=headers)
        return response.status_code


#: Test seam: ``post(url, body, headers) -> status code``.
post: Callable[[str, bytes, dict], Awaitable[int]] = _http_post


async def drain(limit: int = 10) -> int:
    pool = await db.get_pool()
    delivered = 0
    async with pool.acquire() as conn:
        await outbox.release_stale(conn)
        for row in await outbox.claim(conn, "webhook", limit):
            payload = jsonb(row["payload"]) or {}
            url = payload.get("url") or ""
            secret = await conn.fetchval(
                "SELECT webhook_signing_secret FROM customers WHERE id = $1::int",
                row["customer_id"])
            if not secret:
                await outbox.finish(conn, row, ok=False, error="no webhook signing secret",
                                    final_status="failed")
                continue
            if not await asyncio.to_thread(is_safe_webhook_url, url):
                await outbox.finish(conn, row, ok=False, error="url is not a public address",
                                    final_status="failed")
                continue
            body = json.dumps(payload.get("body") or {}, separators=(",", ":")).encode("utf-8")
            headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT,
                       SIGNATURE_HEADER: sign(secret, url, body)}
            try:
                status = await post(url, body, headers)
                ok, error = 200 <= status < 300, f"HTTP {status}"
            except Exception as exc:  # noqa: BLE001
                ok, error = False, type(exc).__name__
            await outbox.finish(conn, row, ok=ok, error=None if ok else error)
            delivered += 1 if ok else 0
    return delivered
