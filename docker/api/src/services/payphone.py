"""Payphone: the platform API's side of the x402 payments demo.

Contract: docs/PAYPHONE_TAB_CONTRACT.md (P1, P2). The demo (``demos/x402``) is
a separate stack with its own admin token. This module is the only code that
talks to it. It holds the token, builds every upstream path itself and gives
the router a status code and a JSON body to hand back.

The request goes to a configured address and carries a secret, so:

* the address is accepted only as ``http(s)://host[:port]``;
* a path segment taken from a caller is checked against its fixed pattern
  here, again, before it becomes part of a path;
* the token is never logged, returned or put in an error. Transport errors are
  logged by class name only, because their text can quote request headers.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Mapping, Optional

import httpx
import orjson

from db import database as db

logger = logging.getLogger(__name__)

READ_TIMEOUT_SECONDS = 10.0
RUN_TIMEOUT_SECONDS = 30.0
STATUS_TIMEOUT_SECONDS = 3.0

# Path segments a caller may supply. Unanchored: always used with fullmatch
# here and as "^...$" in the router.
ADDRESS = r"0x[0-9a-fA-F]{40}"
CALL_ID = r"call_[0-9a-f]{20}"
RUN_ID = r"run_[0-9a-f]{16}"

_BASE_URL = re.compile(
    r"(https?)://"
    r"([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:]{2,39}\])"
    r"(?::([0-9]{1,5}))?/?"
)
# Visible ASCII only: nothing that could end or fold the Authorization header.
_TOKEN = re.compile(r"[\x21-\x7e]{1,512}")
_SCENARIO = re.compile(r"[a-z][a-z0-9_]{0,39}")

MSG_OFF = "Payphone is not set up on this platform."
MSG_BAD_URL = (
    "Payphone is not set up correctly: PAYPHONE_URL must be a plain "
    "http(s)://host[:port] address."
)
MSG_BAD_TOKEN = "Payphone is not set up correctly: PAYPHONE_ADMIN_TOKEN is missing or not usable."
MSG_UNREACHABLE = "The Payphone demo could not be reached."
MSG_TIMEOUT = "The Payphone demo did not answer in time."
MSG_UPSTREAM_ERROR = "The Payphone demo reported an internal error."
MSG_UNREADABLE = "The Payphone demo gave an answer the platform could not read."
MSG_TOKEN_REFUSED = (
    "The Payphone demo refused the platform's token. PAYPHONE_ADMIN_TOKEN must "
    "match the demo's X402_ADMIN_TOKEN."
)
MSG_READY = "Payphone is ready."
MSG_NOT_HEALTHY = "The Payphone demo answered, but not with a healthy status."


class PayphoneError(Exception):
    """An answer of the proxy itself: ``{"error": code, "message": message}``."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict:
        return {"error": self.code, "message": self.message}


@dataclass(frozen=True)
class Upstream:
    base_url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Reply:
    """The demo's own answer: its status and its JSON body, unchanged."""

    status: int
    body: bytes


_reported: set[str] = set()


def _report_once(problem: str) -> None:
    if problem not in _reported:
        _reported.add(problem)
        logger.warning("Payphone is off: %s", problem)


def read_settings() -> tuple[Optional[Upstream], str]:
    """``(upstream, "")`` when Payphone is configured, else ``(None, reason)``.

    Read on every use, so a corrected environment needs no code path of its own.
    """
    raw_url = (os.getenv("PAYPHONE_URL") or "").strip()
    if not raw_url:
        return None, MSG_OFF
    match = _BASE_URL.fullmatch(raw_url)
    if match is None or (match.group(3) and not 1 <= int(match.group(3)) <= 65535):
        _report_once("PAYPHONE_URL is not a plain http(s)://host[:port] address")
        return None, MSG_BAD_URL
    token = (os.getenv("PAYPHONE_ADMIN_TOKEN") or "").strip()
    if _TOKEN.fullmatch(token) is None:
        _report_once("PAYPHONE_ADMIN_TOKEN is missing or not usable")
        return None, MSG_BAD_TOKEN
    scheme, host, port = match.groups()
    base_url = f"{scheme}://{host}:{port}" if port else f"{scheme}://{host}"
    return Upstream(base_url=base_url, token=token), ""


# ---------------------------------------------------------------------------
# Upstream paths. Everything the demo can be asked for is listed here.
# ---------------------------------------------------------------------------
PATH_HEALTH = "/health"
PATH_INFO = "/v1/info"
PATH_EVENTS = "/v1/admin/events"
PATH_CALLS = "/v1/admin/calls"
PATH_CHANNELS = "/v1/admin/channels"
PATH_BILLING_RUNS = "/v1/admin/billing-runs"
PATH_SUMMARY = "/v1/admin/summary"
PATH_AGENT_STATUS = "/v1/admin/agent/status"
PATH_AGENT_RUN = "/v1/admin/agent/run"


def _segment(pattern: str, value: str) -> str:
    # fullmatch: a "$" anchor alone would accept a trailing newline.
    if re.fullmatch(pattern, value) is None:
        raise ValueError("path segment does not match its pattern")
    return value


def account_path(address: str) -> str:
    return "/v1/accounts/" + _segment(ADDRESS, address)


def call_path(call_id: str) -> str:
    return "/v1/admin/calls/" + _segment(CALL_ID, call_id)


