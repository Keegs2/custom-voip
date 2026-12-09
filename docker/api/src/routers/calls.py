"""Legacy call routes of the portal (``/v1/calls`` and ``/calls``). Deprecated.

The product API is ``/v2/calls`` (docs/PV_FOUNDATION_CONTRACT.md K6). These
routes remain for the portal's session users and are thin wrappers over the
same code (``pv.calls``): the same ownership, destination, URL, rate,
concurrency and balance checks, the same asynchronous placement, the same
call state. They accept a portal session only; an API key never reaches them.

``GET /calls/live`` is the UCaaS live-call view and is not part of this.
"""
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, field_validator
from typing import Optional
import re
from db import database as db
from auth.dependencies import (
    get_customer_filter, require_api_product, require_ucaas,
)
from pv import calls as pv_calls
from pv import dispatcher, ids
from pv.errors import PVError
from services.validators import validate_callback_url
from services.esl_client import (
    get_call_status,
    transfer_call_confirmed,
    get_esl_client,
)


router = APIRouter()

# E.164: '+' then 1-15 digits (leading digit 1-9). This is the ONLY accepted form
# for the phone-number fields that flow into the FreeSWITCH ESL originate string.
# LOW-11: re.ASCII so ``\d`` matches ONLY [0-9] (never Unicode digits).
_E164_RE = re.compile(r"^\+[1-9]\d{1,14}$", re.ASCII)
# NANP 10-digit (5087282017) or 11-digit with leading 1 (15087282017) — normalized
# to E.164 for caller convenience, same as rcf.validate_e164.
_NANP_RE = re.compile(r"^1?[2-9]\d{9}$", re.ASCII)
# Any ASCII control char (NUL..US, DEL) — includes CR/LF/TAB. NONE of these may
# reach the ESL originate string: an embedded newline is an ESL command-injection
# vector (see esl_client._assert_esl_safe for the boundary defense).
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# MEDIUM-7: a live-call CONTROL command (uuid_transfer/uuid_send_dtmf/uuid_kill)
# is built as space-delimited ESL args, so a value with an embedded SPACE injects
# extra args (e.g. target "9999 XML public" overrides the dialplan/context and
# re-routes the call). The newline guard (_assert_esl_safe) does NOT stop spaces —
# these token regexes do. A transfer target is a single number/extension token; a
# DTMF string is only dial digits.
_XFER_TARGET_RE = re.compile(r"^[0-9A-D*#+]+$", re.ASCII)
_DTMF_DIGITS_RE = re.compile(r"^[0-9A-D*#]+$", re.ASCII)


def _portal_error(exc: PVError) -> HTTPException:
    """A ``pv`` error in the portal's ``{"detail": ...}`` shape."""
    return HTTPException(status_code=exc.status_code, detail=exc.message,
                         headers=exc.headers or None)


def _validate_transfer_target(value: str) -> str:
    """Validate a transfer ``target`` (MEDIUM-7): a single E.164/NANP number
    (normalized) or a bare extension token — NEVER anything with a space, which
    would inject dialplan/context args into ``uuid_transfer``. Raises 400."""
    v = (value or "").strip()
    if not v:
        raise HTTPException(status_code=400, detail="Transfer requires target")
    if _CONTROL_RE.search(v):
        raise HTTPException(status_code=400, detail="target contains illegal characters")
    if _E164_RE.match(v) or _NANP_RE.match(v):
        try:
            return _normalize_e164(v, "target")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if _XFER_TARGET_RE.match(v):
        return v
    raise HTTPException(
        status_code=400,
        detail="target must be an E.164 number or a bare extension (digits/A-D/*/#)",
    )


