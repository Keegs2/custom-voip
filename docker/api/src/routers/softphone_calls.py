"""The signed-in user's own softphone call: add a person, who is on it, and
mute / hold inside a conference. Mechanism and rules:
``services/softphone_conference.py``.

    POST   /softphone/calls/{call_id}/participants          add a person
    DELETE /softphone/calls/{call_id}/participants/pending  stop the ringing
    GET    /softphone/calls/{call_id}/conference            who is on the call
    PUT    /softphone/calls/{call_id}/conference/me         own mute / hold

``call_id`` is the softphone's Verto call id, which is the FreeSWITCH channel
UUID. It is never trusted on its own: every route first checks that the
channel belongs to the caller's own softphone login (``_own_leg``). A call
that is not theirs and a call that does not exist are the same 404.

Who can be added: an active extension of the caller's own customer. A phone
number outside the platform cannot be added here.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.dependencies import get_comms_customer, get_current_user
from db import database as db
from db import redis_client
from services import sip_credentials
from services import softphone_conference as conf

logger = logging.getLogger(__name__)

router = APIRouter()

#: Invitations one user may start per minute (each rings somebody's phone).
ADDS_PER_MINUTE = 10


class AddParticipant(BaseModel):
    #: The extension to add. Any JSON type is accepted so the answer is this
    #: route's own 422, not a type error.
    target: Any = None


class OwnState(BaseModel):
    muted: bool = False
    held: bool = False


def _problem(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _not_found() -> HTTPException:
    return _problem(404, "call_not_found", "That call is no longer in progress.")


async def _own_extension(user: dict, comms_customer: Optional[int]) -> dict:
    """The caller's own active extension (the one their softphone signs in
    with: the same row ``GET /webrtc/credentials`` uses)."""
    row = await db.fetch_one(
        """SELECT e.id, e.extension, e.customer_id, e.display_name
             FROM extensions e
             JOIN customers c ON c.id = e.customer_id
            WHERE e.user_id = $1::int AND e.status = 'active'
              AND c.status = 'active'
              AND ($2::int IS NULL OR e.customer_id = $2::int)
            ORDER BY e.id
            LIMIT 1""",
        int(user["sub"]), comms_customer,
    )
    if not row:
        raise _problem(404, "no_extension", "No softphone extension is assigned to your account.")
    return dict(row)


async def _own_leg(call_id: str, user: dict, comms_customer: Optional[int]) -> tuple[conf.Leg, dict]:
    """The caller's own leg of ``call_id``, or 404. The channel must have been
    created by the caller's own authenticated softphone login."""
    if not conf.UUID_RE.match(call_id or ""):
        raise _not_found()
    ext = await _own_extension(user, comms_customer)
    dump = await conf.dump_channel(call_id)
    if dump is None:
        raise _problem(503, "switch_unavailable", "The phone system is not reachable. Try again.")
    login = f"{ext['extension']}@{sip_credentials.sip_domain(ext['customer_id'])}"
    if not dump or str(dump.get("variable_verto_user") or "") != login:
        raise _not_found()
    return conf.Leg(call_id, dump), ext


async def _names(customer_id: int, extensions: List[str]) -> Dict[str, str]:
    if not extensions:
        return {}
    rows = await db.fetch_all(
        "SELECT extension, display_name FROM extensions "
        "WHERE customer_id = $1::int AND extension = ANY($2::text[])",
        int(customer_id), extensions,
    )
    return {r["extension"]: (r["display_name"] or r["extension"]) for r in rows}


async def _conference_view(own: conf.Leg, ext: dict) -> dict:
    customer_id = int(ext["customer_id"])
    room = conf.conference_room_of(own.dump, customer_id)
    if not room:
        return {
            "in_conference": False,
            "can_add": bool(conf.is_answered(own.dump) and conf.bridged_partner(own.dump)
                            and conf.movable(own.dump)),
            "max_members": conf.MAX_MEMBERS,
            "members": [],
        }
    members = await conf.members_of(room)
    if members is None:
        raise _problem(503, "switch_unavailable", "The phone system is not reachable. Try again.")
    parties = [await conf.party_of_member(m["uuid"]) for m in members]
    names = await _names(customer_id, [p[4:] for p in parties if p.startswith("ext:")])
    view = []
    for m, party in zip(members, parties):
        kind, _, number = party.partition(":")
        view.append({
            "id": m["id"],
            "is_me": m["uuid"] == own.uuid,
            "kind": {"ext": "extension", "pstn": "external"}.get(kind, "unknown"),
            "number": number,
            "name": names.get(number) if kind == "ext" else None,
            "muted": m["muted"],
            "on_hold": m["deaf"],
            "talking": m["talking"],
        })
    view.sort(key=lambda v: (not v["is_me"], v["id"]))
    return {
        "in_conference": True,
        "can_add": len(members) < conf.MAX_MEMBERS,
        "max_members": conf.MAX_MEMBERS,
        "members": view,
    }