def agent_run_path(run_id: str) -> str:
    return "/v1/admin/agent/runs/" + _segment(RUN_ID, run_id)


# ---------------------------------------------------------------------------
# The shared client
# ---------------------------------------------------------------------------
#: Test seam: a fake upstream (``httpx.MockTransport``). Never set in code.
transport: Optional[httpx.AsyncBaseTransport] = None

_client: Optional[httpx.AsyncClient] = None


def _shared_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        # trust_env=False: no proxy, no .netrc; the request goes where
        # PAYPHONE_URL says and nowhere else.
        _client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=READ_TIMEOUT_SECONDS,
        )
    return _client


async def close_client() -> None:
    """Close the shared client (API shutdown)."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _unreachable(message: str) -> PayphoneError:
    return PayphoneError(502, "payphone_unreachable", message)


async def send(
    method: str,
    path: str,
    *,
    params: Optional[Mapping[str, int]] = None,
    body: Optional[bytes] = None,
    timeout: float = READ_TIMEOUT_SECONDS,
) -> Reply:
    """One request to the demo. ``path`` is always one built in this module.

    Returns the demo's 2xx / 4xx answer. Raises :class:`PayphoneError` when
    Payphone is not configured (503), the demo is unreachable, slow, failing or
    unreadable (502 ``payphone_unreachable``), or it refuses the token (502
    ``payphone_misconfigured``).
    """
    upstream, reason = read_settings()
    if upstream is None:
        raise PayphoneError(503, "payphone_not_configured", reason)
    headers = {"Authorization": f"Bearer {upstream.token}", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        # The httpx timeout bounds each phase; this bounds the whole exchange.
        async with asyncio.timeout(timeout):
            response = await _shared_client().request(
                method,
                upstream.base_url + path,
                params=params,
                content=body,
                headers=headers,
                timeout=timeout,
            )
    except (TimeoutError, httpx.TimeoutException):
        raise _unreachable(MSG_TIMEOUT) from None
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.warning("Payphone: the request to the demo failed (%s)", type(exc).__name__)
        raise _unreachable(MSG_UNREACHABLE) from None

    status = response.status_code
    if status == 401:
        logger.warning("Payphone: the demo refused the platform's token")
        raise PayphoneError(502, "payphone_misconfigured", MSG_TOKEN_REFUSED)
    if status >= 500:
        raise _unreachable(MSG_UPSTREAM_ERROR)
    if not (200 <= status < 300 or 400 <= status < 500):
        # A redirect is not followed, and nothing else is a demo answer.
        raise _unreachable(MSG_UNREADABLE)
    content = response.content
    try:
        orjson.loads(content)
    except orjson.JSONDecodeError:
        raise _unreachable(MSG_UNREADABLE) from None
    if upstream.token.encode() in content:
        logger.warning("Payphone: an answer of the demo was withheld (it carried the token)")
        raise _unreachable(MSG_UNREADABLE)
    return Reply(status=status, body=content)


async def status() -> dict:
    """``{"configured", "reachable", "detail"}``. Never raises."""
    upstream, reason = read_settings()
    if upstream is None:
        return {"configured": False, "reachable": False, "detail": reason}
    try:
        reply = await send("GET", PATH_HEALTH, timeout=STATUS_TIMEOUT_SECONDS)
    except PayphoneError as exc:
        return {"configured": True, "reachable": False, "detail": exc.message}
    except Exception as exc:  # noqa: BLE001 - the status route never fails
        logger.warning("Payphone: the status check failed (%s)", type(exc).__name__)
        return {"configured": True, "reachable": False, "detail": MSG_UNREACHABLE}
    if reply.status != 200:
        return {"configured": True, "reachable": False, "detail": MSG_NOT_HEALTHY}
    return {"configured": True, "reachable": True, "detail": MSG_READY}


def scenario_of(run_request: Mapping) -> Optional[str]:
    """The scenario name of an agent run, for the audit log; None if it is not a name."""
    scenario = run_request.get("scenario")
    if isinstance(scenario, str) and _SCENARIO.fullmatch(scenario):
        return scenario
    return None


async def record_audit(
    action: str,
    *,
    actor: Mapping,
    scenario: Optional[str],
    outcome_status: int,
    ip: Optional[str],
) -> None:
    """Who ran what: a log line and an ``admin_audit_log`` row.

    Best-effort on both, like the platform's other audit writers: a failed
    audit write never changes the answer of the action it describes.
    """
    detail = {"scenario": scenario, "status": outcome_status}
    logger.info(
        "ADMIN_AUDIT action=%s actor_user=%s actor_email=%s detail=%s",
        action, actor.get("sub"), actor.get("email"), detail,
    )
    try:
        actor_sub = actor.get("sub")
        await db.execute(
            """
            INSERT INTO admin_audit_log
                (actor_user_id, actor_email, action, target_type, target_id, detail, ip_address)
            VALUES ($1::int, $2::text, $3::text, 'payphone', $4::text, $5::jsonb, $6::text)
            """,
            int(actor_sub) if actor_sub is not None else None,
            actor.get("email"), action, scenario, json.dumps(detail), ip,
        )
    except Exception:  # noqa: BLE001 - durable audit is best-effort
        logger.warning("Payphone: the audit row for %s could not be written", action)