def _normalize_e164(value: str, field: str) -> str:
    """Validate + normalize a phone number to E.164 for ESL origination.

    Rejects control characters (CR/LF injection) and anything that is not a clean
    E.164 / NANP number. Raises ValueError (→ 422) on any violation so a malformed
    or malicious value never reaches FreeSWITCH."""
    if value is None:
        raise ValueError(f"{field} is required")
    v = value.strip()
    if not v:
        raise ValueError(f"{field} must not be empty")
    if _CONTROL_RE.search(v):
        raise ValueError(f"{field} contains illegal control characters")
    if _E164_RE.match(v):
        return v
    if _NANP_RE.match(v):
        digits = v if v.startswith("1") and len(v) == 11 else "1" + v
        return "+" + digits
    raise ValueError(
        f"{field} must be E.164 (e.g. +15087282017); got an invalid value"
    )


class CallCreate(BaseModel):
    from_did: str
    to: str
    webhook_url: Optional[str] = None
    status_callback: Optional[str] = None
    timeout: int = 60
    caller_id: Optional[str] = None

    @field_validator("from_did", "to")
    @classmethod
    def _validate_required_phone(cls, v: str, info) -> str:
        return _normalize_e164(v, info.field_name)

    @field_validator("caller_id")
    @classmethod
    def _validate_caller_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v.strip() == "":
            return None
        return _normalize_e164(v, "caller_id")

    @field_validator("webhook_url", "status_callback")
    @classmethod
    def _validate_urls(cls, v: Optional[str], info) -> Optional[str]:
        """C4 (write time): a clean http(s) URL. ``pv.urls`` checks where it
        points when the call is created."""
        return validate_callback_url(v, info.field_name)

    @field_validator("timeout")
    @classmethod
    def _validate_timeout(cls, v: int) -> int:
        if v < 1 or v > 600:
            raise ValueError("timeout must be between 1 and 600 seconds")
        return v


class CallUpdate(BaseModel):
    action: str  # hangup | transfer | redirect | dtmf
    target: Optional[str] = None      # transfer destination / redirect URL
    digits: Optional[str] = None      # for action=dtmf

    @field_validator("digits")
    @classmethod
    def _validate_digits(cls, v: Optional[str]) -> Optional[str]:
        """DTMF digits are 0-9/A-D/*/# only (MEDIUM-7: no spaces → no
        uuid_send_dtmf arg injection)."""
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not _DTMF_DIGITS_RE.match(v):
            raise ValueError("digits must contain only 0-9, A-D, *, #")
        return v


def _call_sid(call_id: str) -> Optional[str]:
    """The call SID of a legacy call id (the channel UUID), or None."""
    try:
        return ids.call_sid_from_uuid(call_id)
    except ValueError:
        return None


