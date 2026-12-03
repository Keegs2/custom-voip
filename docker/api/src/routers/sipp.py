"""SIPp load testing endpoints (admin only).

This router provides a preset list, a status probe and a run endpoint for SIPp
load tests. The runner is a separate service; when ``SIPP_SERVICE_URL`` is
empty there is NO runner and the API says so plainly: ``GET /status`` returns
``{"configured": false}`` and ``POST /run`` returns 501. Nothing is simulated.
"""
import logging
import os
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from typing import Optional

from auth.dependencies import require_admin

router = APIRouter()
logger = logging.getLogger(__name__)

# Set to the SIPp runner service URL when available (e.g., "http://sipp:8001")
SIPP_SERVICE_URL = os.getenv("SIPP_SERVICE_URL", "")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class SippRunConfig(BaseModel):
    preset_id: Optional[int] = None
    remote_host: str
    remote_port: int = 5060
    call_rate: int = 1
    call_limit: int = 10
    duration_seconds: Optional[int] = None
    scenario: Optional[str] = None
    extra_args: Optional[str] = None

    @field_validator("remote_host")
    @classmethod
    def validate_host(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("remote_host is required")
        # A bare host name or IP address — it becomes a command argument of
        # the load generator.
        if not re.fullmatch(r"[A-Za-z0-9.\-:]{1,253}", v):
            raise ValueError("remote_host must be a host name or IP address")
        return v

    @field_validator("remote_port")
    @classmethod
    def validate_port(cls, v: int) -> int:
        if v < 1 or v > 65535:
            raise ValueError("remote_port must be between 1 and 65535")
        return v

    @field_validator("scenario")
    @classmethod
    def validate_scenario(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", v):
            raise ValueError("scenario must be a scenario name")
        return v

    @field_validator("extra_args")
    @classmethod
    def validate_extra_args(cls, v: Optional[str]) -> Optional[str]:
        # Free-form arguments to a load generator are not accepted.
        if v is not None and v.strip():
            raise ValueError("extra_args is not supported")
        return None

    @field_validator("call_rate")
    @classmethod
    def validate_call_rate(cls, v: int) -> int:
        if v < 1 or v > 1000:
            raise ValueError("call_rate must be between 1 and 1000")
        return v

    @field_validator("call_limit")
    @classmethod
    def validate_call_limit(cls, v: int) -> int:
        if v < 1 or v > 100000:
            raise ValueError("call_limit must be between 1 and 100000")
        return v


# ---------------------------------------------------------------------------
# Hardcoded presets
# ---------------------------------------------------------------------------

PRESETS = [
    {
        "id": 1,
        "name": "Registration Test",
        "description": "Send SIP REGISTER requests to verify registration handling. "
                       "Low rate, useful for verifying auth and connectivity.",
        "defaults": {
            "call_rate": 1,
            "call_limit": 10,
            "duration_seconds": 30,
            "scenario": "register",
        },
    },
    {
        "id": 2,
        "name": "Basic Call Test",
        "description": "Place a small number of calls to verify INVITE/BYE flow. "
                       "Each call lasts ~10 seconds with proper RTP.",
        "defaults": {
            "call_rate": 1,
            "call_limit": 5,
            "duration_seconds": 60,
            "scenario": "uac",
        },
    },
    {
        "id": 3,
        "name": "CPS Stress Test",
        "description": "Ramp up call setup rate to test CPS handling and throttling. "
                       "Useful for validating CPS tier enforcement.",
        "defaults": {
            "call_rate": 10,
            "call_limit": 100,
            "duration_seconds": 30,
            "scenario": "uac_short",
        },
    },
    {
        "id": 4,
        "name": "Concurrent Call Load",
        "description": "Establish many concurrent calls to test call path capacity. "
                       "Calls are held open for the full duration.",
        "defaults": {
            "call_rate": 5,
            "call_limit": 50,
            "duration_seconds": 120,
            "scenario": "uac_long",
        },
    },
    {
        "id": 5,
        "name": "404 Rejection Test",
        "description": "Send INVITEs to non-existent destinations to verify proper "
                       "404 handling and that rejected calls are logged correctly.",
        "defaults": {
            "call_rate": 5,
            "call_limit": 20,
            "duration_seconds": 30,
            "scenario": "uac_404",
        },
    },
    {
        "id": 6,
        "name": "OPTIONS Ping",
        "description": "Send SIP OPTIONS requests for keepalive / availability testing. "
                       "Lightweight, no call setup.",
        "defaults": {
            "call_rate": 10,
            "call_limit": 100,
            "duration_seconds": 30,
            "scenario": "options",
        },
    },
]


# ---------------------------------------------------------------------------
# Runner adapter
# ---------------------------------------------------------------------------
# The runner (docker/sipp/sipp_api.py) is the ONLY thing that sends SIP. The
# API is the only path to it (nginx does not proxy to the runner). The runner
# speaks its own schema:
#
#   GET  <SIPP_SERVICE_URL>/sipp/presets -> [{id: str, name, description,
#                                             defaults: {target, rate, calls, timeout, duration}}]
#   POST <SIPP_SERVICE_URL>/sipp/run     <- {preset?, target?, rate?, calls?, timeout?, duration?}
#                                        -> {status, preset, config, results, verdict, raw_output}
#
# The runner chooses the SIP destination host from ITS environment
# (SIPP_TARGET_HOST) — a caller never does — so ``remote_host`` /
# ``remote_port`` are accepted for shape compatibility and NOT forwarded.
# These helpers translate between that schema and the shapes this router has
# always returned to the UI.

RUNNER_RATE_MAX = 500
RUNNER_CALLS_MAX = 10000
RUNNER_TIMEOUT_MIN, RUNNER_TIMEOUT_MAX = 5, 600


def _runner_base() -> str:
    return (SIPP_SERVICE_URL or "").strip().rstrip("/")


def _preset_from_runner(index: int, preset: dict) -> dict:
    """Runner preset -> the UI preset shape (numeric id, UI field names)."""
    d = preset.get("defaults") or {}
    return {
        "id": index + 1,
        "name": preset.get("name") or str(preset.get("id")),
        "description": preset.get("description"),
        "defaults": {
            "call_rate": d.get("rate", 1),
            "call_limit": d.get("calls", 1),
            "duration_seconds": d.get("timeout", 10),
            # The runner's preset id; sent back as ``scenario`` on /run.
            "scenario": preset.get("id"),
        },
    }


async def _runner_presets() -> list[dict]:
    """The runner's own presets (raw). Raises HTTPException when unreachable."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{_runner_base()}/sipp/presets")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Cannot reach the SIPp runner")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="SIPp runner returned an error")
    data = resp.json()
    return data if isinstance(data, list) else []


def build_runner_request(config: "SippRunConfig", runner_presets: list[dict]) -> dict:
    """Translate the UI's run config into the runner's request body."""
    ids = [str(p.get("id")) for p in runner_presets]
    preset = None
    if config.scenario and config.scenario in ids:
        preset = config.scenario
    elif config.preset_id is not None and 1 <= config.preset_id <= len(ids):
        preset = ids[config.preset_id - 1]
    body: dict = {
        "rate": min(config.call_rate, RUNNER_RATE_MAX),
        "calls": min(config.call_limit, RUNNER_CALLS_MAX),
    }
    if preset:
        body["preset"] = preset
    if config.duration_seconds is not None:
        body["timeout"] = max(RUNNER_TIMEOUT_MIN,
                              min(int(config.duration_seconds), RUNNER_TIMEOUT_MAX))
    return body


def map_runner_response(config: "SippRunConfig", data: dict) -> dict:
    """Runner response -> the run shape the UI reads."""
    results = data.get("results") or {}
    verdict = data.get("verdict")
    if verdict not in ("PASS", "WARN", "FAIL"):
        verdict = "FAIL"
    return {
        "simulated": False,
        "status": data.get("status"),
        "verdict": verdict,
        "config": config.model_dump(),
        # What the runner actually ran (its target comes from its environment).
        "runner_config": data.get("config"),
        "results": {
            "calls_attempted": results.get("total_calls", 0),
            "calls_completed": results.get("successful", 0),
            "calls_failed": results.get("failed", 0),
            # SIPp's summary does not report response times.
            "avg_response_ms": None,
            "max_response_ms": None,
            "retransmissions": results.get("retransmissions", 0),
            "effective_cps": results.get("effective_cps"),
            "elapsed_seconds": results.get("elapsed_seconds"),
            "peak_concurrent": results.get("peak_concurrent"),
            "timeouts": results.get("timeouts"),
            "raw_output": data.get("raw_output"),
        },
    }


def sipp_configured() -> bool:
    """True when a SIPp runner service URL is configured."""
    return bool(_runner_base())


# ---------------------------------------------------------------------------
# Endpoints (admin only)
# ---------------------------------------------------------------------------

@router.get("/status")
async def sipp_status(admin: dict = Depends(require_admin)):
    """``{"configured": bool}`` — whether a SIPp runner is wired to this API.
    The UI shows "not configured" when false. No I/O: it cannot fail."""
    return {"configured": sipp_configured()}


@router.get("/presets")
async def list_presets(admin: dict = Depends(require_admin)):
    """The test presets, in the UI's shape.

    With a runner configured these are the RUNNER's presets (what it can
    really run). Without one, the built-in descriptions are returned so the
    page renders; nothing can be run (``GET /status`` says so)."""
    if not sipp_configured():
        return PRESETS
    try:
        return [_preset_from_runner(i, p) for i, p in enumerate(await _runner_presets())]
    except HTTPException:
        # The runner is configured but not answering: an empty list, not a
        # made-up one. /run reports the real error.
        return []


@router.post("/run")
async def run_sipp(config: SippRunConfig, admin: dict = Depends(require_admin)):
    """Run a SIPp test through the runner service.

    * 501 when no runner is configured (nothing is simulated).
    * The request is translated to the runner's schema and its response mapped
      back to ``{simulated: false, verdict, config, results}``.
    """
    if not sipp_configured():
        # Honest answer: there is no runner. Nothing is simulated.
        raise HTTPException(
            status_code=501,
            detail="SIPp runner is not configured on this platform.",
        )

    import httpx
    body = build_runner_request(config, await _runner_presets())
    try:
        async with httpx.AsyncClient(timeout=660) as client:
            resp = await client.post(f"{_runner_base()}/sipp/run", json=body)
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="SIPp runner timed out (test may still be running)",
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Cannot reach the SIPp runner")

    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail="A test is already running")
    if resp.status_code == 400:
        try:
            detail = str(resp.json().get("detail"))[:200]
        except Exception:
            detail = "The SIPp runner rejected the test settings"
        raise HTTPException(status_code=400, detail=detail)
    if resp.status_code != 200:
        logger.warning("SIPp runner returned %s", resp.status_code)
        raise HTTPException(
            status_code=502, detail=f"SIPp runner returned an error ({resp.status_code})"
        )
    try:
        data = resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="SIPp runner returned an unreadable response")
    return map_runner_response(config, data if isinstance(data, dict) else {})
