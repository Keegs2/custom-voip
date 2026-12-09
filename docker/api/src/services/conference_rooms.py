"""Tenant-scoping + parsing helpers for LIVE FreeSWITCH conferences — Phase 7.

Pure stdlib (json/re) so the parsing + tenant-scoping logic is unit-testable
with SYNTHETIC ESL output and carries no heavy import cost (no fastapi/asyncpg/
boto3). Two naming schemes share the FreeSWITCH conference space:

    UCaaS scheduled rooms              room_<customer_id>_<room_number>
    Programmable-voice <Conference>    conf_<customer_id>_<sanitized_name>

Tenant ownership is encoded ENTIRELY in the room-name prefix. The programmatic
``conf_`` rooms (created by the TwiML ``<Conference>`` verb) have NO backing row
in the ``conferences`` table, so the prefix is the ONLY tenant gate for them —
which is exactly why the scope check lives here and is exercised by unit tests.
"""
import json
import re
from typing import Optional, List, Dict, Any

# Both tenant-namespaced room schemes on the media server.
ROOM_PREFIXES = ("conf_", "room_")

# Conference/room names are alphanumerics + underscore only. Anything else in a
# room-name path segment (spaces, newlines from %0A, ';', '&') is rejected before
# it can reach an ESL command line — prevents ESL command injection.
SAFE_ROOM_RE = re.compile(r"^[A-Za-z0-9_]+$")


def conf_room_name(customer_id: int, name: str) -> str:
    """Programmable-voice ``<Conference name="X">`` for customer C → FS room
    ``conf_<C>_<sanitized X>``. MUST match the telephony agent's sanitizer:
    lowercase, every non-alphanumeric character → ``_``."""
    sanitized = "".join(ch if ch.isalnum() else "_" for ch in name).lower()
    return f"conf_{customer_id}_{sanitized}"


def is_safe_room_name(room_name: str) -> bool:
    """True only for alnum+underscore names (see SAFE_ROOM_RE). Guards every
    room-name value that is interpolated into an ESL command string."""
    return bool(room_name) and bool(SAFE_ROOM_RE.match(room_name))


def room_owner_customer_id(room_name: str) -> Optional[int]:
    """Extract the owning customer_id encoded in a FS conference room name, or
    None when the name matches neither tenant scheme."""
    if not room_name:
        return None
    for prefix in ROOM_PREFIXES:
        if room_name.startswith(prefix):
            head = room_name[len(prefix):].split("_", 1)[0]
            if head.isdigit():
                return int(head)
    return None


def room_visible(room_name: str, customer_filter: Optional[int]) -> bool:
    """Whether the requester may see/control this room. ``customer_filter`` is
    None for admins (see everything); otherwise the user's own customer_id."""
    if customer_filter is None:
        return True
    return room_owner_customer_id(room_name) == customer_filter