@router.post("", dependencies=[Depends(require_api_product)], deprecated=True)
async def create_call(
    call: CallCreate,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Place an outbound call (deprecated: use ``POST /v2/calls``).

    Tenant-scoped: a non-admin may only originate from a number of their own
    customer; another customer's number answers the same 404 as an unknown
    one. The call is queued and placed in the background; the answer is the
    queued call.
    """
    number = await db.fetch_one(
        """SELECT customer_id, voice_url FROM api_dids
            WHERE did = ANY($1::text[]) AND enabled = true LIMIT 1""",
        pv_calls.did_spellings(call.from_did),
    )
    if not number or (customer_filter is not None and number["customer_id"] != customer_filter):
        raise HTTPException(status_code=404, detail="From DID not found or not enabled")
    if call.caller_id and call.caller_id != call.from_did:
        raise HTTPException(status_code=422, detail="caller_id must be the from_did")
    try:
        created = await pv_calls.create_call(
            number["customer_id"], customer_filter is None,
            from_number=call.from_did, to=call.to,
            url=call.webhook_url or number["voice_url"],
            status_callback=call.status_callback,
            timeout=min(max(call.timeout, pv_calls.MIN_RING_TIMEOUT), pv_calls.MAX_RING_TIMEOUT),
        )
    except PVError as exc:
        raise _portal_error(exc) from None
    dispatcher.kick()
    return {
        "call_id": ids.call_uuid_from_sid(created["call_sid"]),
        "call_sid": created["call_sid"],
        "status": created["status"],
        "from": created["from_number"],
        "to": created["to_number"],
    }


@router.get("/live", dependencies=[Depends(require_ucaas)])
async def list_live_calls(
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List LIVE calls from the Phase 5 ESL in-memory live-call registry.

    Tenant-scoped: non-admins (``customer_filter`` set) see only calls tagged
    with their own customer_id; admins (None) see all. Hung-up calls (still
    lingering in the registry within their prune TTL) are excluded — this is the
    in-progress view.

    Degrades gracefully when ESL is disconnected: the registry is in-memory and
    is NOT cleared on disconnect, so this returns the last-known calls with
    ``esl_connected=false`` rather than erroring — never a 500.

    PROD-3: cross-worker consistency. Reads come from ``live_snapshot()`` which
    unions this worker's in-memory registry with the Redis-mirrored calls written
    by all workers, so the result is consistent across the 4 uvicorn workers even
    if one worker's ESL connection is momentarily reconnecting. Degrades to the
    local registry when Redis is unavailable — never a 500.
    """
    client = get_esl_client()
    calls = []
    for c in await client.live_snapshot():
        if c.get("state") == "hungup":
            continue
        if customer_filter is not None and c.get("customer_id") != customer_filter:
            continue
        calls.append({
            "uuid": c.get("uuid"),
            "customer_id": c.get("customer_id"),
            "caller": c.get("caller"),
            "dest": c.get("dest"),
            "direction": c.get("direction"),
            "state": c.get("state"),
            "answered_at": c.get("answered_at"),
        })
    return {
        "esl_connected": client.connected,
        "count": len(calls),
        "calls": calls,
    }


async def _resolve_call_owner(call_id: str) -> Optional[int]:
    """The customer that owns a call the Programmable Voice tables do not
    know (SEC-1): the ESL live-call registry, then ``active_calls`` and
    ``cdrs`` rows written before those tables existed. None when unknown —
    callers treat None as "deny for non-admins"."""
    live = get_esl_client().get_call(call_id)
    if live is not None and live.customer_id is not None:
        return live.customer_id
    row = await db.fetch_one(
        "SELECT customer_id FROM active_calls WHERE uuid::text = $1::text", call_id
    )
    if row and row["customer_id"] is not None:
        return row["customer_id"]
    row = await db.fetch_one(
        "SELECT customer_id FROM cdrs WHERE uuid = $1 ORDER BY start_time DESC LIMIT 1",
        call_id,
    )
    if row:
        return row["customer_id"]
    return None


def _deny_cross_tenant(owner: Optional[int], customer_filter: Optional[int]) -> None:
    """404 when a non-admin (``customer_filter`` set) does not own the call.
    A cross-tenant id is indistinguishable from a missing one."""
    if customer_filter is not None and owner != customer_filter:
        raise HTTPException(status_code=404, detail="Call not found")


async def _pv_call(call_id: str, customer_filter: Optional[int]):
    """The call as ``pv_calls`` holds it, scoped to the caller; None when the
    Programmable Voice tables do not know it (or it is another customer's)."""
    sid = _call_sid(call_id)
    if sid is None:
        return None
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        return await pv_calls.get_call(conn, sid, customer_filter)


@router.get("/{call_id}", dependencies=[Depends(require_api_product)], deprecated=True)
async def get_call(
    call_id: str,
    customer_filter: Optional[int] = Depends(get_customer_filter),
):
    """Call status by id (deprecated: use ``GET /v2/calls/{call_sid}``).
    Tenant-scoped: another customer's call is a 404."""
    call = await _pv_call(call_id, customer_filter)
    if call is not None:
        return {
            "call_id": call_id,
            "call_sid": call["call_sid"],
            "status": call["status"],
            "direction": call["direction"],
            "from": call["from_number"],
            "to": call["to_number"],
            "start_time": str(call["started_at"] or call["created_at"]),
            "answer_time": str(call["answered_at"]) if call["answered_at"] else None,
            "end_time": str(call["ended_at"]) if call["ended_at"] else None,
            "duration_seconds": call["duration_seconds"],
            "hangup_cause": call["hangup_cause"],
        }

    # A call from before the Programmable Voice tables: the old rows.
    owner = await _resolve_call_owner(call_id)
    _deny_cross_tenant(owner, customer_filter)

    active = await db.fetch_one(
        """
        SELECT uuid, customer_id, product_type, direction, caller_id, destination,
               start_time, answer_time, state
        FROM active_calls WHERE uuid::text = $1::text
        """,
        call_id
    )
    if active:
        fs_status = await get_call_status(call_id)
        return {
            "call_id": call_id,
            "status": fs_status.get("state", active["state"]),
            "direction": active["direction"],
            "from": active["caller_id"],
            "to": active["destination"],
            "start_time": str(active["start_time"]),
            "answer_time": str(active["answer_time"]) if active["answer_time"] else None,
        }

    cdr = await db.fetch_one(
        """
        SELECT uuid, direction, caller_id, destination, start_time,
               answer_time, end_time, duration_ms, hangup_cause
        FROM cdrs WHERE uuid = $1
        ORDER BY start_time DESC LIMIT 1
        """,
        call_id
    )
    if cdr:
        return {
            "call_id": call_id,
            "status": "completed",
            "direction": cdr["direction"],
            "from": cdr["caller_id"],
            "to": cdr["destination"],
            "start_time": str(cdr["start_time"]),
            "end_time": str(cdr["end_time"]),
            "duration_seconds": (cdr["duration_ms"] or 0) / 1000,
            "hangup_cause": cdr["hangup_cause"]
        }

    raise HTTPException(status_code=404, detail="Call not found")


@router.post("/{call_id}/update", dependencies=[Depends(require_api_product)], deprecated=True)
async def update_call(
    call_id: str,
    update: CallUpdate,
    customer_filter: Optional[int] = Depends(get_customer_filter),
):
    """Control a live call (deprecated: use ``POST /v2/calls/{call_sid}/actions``).

    Actions: ``hangup``, ``redirect`` (``target`` = the new instruction URL),
    ``dtmf`` (``digits``) — the same code as the public API — and ``transfer``
    (``target`` = a number or extension), which only these routes have.
    Tenant-scoped: another customer's call is a 404.
    """
    call = await _pv_call(call_id, customer_filter)
    if call is None:
        raise HTTPException(status_code=404, detail="Active call not found")

    action = update.action
    try:
        if action == "hangup":
            await pv_calls.hangup(call)
            return {"call_id": call_id, "action": "hangup", "status": "success"}

        if action == "redirect":
            if not (update.target or "").strip():
                raise HTTPException(status_code=400,
                                    detail="Redirect requires target (new instruction URL)")
            await pv_calls.redirect(call, customer_filter is None, update.target.strip(), "POST")
            return {"call_id": call_id, "action": "redirect", "voice_url": update.target.strip(),
                    "status": "success"}

        if action == "dtmf":
            if not update.digits:
                raise HTTPException(status_code=400, detail="DTMF requires digits")
            await pv_calls.send_digits(call, update.digits)
            return {"call_id": call_id, "action": "dtmf", "digits": update.digits,
                    "status": "success"}
    except PVError as exc:
        raise _portal_error(exc) from None

    if action == "transfer":
        # MEDIUM-7: reject a target that could inject extra uuid_transfer args.
        target = _validate_transfer_target(update.target)
        if call["status"] != "in-progress":
            raise HTTPException(status_code=409, detail="The call is not in progress.")
        result = await transfer_call_confirmed(call_id, target)
        if not result["ok"]:
            raise HTTPException(status_code=500, detail="Failed to transfer call")
        return {"call_id": call_id, "action": "transfer", "target": target,
                "status": "success", "confirmed": result["confirmed"]}

    raise HTTPException(status_code=400, detail=f"Unknown action: {action}")
