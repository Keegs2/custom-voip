"""Build-a-Bot REST routes (contract B4). Thin: every route delegates to
``services/bots``.

Three routers, mounted in ``main.py`` in this order (the first two must come
before the third so ``/bots/status`` and ``/bots/fs/...`` are never read as a
bot id):

* ``status_router`` — ``GET /bots/status``. Writer gate only: never 404 / 500
  for a signed-in user, whatever the switches say.
* ``fs_router`` — ``POST /bots/fs/conversations``, the FreeSWITCH result
  ingest (B6). JWT-exempt in the middleware; authenticated by the ingest
  secret. Not behind ``BOTS_ENABLED``: a result of a call that already
  happened is always kept.
* ``router`` — everything else, behind ``require_bots_switch`` (404 while
  ``BOTS_ENABLED`` is off), the writer gate and ``require_bots`` (403
  ``product_not_enabled`` for a customer without ``bots_enabled``; platform
  admins exempt).

Within ``router`` the fixed paths are declared before ``/{bot_id}``.
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.responses import ORJSONResponse
from pydantic import BaseModel, ConfigDict

from auth.dependencies import WRITER_ROLES, get_current_user, get_customer_entitlements, has_bots
from auth.ingest import ingest_auth_error, ingest_secret_ok
from services.bots import (
    conversations, engine, molds, outbound, settings, store, voices,
)
from services.bots.store import Caller

status_router = APIRouter()
fs_router = APIRouter()
router = APIRouter()


def caller_of(user: dict = Depends(get_current_user)) -> Caller:
    return Caller.from_claims(user)


def issues_handler(_request: Request, exc: store.BotIssuesError) -> ORJSONResponse:
    """422 ``{"detail": "validation_failed", "issues": [...]}`` (registered in main.py)."""
    return ORJSONResponse(status_code=422, content=exc.body())


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class BotCreate(BaseModel):
    customer_id: Optional[int] = None
    name: str
    mold: str
    mode: Optional[str] = None


class BotUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    voice: Optional[str] = None
    answers: Optional[dict] = None
    developer: Optional[dict] = None
    include_transcript: Optional[bool] = None

    def changes(self) -> dict:
        """Only the fields the request sent. ``developer: null`` clears the
        developer settings; ``answers: null`` empties the answers; a null name,
        voice or include_transcript is ignored."""
        out = {}
        for key in self.model_fields_set:
            value = getattr(self, key)
            if value is None and key in ("name", "voice", "include_transcript"):
                continue
            out[key] = value if not (key == "answers" and value is None) else {}
        return out


class NumberBody(BaseModel):
    did: Optional[str]


# ---------------------------------------------------------------------------
# Status (B4) — never 404 / 500 for a signed-in user
# ---------------------------------------------------------------------------
@status_router.get("/status")
async def bots_status(caller: Caller = Depends(caller_of)) -> dict:
    enabled = settings.bots_enabled()
    entitled = caller.is_admin
    if not entitled and caller.customer_id is not None:
        try:
            entitled = has_bots(await get_customer_entitlements(caller.customer_id))
        except Exception:  # noqa: BLE001 — a status read never fails
            entitled = False
    return {
        "product_enabled": enabled,
        "entitled": entitled,
        "can_write": enabled and entitled and caller.role in WRITER_ROLES,
        "engine_ready": await engine.engine_ready() if enabled else False,
        "email_configured": settings.email_configured(),
    }


# ---------------------------------------------------------------------------
# FreeSWITCH result ingest (B6)
# ---------------------------------------------------------------------------
@fs_router.post("/fs/conversations")
async def ingest_conversation(request: Request):
    if not ingest_secret_ok(request):
        return ingest_auth_error()
    try:
        body = json.loads(await request.body() or b"null")
    except (ValueError, UnicodeDecodeError):
        body = None
    status, payload = await conversations.ingest(body)
    return ORJSONResponse(status_code=status, content=payload)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
@router.get("/molds")
async def list_molds() -> list:
    return molds.public_registry()


@router.get("/voices")
async def list_voices() -> list:
    return voices.list_voices()


# ---------------------------------------------------------------------------
# Customer-wide lists
# ---------------------------------------------------------------------------
@router.get("")
async def list_bots(customer_id: Optional[int] = None, caller: Caller = Depends(caller_of)):
    return await store.list_bots(caller, customer_id)


@router.post("", status_code=201)
async def create_bot(body: BotCreate, caller: Caller = Depends(caller_of)):
    mode = body.mode or ("developer" if body.mold == molds.CUSTOM_MOLD else "guided")
    return await store.create_bot(caller, customer_id=body.customer_id, name=body.name,
                                  mold=body.mold, mode=mode)


@router.get("/numbers/available")
async def available_numbers(customer_id: Optional[int] = None,
                            caller: Caller = Depends(caller_of)):
    return await store.available_numbers(caller, customer_id)


@router.get("/collections")
async def list_collections(customer_id: Optional[int] = None, bot_id: Optional[int] = None,
                           limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                           caller: Caller = Depends(caller_of)):
    return await conversations.list_collections(caller, customer_id=customer_id, bot_id=bot_id,
                                                limit=limit, offset=offset)


@router.get("/usage")
async def usage(customer_id: Optional[int] = None,
                date_from: Optional[str] = Query(None, alias="from"),
                date_to: Optional[str] = Query(None, alias="to"),
                caller: Caller = Depends(caller_of)):
    return await conversations.usage(caller, customer_id=customer_id, date_from=date_from,
                                     date_to=date_to)


@router.get("/do-not-call")
async def list_do_not_call(customer_id: Optional[int] = None,
                           limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                           caller: Caller = Depends(caller_of)):
    return await conversations.list_do_not_call(caller, customer_id=customer_id, limit=limit,
                                                offset=offset)


@router.delete("/do-not-call/{entry_id}", status_code=204)
async def delete_do_not_call(entry_id: int, caller: Caller = Depends(caller_of)):
    await conversations.delete_do_not_call(caller, entry_id)
    return Response(status_code=204)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: int, caller: Caller = Depends(caller_of)):
    return await conversations.get_conversation(caller, conversation_id)


@router.get("/jobs/{job_id}")
async def get_job(job_id: int, caller: Caller = Depends(caller_of)):
    return await outbound.get_job(caller, job_id)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: int, caller: Caller = Depends(caller_of)):
    return await outbound.cancel_job(caller, job_id)


# ---------------------------------------------------------------------------
# One bot
# ---------------------------------------------------------------------------
@router.get("/{bot_id}")
async def get_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.get_bot(caller, bot_id)


@router.put("/{bot_id}")
async def update_bot(bot_id: int, body: BotUpdate, caller: Caller = Depends(caller_of)):
    return await store.update_bot(caller, bot_id, body.changes())


@router.delete("/{bot_id}", status_code=204)
async def delete_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    await store.delete_bot(caller, bot_id)
    return Response(status_code=204)


@router.post("/{bot_id}/validate")
async def validate_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.validate(caller, bot_id)


@router.post("/{bot_id}/publish")
async def publish_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.publish(caller, bot_id)


@router.post("/{bot_id}/pause")
async def pause_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.set_paused(caller, bot_id, True)


@router.post("/{bot_id}/resume")
async def resume_bot(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.set_paused(caller, bot_id, False)


@router.get("/{bot_id}/versions")
async def list_versions(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.list_versions(caller, bot_id)


@router.put("/{bot_id}/number")
async def set_number(bot_id: int, body: NumberBody, caller: Caller = Depends(caller_of)):
    return await store.set_number(caller, bot_id, body.did)


@router.get("/{bot_id}/test")
async def test_code(bot_id: int, caller: Caller = Depends(caller_of)):
    return await store.test_info(caller, bot_id)


@router.get("/{bot_id}/conversations")
async def list_conversations(bot_id: int,
                             date_from: Optional[str] = Query(None, alias="from"),
                             date_to: Optional[str] = Query(None, alias="to"),
                             outcome: Optional[str] = None,
                             limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                             caller: Caller = Depends(caller_of)):
    return await conversations.list_conversations(
        caller, bot_id, date_from=date_from, date_to=date_to, outcome=outcome,
        limit=limit, offset=offset)


@router.post("/{bot_id}/jobs", status_code=201)
async def create_job(bot_id: int, body: dict = Body(...), caller: Caller = Depends(caller_of)):
    return await outbound.create_job(caller, bot_id, body)


@router.get("/{bot_id}/jobs")
async def list_jobs(bot_id: int, caller: Caller = Depends(caller_of)):
    return await outbound.list_jobs(caller, bot_id)
