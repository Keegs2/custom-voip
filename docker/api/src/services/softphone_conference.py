"""Softphone "add a person to this call" (three-way / ad-hoc conference).

A signed-in user on a two-party softphone call adds another extension of their
own customer. The mechanism, in the order it happens:

1. The API checks the call is the user's own: the channel whose UUID the
   browser sent must carry ``verto_user = <the user's own login>``. mod_verto
   sets that variable itself from the authenticated socket; a client cannot set
   it (its own variables arrive prefixed ``verto_dvar_``). A Verto call id IS
   the FreeSWITCH channel UUID, in both directions.
2. The new person is rung FIRST, straight into a private room::

       originate {...}verto.rtc/<ext>@<customer domain> <room> XML softphone_conf

   Nothing has happened to the two people talking yet. No answer, busy,
   declined, not signed in: they keep talking and the user is told why.
3. Only when the new person answered are the two live legs moved into the
   same room, with ONE command (``uuid_transfer <leg> -both ...``): no media
   renegotiation, the same RTP streams are simply mixed by mod_conference.
4. The room (profile ``softphone_call``, member flag ``mintwo``) is silent,
   has no PIN, and ends itself when one member is left.

The room name ``call_<customer_id>_<16 hex>`` is generated here. Every value
that reaches an Event Socket command is either generated here or matched
against a strict pattern first (``_Cmd`` below); no display name, and nothing
a user typed except a validated extension number, is ever part of a command
other than the sanitised caller name.

CDRs (see docs in docker/api/CLAUDE.md -> Softphone: add a person):
* a leg that posted a CDR before (the caller's leg) still posts ONE row; the
  ingest reads its pre-conference caller profile, so the row says what it
  would have said without the conference;
* a leg that never posted one (the callee's leg: ``log-b-leg`` is off) gets
  ``process_cdr=false`` before it is moved, because a transferred leg would
  otherwise start posting a second row for the same call;
* the added person's leg posts none (``process_cdr=false``).

Everything that talks to FreeSWITCH goes through ``_esl()`` (the test seam:
``services.esl_client.get_esl_client``).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import uuid as uuidlib
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from services import esl_client, sip_credentials

logger = logging.getLogger(__name__)

#: The dialplan context and conference profile (docker/freeswitch/conf).
CONTEXT = "softphone_conf"
PROFILE = "softphone_call"
#: Must match ``max-members`` of the profile.
MAX_MEMBERS = 8
#: How long the new person's phone rings. The add request is held open until
#: the outcome is known, and the portal's proxy gives an API request 30 s
#: (docker/ui/nginx.conf), so ring time + the margins in ``_ring`` must stay
#: below that.
RING_SECONDS = 20

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
EXTENSION_RE = re.compile(r"^[0-9]{2,6}\Z")
ROOM_RE = re.compile(r"^call_([0-9]{1,10})_[0-9a-f]{16}\Z")
PARTY_RE = re.compile(r"^(ext:[0-9]{2,6}|pstn:\+?[0-9]{3,15}|unknown)\Z")
_MEMBER_ID_RE = re.compile(r"^[0-9]{1,6}\Z")
_CAUSE_RE = re.compile(r"^[A-Z_]{1,64}\Z")
_NAME_STRIP_RE = re.compile(r"[^A-Za-z0-9 .\-]")
_PHONE_RE = re.compile(r"^\+?[0-9]{3,15}\Z")

#: Calls of these products are driven by their own engine (a script that
#: expects to keep the call); only a plain softphone call is ever moved.
_PLAIN_PRODUCTS = {"", "ucaas"}


class AddError(Exception):
    """A refusal with an HTTP status, a stable code and a sentence to show."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def new_room(customer_id: int) -> str:
    return f"call_{int(customer_id)}_{secrets.token_hex(8)}"


def room_customer(room: Any) -> Optional[int]:
    m = ROOM_RE.match(str(room or ""))
    return int(m.group(1)) if m else None