@router.get("/calls/{call_id}/conference")
async def get_call_conference(
    call_id: str,
    user: dict = Depends(get_current_user),
    comms_customer: Optional[int] = Depends(get_comms_customer),
):
    """Whether the caller's call is a conference, and who is on it."""
    own, ext = await _own_leg(call_id, user, comms_customer)
    return await _conference_view(own, ext)


@router.post("/calls/{call_id}/participants")
async def add_participant(
    call_id: str,
    body: AddParticipant,
    user: dict = Depends(get_current_user),
    comms_customer: Optional[int] = Depends(get_comms_customer),
):
    """Ring an extension of the caller's customer and, when it answers, make
    the call a conference of everybody on it. Answers when the outcome is
    known (up to the ring time): ``{"status": "joined", "conference"}`` or
    ``{"status": "failed", "reason", "message"}`` with the call untouched."""
    target = body.target if isinstance(body.target, str) else ""
    target = target.strip()
    if not conf.EXTENSION_RE.match(target):
        raise _problem(422, "invalid_target", "Choose a person or enter their extension number.")

    own, ext = await _own_leg(call_id, user, comms_customer)
    customer_id = int(ext["customer_id"])
    if target == ext["extension"]:
        raise _problem(422, "invalid_target", "You are already on this call.")

    row = await db.fetch_one(
        "SELECT extension, display_name FROM extensions "
        "WHERE customer_id = $1::int AND extension = $2::text AND status = 'active'",
        customer_id, target,
    )
    if not row:
        raise _problem(404, "extension_not_found", f"There is no extension {target}.")
    target_name = row["display_name"] or target

    # Fails open without Redis (returns 0): the per-call guards still apply.
    if await redis_client.incr_with_ttl(f"softphone:add:{int(user['sub'])}", 60) > ADDS_PER_MINUTE:
        raise _problem(429, "too_many_invites", "Too many invitations. Wait a minute and try again.")

    try:
        outcome = await conf.add_person(
            own=own, customer_id=customer_id, extension=ext["extension"],
            display_name=ext["display_name"] or ext["extension"],
            target=target, target_name=target_name)
    except conf.AddError as err:
        raise _problem(err.status, err.code, err.message)

    if outcome["status"] != "joined":
        return outcome
    logger.info("softphone conference: customer=%s ext=%s added ext=%s",
                customer_id, ext["extension"], target)
    fresh = await conf.dump_channel(call_id)
    view = await _conference_view(conf.Leg(call_id, fresh), ext) if fresh else None
    return {"status": "joined", "conference": view}


@router.delete("/calls/{call_id}/participants/pending")
async def cancel_pending_participant(
    call_id: str,
    user: dict = Depends(get_current_user),
    comms_customer: Optional[int] = Depends(get_comms_customer),
):
    """Stop ringing the person being added to the caller's call."""
    own, _ext = await _own_leg(call_id, user, comms_customer)
    return {"cancelled": await conf.cancel_invite(own)}


@router.put("/calls/{call_id}/conference/me")
async def set_own_conference_state(
    call_id: str,
    body: OwnState,
    user: dict = Depends(get_current_user),
    comms_customer: Optional[int] = Depends(get_comms_customer),
):
    """The caller's own microphone and hold inside a conference. Hold here
    means "I cannot hear and cannot be heard": nothing is played to the
    others (there is no hold music in a conference)."""
    own, ext = await _own_leg(call_id, user, comms_customer)
    room = conf.conference_room_of(own.dump, int(ext["customer_id"]))
    if not room:
        raise _problem(409, "not_in_conference", "This call is not a conference.")
    member_id = str(own.dump.get("variable_conference_member_id") or "")
    ok = await conf.member_control(
        room, member_id, can_speak=not (body.muted or body.held), can_hear=not body.held)
    if not ok:
        raise _problem(503, "switch_unavailable", "The phone system is not reachable. Try again.")
    return {"muted": body.muted, "held": body.held}