def _member_view(m: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one FS ``conference json_list`` member into the shape the
    frontend consumes (matching the per-room ``/live`` endpoint)."""
    flags = m.get("flags") if isinstance(m.get("flags"), dict) else {}
    number = str(m.get("caller_id_number") or m.get("caller_id") or "")
    name = m.get("caller_id_name") or m.get("caller_name") or number or "Unknown"
    mid = str(m.get("id") or m.get("member_id") or "0")
    # can_speak is the authoritative mute signal in json_list; fall back to the
    # legacy 'speak' flag if present.
    muted = (flags.get("can_speak") is False) or (flags.get("speak") is False)
    return {
        "id": int(mid) if mid.isdigit() else 0,
        "name": name,
        "caller_id_number": number,
        "talking": bool(flags.get("talking")),
        "muted": bool(muted),
        "video": bool(flags.get("has_video") or flags.get("video")),
    }


def parse_conference_json_list(raw: Optional[str]) -> List[Dict[str, Any]]:
    """Parse ``conference json_list`` output into
    ``[{name, member_count, members, recording}]``.

    Returns ``[]`` for any empty / non-JSON / error payload. This is the graceful
    path that matters on Docker Desktop, where ``_send_esl_command`` returns None
    because the bridge-networked API container cannot reach host-net FreeSWITCH —
    the live endpoint must degrade to empty, never 500.
    """
    if not raw:
        return []
    text = raw.strip()
    # Tolerate a leading ``+OK`` line or other envelope noise: start at the first
    # JSON opener.
    start = -1
    for i, ch in enumerate(text):
        if ch in "[{":
            start = i
            break
    if start == -1:
        return []
    try:
        data = json.loads(text[start:])
    except (ValueError, TypeError):
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []

    out: List[Dict[str, Any]] = []
    for conf in data:
        if not isinstance(conf, dict):
            continue
        name = conf.get("conference_name") or conf.get("name") or ""
        if not name:
            continue
        members: List[Dict[str, Any]] = []
        recording = False
        for m in conf.get("members", []) or []:
            if not isinstance(m, dict):
                continue
            # FS represents an active recording as a synthetic 'recording_node'
            # member — surface it as a flag, not a participant.
            if m.get("type") == "recording_node":
                recording = True
                continue
            members.append(_member_view(m))
        out.append({
            "name": name,
            "member_count": len(members),
            "members": members,
            "recording": recording,
        })
    return out


def scope_conferences(
    parsed: List[Dict[str, Any]], customer_filter: Optional[int]
) -> List[Dict[str, Any]]:
    """Filter parsed conferences to those VISIBLE to the tenant and attach the
    owning customer_id. Admins (customer_filter None) see every room."""
    result: List[Dict[str, Any]] = []
    for conf in parsed:
        if not room_visible(conf["name"], customer_filter):
            continue
        result.append({
            "fs_room_name": conf["name"],
            "customer_id": room_owner_customer_id(conf["name"]),
            "member_count": conf["member_count"],
            "members": conf["members"],
            "recording": conf["recording"],
        })
    return result


# ---------------------------------------------------------------------------
# One meeting room, as its own participants see it
# ---------------------------------------------------------------------------
# The portal's meeting room shows ONE composited picture (mod_conference
# video-mode=mux) and needs to know, per member: who they are, whether their
# microphone is muted, whether they are drawn in the picture, and who (if
# anyone) is sharing a screen. FreeSWITCH reports "has a video stream" but not
# "camera switched off" (vmute) and not "is sharing a screen", so the API keeps
# those two facts as conference variables, which live exactly as long as the
# running conference and come back in the same ``json_list`` answer:
#
#     cam_off_<member_id> = "true" | "false"
#     screen_share_member = "<member_id>" | "0"

# A FreeSWITCH channel uuid as the softphone generates it (Verto uses the
# client's callID as the channel uuid). Checked before it is compared or put
# anywhere near an ESL command.
CALL_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")

SCREEN_SHARE_VAR = "screen_share_member"

# The most members a meeting room may hold, whatever the room's own setting.
# ONE number in four places, which must agree:
#   * here (create / update validation, what the portal is told)
#   * ``max-members`` of the "video" profile (FreeSWITCH conference.conf.xml)
#   * ``MEETING_MAX_MEMBERS`` in scripts/lib/outbound_policy.lua (the join)
#   * the largest video grid (conference_layouts.conf.xml) must hold at least
#     this many cameras: a camera with no tile is left out of the picture
#     without any error, and ``on_canvas`` below would then be wrong.
# tests/test_conference_meeting_room.py checks all four.
MEETING_MAX_MEMBERS = 50
MEETING_MIN_MEMBERS = 2


def effective_max_members(value: Any) -> int:
    """A room's member limit as it is enforced: its own ``max_members``, never
    above the platform limit (rows written before the limit may hold more)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return MEETING_MAX_MEMBERS
    if n < MEETING_MIN_MEMBERS:
        return MEETING_MAX_MEMBERS
    return min(n, MEETING_MAX_MEMBERS)
CAMERA_OFF_VAR_PREFIX = "cam_off_"


def is_call_id(value: Any) -> bool:
    """True for a well-formed channel uuid (see CALL_ID_RE)."""
    return isinstance(value, str) and bool(CALL_ID_RE.match(value))


def parse_live_room(raw: Optional[str], room_name: str) -> Optional[Dict[str, Any]]:
    """Parse ``conference <room> json_list`` into the room's live state, or
    None when the room is not running / the answer is not usable.

    Returns ``{name, has_canvas, recording, screen_share_member_id, members}``
    where each member is ``{id, uuid, name, caller_id_number, talking, muted,
    video, camera_off, moderator}``. ``uuid`` is for the API's own matching
    (finding the caller's member); routes must not hand it to other users.
    ``screen_share_member_id`` is None unless that member is still present.
    """
    if not raw:
        return None
    text = raw.strip()
    start = -1
    for i, ch in enumerate(text):
        if ch in "[{":
            start = i
            break
    if start == -1:
        return None
    try:
        data = json.loads(text[start:])
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return None
    conf = next(
        (c for c in data if isinstance(c, dict) and c.get("conference_name") == room_name),
        None,
    )
    if conf is None:
        return None

    variables = conf.get("variables") if isinstance(conf.get("variables"), dict) else {}
    members: List[Dict[str, Any]] = []
    recording = False
    for m in conf.get("members", []) or []:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "recording_node":
            recording = True
            continue
        flags = m.get("flags") if isinstance(m.get("flags"), dict) else {}
        try:
            mid = int(m.get("id"))
        except (TypeError, ValueError):
            continue
        if mid <= 0:
            continue
        number = str(m.get("caller_id_number") or "")
        members.append({
            "id": mid,
            "uuid": str(m.get("uuid") or ""),
            "name": str(m.get("caller_id_name") or number or "Unknown"),
            "caller_id_number": number,
            "talking": bool(flags.get("talking")),
            "muted": flags.get("can_speak") is False,
            "video": bool(flags.get("has_video")),
            "camera_off": str(variables.get(f"{CAMERA_OFF_VAR_PREFIX}{mid}", "")).lower() == "true",
            "moderator": bool(flags.get("is_moderator")),
        })

    share_raw = str(variables.get(SCREEN_SHARE_VAR, "") or "")
    share_id = int(share_raw) if share_raw.isdigit() and int(share_raw) > 0 else None
    stale_share = share_id is not None and all(m["id"] != share_id for m in members)
    try:
        canvas_count = int(conf.get("canvas_count") or 0)
    except (TypeError, ValueError):
        canvas_count = 0
    return {
        "name": room_name,
        "has_canvas": canvas_count > 0,
        "recording": recording,
        "screen_share_member_id": None if stale_share else share_id,
        # The variable still names a member who has left: the caller must put
        # the room back to the grid (see routers/conference.py).
        "stale_screen_share": stale_share,
        "members": members,
    }


def find_member_by_call(room: Optional[Dict[str, Any]], call_id: Any) -> Optional[Dict[str, Any]]:
    """The member whose channel uuid is ``call_id`` (case-insensitive), or None."""
    if not room or not is_call_id(call_id):
        return None
    wanted = call_id.lower()
    for m in room["members"]:
        if m["uuid"].lower() == wanted:
            return m
    return None


def live_member_view(
    member: Dict[str, Any], room: Dict[str, Any], self_member_id: Optional[int]
) -> Dict[str, Any]:
    """One member as the meeting room shows it. No uuid, no network address.

    ``on_canvas`` says whether this member is drawn in the composited picture
    right now: a camera that is on, and, while somebody shares a screen, only
    the sharer (the "share" layout draws nothing else).

    FreeSWITCH does not report which members have a tile, so this is inferred.
    The inference holds because the largest grid has a tile for every member a
    room can have (``MEETING_MAX_MEMBERS``): a camera that is on always has
    one.
    """
    share_id = room["screen_share_member_id"]
    sharing = share_id is not None and member["id"] == share_id
    if share_id is not None:
        on_canvas = sharing and member["video"]
    else:
        on_canvas = member["video"] and not member["camera_off"]
    return {
        "id": member["id"],
        "name": member["name"],
        "caller_id_number": member["caller_id_number"],
        "talking": member["talking"] and not member["muted"],
        "muted": member["muted"],
        "video": member["video"],
        "camera_off": member["camera_off"],
        "on_canvas": bool(room["has_canvas"] and on_canvas),
        "screen_sharing": sharing,
        "moderator": member["moderator"],
        "is_self": self_member_id is not None and member["id"] == self_member_id,
    }