def safe_caller_name(name: Any, fallback: str) -> str:
    """A display name reduced to letters, digits, space, dot and hyphen (at
    most 32 characters) so it can sit inside the quoted caller-name variable
    of an originate command. Anything else becomes the extension number."""
    cleaned = " ".join(_NAME_STRIP_RE.sub(" ", str(name or "")).split())[:32].strip()
    return cleaned or fallback


def build_originate(*, new_uuid: str, room: str, customer_id: int, target: str,
                    from_extension: str, from_name: str, inviter_uuid: str) -> str:
    """The originate command for the person being added. Raises ValueError if
    any part does not have its exact shape (nothing is sent in that case)."""
    domain = sip_credentials.sip_domain(customer_id)
    checks = (
        (UUID_RE, new_uuid), (UUID_RE, inviter_uuid), (ROOM_RE, room),
        (EXTENSION_RE, target), (EXTENSION_RE, from_extension),
        (re.compile(r"^customer_[0-9]{1,10}\.[A-Za-z0-9.\-]{1,100}\Z"), domain),
        (re.compile(r"^[A-Za-z0-9 .\-]{1,32}\Z"), from_name),
    )
    for rx, value in checks:
        if not rx.match(str(value)):
            raise ValueError("unsafe originate argument")
    if room_customer(room) != int(customer_id):
        raise ValueError("room does not belong to the customer")
    variables = ",".join((
        f"origination_uuid={new_uuid}",
        f"origination_caller_id_number={from_extension}",
        f"origination_caller_id_name='{from_name}'",
        f"originate_timeout={RING_SECONDS}",
        "ignore_early_media=true",
        f"customer_id={int(customer_id)}",
        f"softphone_party=ext:{target}",
        f"softphone_conf_invited_by={inviter_uuid}",
        # The added leg posts no CDR (module docstring).
        "process_cdr=false",
    ))
    return f"originate {{{variables}}}verto.rtc/{target}@{domain} {room} XML {CONTEXT}"


def parse_dump(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """``uuid_dump <uuid> json`` -> dict; {} when there is no such channel;
    None when FreeSWITCH could not be asked."""
    if raw is None:
        return None
    text = raw.strip()
    if not text.startswith("{"):
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _var(dump: Dict[str, Any], name: str) -> str:
    value = dump.get(f"variable_{name}")
    return str(value) if value is not None else ""


def is_answered(dump: Dict[str, Any]) -> bool:
    return str(dump.get("Answer-State") or "") == "answered"


def is_b_leg(dump: Dict[str, Any]) -> bool:
    """A leg another leg originated (mod_json_cdr's "B leg": it has an
    originator profile). With ``log-b-leg=false`` it posts no CDR."""
    return str(dump.get("Other-Type") or "") == "originator"


def conference_room_of(dump: Dict[str, Any], customer_id: int) -> Optional[str]:
    """The add-a-person room this channel is in right now, or None."""
    if _var(dump, "current_application") != "conference":
        return None
    room = _var(dump, "conference_name")
    return room if room_customer(room) == int(customer_id) else None


def bridged_partner(dump: Dict[str, Any]) -> Optional[str]:
    """UUID of the leg this channel is bridged to, or None."""
    partner = _var(dump, "signal_bond")
    return partner if UUID_RE.match(partner) else None


def party_of(dump: Dict[str, Any], customer_id: int) -> str:
    """Who is on this leg: ``ext:<n>`` (a softphone of the customer),
    ``pstn:<number>`` or ``unknown``. Always matches PARTY_RE."""
    login = _var(dump, "verto_user")
    if login:
        ext, _, domain = login.partition("@")
        if domain == sip_credentials.sip_domain(customer_id) and EXTENSION_RE.match(ext):
            return f"ext:{ext}"
        return "unknown"
    # A phone-network leg: the far end is the called party of a leg we
    # originated, the calling party of a leg that came in.
    if is_b_leg(dump):
        number = str(dump.get("Caller-Callee-ID-Number") or dump.get("Caller-Destination-Number") or "")
    else:
        number = str(dump.get("Caller-Caller-ID-Number") or "")
    return f"pstn:{number}" if _PHONE_RE.match(number) else "unknown"


def movable(dump: Dict[str, Any]) -> bool:
    """Whether a leg may be moved into a room: a plain softphone call only.
    Programmable Voice, bots, queues, call forwarding and trunks run the call
    from their own script and must keep it."""
    if _var(dump, "product_type") not in _PLAIN_PRODUCTS:
        return False
    for name in ("pv_call_sid", "pv_origin", "bab_bot_id", "fifo_role"):
        if _var(dump, name):
            return False
    return True


#: FreeSWITCH hangup cause of a failed invite -> (code, sentence). ``{who}``
#: is the person's name.
_FAILURES = {
    "USER_BUSY": ("busy", "{who} is on another call."),
    "NO_ANSWER": ("no_answer", "{who} did not answer."),
    "NO_USER_RESPONSE": ("no_answer", "{who} did not answer."),
    "ALLOTTED_TIMEOUT": ("no_answer", "{who} did not answer."),
    "PROGRESS_TIMEOUT": ("no_answer", "{who} did not answer."),
    "RECOVERY_ON_TIMER_EXPIRE": ("no_answer", "{who} did not answer."),
    "CALL_REJECTED": ("declined", "{who} declined the call."),
    "USER_NOT_REGISTERED": ("offline", "{who} is not signed in to their softphone."),
    "UNALLOCATED_NUMBER": ("offline", "{who} is not signed in to their softphone."),
    "SUBSCRIBER_ABSENT": ("offline", "{who} is not signed in to their softphone."),
    "NO_ROUTE_DESTINATION": ("offline", "{who} is not signed in to their softphone."),
    "ORIGINATOR_CANCEL": ("cancelled", "The invitation was cancelled."),
    "LOSE_RACE": ("cancelled", "The invitation was cancelled."),
}


def failure_from_job(result: Optional[str], who: str) -> Dict[str, str]:
    """Outcome of a failed originate job (``-ERR <CAUSE>``) for the user."""
    cause = ""
    text = (result or "").strip()
    if text.startswith("-ERR"):
        cause = text[4:].strip().split()[0] if text[4:].strip() else ""
    if not _CAUSE_RE.match(cause):
        cause = ""
    code, sentence = _FAILURES.get(cause, ("failed", "{who} could not be reached."))
    return {"reason": code, "message": sentence.format(who=who)}


def parse_members(raw: Optional[str], room: str) -> Optional[List[Dict[str, Any]]]:
    """Members of ``room`` from ``conference <room> json_list``. [] when the
    room does not exist; None when FreeSWITCH could not be asked."""
    if raw is None:
        return None
    text = raw.strip()
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start < 0:
        return []
    try:
        data = json.loads(text[start:])
    except (ValueError, TypeError):
        return []
    if isinstance(data, dict):
        data = [data]
    out: List[Dict[str, Any]] = []
    for conf in data if isinstance(data, list) else []:
        if not isinstance(conf, dict) or conf.get("conference_name") != room:
            continue
        for m in conf.get("members") or []:
            if not isinstance(m, dict):
                continue
            flags = m.get("flags") if isinstance(m.get("flags"), dict) else {}
            member_uuid = str(m.get("uuid") or "")
            if not UUID_RE.match(member_uuid):
                continue
            out.append({
                "id": int(m.get("id") or 0),
                "uuid": member_uuid,
                "muted": flags.get("can_speak") is False,
                "deaf": flags.get("can_hear") is False,
                "talking": bool(flags.get("talking")),
            })
    return out


# ---------------------------------------------------------------------------
# FreeSWITCH access
# ---------------------------------------------------------------------------
def _esl():
    return esl_client.get_esl_client()


async def _api(command: str) -> Optional[str]:
    return await _esl().api(command)


async def dump_channel(call_uuid: str) -> Optional[Dict[str, Any]]:
    if not UUID_RE.match(str(call_uuid or "")):
        return {}
    return parse_dump(await _api(f"uuid_dump {call_uuid} json"))


async def kill(call_uuid: str, cause: str = "NORMAL_CLEARING") -> None:
    if UUID_RE.match(str(call_uuid or "")) and _CAUSE_RE.match(cause):
        await _api(f"uuid_kill {call_uuid} {cause}")


async def set_vars(call_uuid: str, pairs: Dict[str, str]) -> bool:
    """``uuid_setvar_multi``. Names are literals from this module; values are
    checked to be single safe tokens (an empty value unsets the variable)."""
    if not UUID_RE.match(str(call_uuid or "")):
        return False
    parts = []
    for name, value in pairs.items():
        if not re.match(r"^[a-z_]{1,40}\Z", name) or not re.match(r"^[A-Za-z0-9_:+\-]{0,64}\Z", value):
            logger.error("softphone conference: refused to set an unsafe channel variable")
            return False
        parts.append(f"{name}={value}")
    response = await _api(f"uuid_setvar_multi {call_uuid} {';'.join(parts)}")
    return bool(response) and "+OK" in response


async def members_of(room: str) -> Optional[List[Dict[str, Any]]]:
    if not ROOM_RE.match(str(room or "")):
        return []
    return parse_members(await _api(f"conference {room} json_list"), room)


#: member channel UUID -> party. A leg's party never changes, so it is read
#: from FreeSWITCH once per worker. Bounded.
_party_cache: Dict[str, str] = {}
_PARTY_CACHE_MAX = 4000


async def party_of_member(member_uuid: str) -> str:
    cached = _party_cache.get(member_uuid)
    if cached:
        return cached
    raw = await _api(f"uuid_getvar {member_uuid} softphone_party")
    party = (raw or "").strip()
    if not PARTY_RE.match(party):
        return "unknown"
    if len(_party_cache) >= _PARTY_CACHE_MAX:
        _party_cache.clear()
    _party_cache[member_uuid] = party
    return party


async def member_control(room: str, member_id: Any, *, can_speak: bool, can_hear: bool) -> bool:
    """Set one member's microphone and speaker inside the room."""
    if not ROOM_RE.match(str(room or "")) or not _MEMBER_ID_RE.match(str(member_id or "")):
        return False
    ok = True
    for verb in ("unmute" if can_speak else "mute", "undeaf" if can_hear else "deaf"):
        response = await _api(f"conference {room} {verb} {member_id}")
        ok = ok and bool(response) and "+OK" in response
    return ok


# ---------------------------------------------------------------------------
# The add flow
# ---------------------------------------------------------------------------
@dataclass
class Leg:
    uuid: str
    dump: Dict[str, Any]


#: One add at a time per call in this worker (FreeSWITCH holds the
#: cross-worker marker: the ``softphone_conf_invite`` channel variable).
_adding: set = set()


async def _pending_invite(dump: Dict[str, Any]) -> Optional[str]:
    """UUID of an invitation of this call that is still ringing, or None."""
    invite = _var(dump, "softphone_conf_invite")
    if not UUID_RE.match(invite):
        return None
    response = await _api(f"uuid_exists {invite}")
    return invite if (response or "").strip().lower() == "true" else None


async def _ring(command: str, new_uuid: str, watch: List[str]) -> Optional[str]:
    """Run the originate and wait for its result. If one of the ``watch``
    channels hangs up while the phone is still ringing, the invitation is
    withdrawn. Returns the job result text, or None when FreeSWITCH did not
    take the command."""
    client = _esl()
    outcome, job = await client.bgapi_submit(command)
    if job is None:
        logger.error("softphone conference: originate not accepted (%s)", outcome)
        # "unknown" = written but unconfirmed: make sure nothing is left ringing.
        if outcome == esl_client.SUBMIT_UNKNOWN:
            await kill(new_uuid, "ORIGINATOR_CANCEL")
        return None

    def ended(event: Dict[str, str]) -> bool:
        return event.get("Event-Name") == "CHANNEL_HANGUP" and event.get("Unique-ID") in watch

    budget = RING_SECONDS + 4
    watcher = asyncio.ensure_future(client.wait_for_event(ended, timeout=budget))
    try:
        await asyncio.wait({job, watcher}, timeout=budget, return_when=asyncio.FIRST_COMPLETED)
        if not job.done():
            # The call ended (or nothing came back in time): stop the ringing.
            await kill(new_uuid, "ORIGINATOR_CANCEL")
            try:
                await asyncio.wait_for(asyncio.shield(job), timeout=2)
            except Exception:  # noqa: BLE001
                return "-ERR ORIGINATOR_CANCEL"
        try:
            return str(job.result())
        except Exception:  # noqa: BLE001 — connection lost while waiting
            await kill(new_uuid, "ORIGINATOR_CANCEL")
            return None
    finally:
        if not watcher.done():
            watcher.cancel()


async def add_person(*, own: Leg, customer_id: int, extension: str, display_name: str,
                     target: str, target_name: str) -> Dict[str, Any]:
    """Ring ``target`` and, when they answer, make the call a conference.

    ``own`` is the caller's verified leg. Returns ``{"status": "joined", "room"}``
    or ``{"status": "failed", "reason", "message"}``; raises AddError for a
    request that cannot be attempted."""
    if own.uuid in _adding:
        raise AddError(409, "invite_in_progress", "Somebody is already being added to this call.")
    _adding.add(own.uuid)
    try:
        return await _add_person(own=own, customer_id=customer_id, extension=extension,
                                 display_name=display_name, target=target, target_name=target_name)
    finally:
        _adding.discard(own.uuid)


async def _add_person(*, own: Leg, customer_id: int, extension: str, display_name: str,
                      target: str, target_name: str) -> Dict[str, Any]:
    if not is_answered(own.dump):
        raise AddError(409, "call_not_connected", "The call is not connected yet.")
    if await _pending_invite(own.dump):
        raise AddError(409, "invite_in_progress", "Somebody is already being added to this call.")

    room = conference_room_of(own.dump, customer_id)
    partner: Optional[Leg] = None
    if room:
        members = await members_of(room)
        if members is None:
            raise AddError(503, "switch_unavailable", "The phone system is not reachable. Try again.")
        if len(members) >= MAX_MEMBERS:
            raise AddError(409, "call_full", f"This call already has {MAX_MEMBERS} people.")
        for m in members:
            if await party_of_member(m["uuid"]) == f"ext:{target}":
                raise AddError(409, "already_on_call", f"{target_name} is already on this call.")
    else:
        partner_uuid = bridged_partner(own.dump)
        if not partner_uuid or not movable(own.dump):
            raise AddError(409, "not_a_two_party_call",
                           "People can only be added to a call between two people.")
        partner_dump = await dump_channel(partner_uuid)
        if partner_dump is None:
            raise AddError(503, "switch_unavailable", "The phone system is not reachable. Try again.")
        if (not partner_dump or bridged_partner(partner_dump) != own.uuid
                or not is_answered(partner_dump) or not movable(partner_dump)):
            raise AddError(409, "not_a_two_party_call",
                           "People can only be added to a call between two people.")
        partner = Leg(partner_uuid, partner_dump)
        if party_of(partner_dump, customer_id) == f"ext:{target}":
            raise AddError(409, "already_on_call", f"{target_name} is already on this call.")
        room = new_room(customer_id)

    new_uuid = str(uuidlib.uuid4())
    try:
        command = build_originate(
            new_uuid=new_uuid, room=room, customer_id=customer_id, target=target,
            from_extension=extension, from_name=safe_caller_name(display_name, extension),
            inviter_uuid=own.uuid)
    except ValueError:
        raise AddError(422, "invalid_request", "That person cannot be added.")

    # The marker a cancel (and a second add from any worker) reads.
    if not await set_vars(own.uuid, {"softphone_conf_invite": new_uuid}):
        raise AddError(503, "switch_unavailable", "The phone system is not reachable. Try again.")

    try:
        result = await _ring(command, new_uuid, [own.uuid] + ([partner.uuid] if partner else []))
        if result is None:
            raise AddError(503, "switch_unavailable", "The phone system is not reachable. Try again.")
        if not result.strip().startswith("+OK"):
            failure = failure_from_job(result, target_name)
            # The phone stopped ringing because the call itself ended.
            if failure["reason"] == "cancelled" and not await _still_there(own, partner, room, customer_id):
                failure = {"reason": "call_ended", "message": "The call ended."}
            return {"status": "failed", **failure}

        # They answered and are waiting in the room. The call may have changed
        # while their phone rang: look again before anything is moved.
        if not await _still_there(own, partner, room, customer_id):
            await kill(new_uuid)
            return {"status": "failed", "reason": "call_ended", "message": "The call ended."}

        if partner is not None:
            await _move_into_room(own, partner, room, customer_id, new_uuid)
        return {"status": "joined", "room": room}
    finally:
        await set_vars(own.uuid, {"softphone_conf_invite": ""})


async def _still_there(own: Leg, partner: Optional[Leg], room: str, customer_id: int) -> bool:
    """The call is still what it was when the invitation started."""
    now = await dump_channel(own.uuid)
    if not now:
        return False
    if partner is None:
        if conference_room_of(now, customer_id) != room:
            return False
        members = await members_of(room)
        # The user and at least one other person besides the one just added.
        return bool(members) and any(m["uuid"] == own.uuid for m in members) and len(members) >= 2
    return bridged_partner(now) == partner.uuid


async def _move_into_room(own: Leg, partner: Leg, room: str, customer_id: int, new_uuid: str) -> None:
    """Move the two bridged legs into ``room`` (the added person is in it)."""
    for leg in (own, partner):
        pairs = {
            # A leg whose bridge ends a moment before its own transfer waits
            # (parks) instead of hanging up; the dialplan clears it again.
            "park_after_bridge": "true",
            "softphone_party": party_of(leg.dump, customer_id),
        }
        # A leg that posted no CDR before must not start posting one now.
        if is_b_leg(leg.dump) and _var(leg.dump, "force_process_cdr").lower() != "true":
            pairs["process_cdr"] = "false"
        if not await set_vars(leg.uuid, pairs):
            await _undo_move(own, partner, new_uuid)
            raise AddError(503, "switch_unavailable", "The phone system is not reachable. Try again.")

    response = await _api(f"uuid_transfer {partner.uuid} -both {room} XML {CONTEXT}")
    if not response or "+OK" not in response:
        logger.error("softphone conference: transfer into %s refused", room)
        await _undo_move(own, partner, new_uuid)
        raise AddError(502, "conference_failed",
                       "The call could not be turned into a conference. You are still connected.")

    # Wait until both legs are in the room (normally a few tens of ms).
    for _ in range(20):
        members = await members_of(room) or []
        present = {m["uuid"] for m in members}
        if own.uuid in present and partner.uuid in present:
            return
        await asyncio.sleep(0.1)
    logger.warning("softphone conference: legs not seen in %s after the transfer", room)


async def _undo_move(own: Leg, partner: Leg, new_uuid: str) -> None:
    await kill(new_uuid)
    for leg in (own, partner):
        await set_vars(leg.uuid, {"park_after_bridge": "false"})


async def cancel_invite(own: Leg) -> bool:
    """Stop the phone of the person being added from ringing."""
    invite = await _pending_invite(own.dump)
    if not invite:
        return False
    # Only an invitation this very call made.
    raw = await _api(f"uuid_getvar {invite} softphone_conf_invited_by")
    if (raw or "").strip() != own.uuid:
        return False
    # Only while it is still ringing: once answered it is a member, and
    # leaving is theirs to do.
    target = await dump_channel(invite)
    if not target or is_answered(target):
        return False
    await kill(invite, "ORIGINATOR_CANCEL")
    return True
