"""Meeting room live state and a participant's own controls (no infra).

Two layers:

* ``services.conference_rooms`` — parsing one room's ``conference <room>
  json_list`` answer (the shape was captured from the pinned FreeSWITCH build
  running the ``video`` profile in mux mode) into what the portal shows.
* ``routers.conference`` — ``GET /{id}/live``, ``POST /{id}/me`` and the
  moderator-only mute / kick, driven against a small fake FreeSWITCH that
  records every ESL command and keeps the state those commands change.

What these pin down:
  * every member is reported once, with their own state (the three-person
    "duplicate tile" report came from showing one stream in every tile; the
    portal now shows one composited picture and this list says who is in it)
  * muting is quiet: every mute / unmute command carries ``quiet`` so no
    prompt is ever played into the meeting
  * a participant can change only the member their own call belongs to
  * one screen share at a time; a share whose sharer left is cleaned up
  * channel uuids never leave the API

Run:  python3 -m pytest tests/test_conference_meeting_room.py -q
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
API_SRC = REPO / "docker" / "api" / "src"
sys.path.insert(0, str(API_SRC))

from services.conference_rooms import (  # noqa: E402
    find_member_by_call,
    is_call_id,
    live_member_view,
    parse_live_room,
)

ROOM = "room_7_100"
UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
UUID_C = "33333333-3333-4333-8333-333333333333"
UUID_X = "99999999-9999-4999-8999-999999999999"


def _member(mid, uuid, name, number, *, speak=True, talking=False, video=True, moderator=False):
    return {
        "type": "caller", "id": mid, "uuid": uuid,
        "caller_id_name": name, "caller_id_number": number,
        "flags": {
            "can_hear": True, "can_see": True, "can_speak": speak, "hold": False,
            "mute_detect": False, "talking": talking, "has_video": video,
            "video_bridge": False, "has_floor": False, "is_moderator": moderator,
        },
        "join_time": 5, "energy": 100,
    }


def _json_list(members, variables=None, canvas_count=1, name=ROOM):
    return json.dumps([{
        "conference_name": name, "member_count": len(members), "rate": 48000,
        "canvas_count": canvas_count, "video_floor_packets": 4320000,
        "recording": False, "variables": variables or {}, "members": members,
    }])


def _three():
    return [
        _member(3, UUID_C, "Kris Noonan", "103"),
        _member(2, UUID_B, "Jon Trabucco", "102", talking=True),
        _member(1, UUID_A, "Owner", "101", moderator=True),
    ]


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------
def test_call_id_shape():
    assert is_call_id(UUID_A)
    assert is_call_id(UUID_A.upper())
    for bad in ("", None, 5, "1", UUID_A + "x", UUID_A[:-1], UUID_A + "\n",
                "11111111-1111-4111-8111-11111111111g", "all", UUID_A.replace("-", " ")):
        assert not is_call_id(bad)


def test_room_not_running_or_unusable_answer():
    assert parse_live_room(None, ROOM) is None
    assert parse_live_room("", ROOM) is None
    assert parse_live_room("-ERR Conference room_7_100 not found", ROOM) is None
    assert parse_live_room("not json", ROOM) is None
    # an answer about ANOTHER room is never taken for this one
    assert parse_live_room(_json_list(_three(), name="room_8_100"), ROOM) is None


def test_every_member_is_listed_once_with_their_own_state():
    room = parse_live_room(_json_list(_three(), {"cam_off_3": "true"}), ROOM)
    assert room["has_canvas"] is True
    assert room["screen_share_member_id"] is None
    assert [m["id"] for m in room["members"]] == [3, 2, 1]
    by_id = {m["id"]: m for m in room["members"]}
    assert by_id[2]["name"] == "Jon Trabucco" and by_id[3]["name"] == "Kris Noonan"
    assert by_id[2]["talking"] is True and by_id[3]["talking"] is False
    assert by_id[3]["camera_off"] is True and by_id[2]["camera_off"] is False
    assert by_id[1]["moderator"] is True


def test_views_say_who_is_in_the_picture_and_hide_uuids():
    room = parse_live_room(_json_list(_three(), {"cam_off_3": "true"}), ROOM)
    me = find_member_by_call(room, UUID_B.upper())
    assert me["id"] == 2
    views = {v["id"]: v for v in (live_member_view(m, room, me["id"]) for m in room["members"])}
    assert views[2]["is_self"] is True and views[1]["is_self"] is False
    assert views[1]["on_canvas"] is True and views[2]["on_canvas"] is True
    assert views[3]["on_canvas"] is False          # camera off: not drawn
    for v in views.values():
        assert "uuid" not in v
        assert UUID_A not in json.dumps(v) and UUID_B not in json.dumps(v)


def test_audio_only_member_and_room_without_canvas_are_never_on_canvas():
    members = _three() + [_member(4, UUID_X, "Phone", "+16175550100", video=False)]
    room = parse_live_room(_json_list(members), ROOM)
    views = {m["id"]: live_member_view(m, room, None) for m in room["members"]}
    assert views[4]["on_canvas"] is False
    plain = parse_live_room(_json_list(_three(), canvas_count=0), ROOM)
    assert all(not live_member_view(m, plain, None)["on_canvas"] for m in plain["members"])


def test_muted_member_is_not_shown_talking():
    members = [_member(1, UUID_A, "A", "101", speak=False, talking=True)]
    room = parse_live_room(_json_list(members), ROOM)
    view = live_member_view(room["members"][0], room, None)
    assert view["muted"] is True and view["talking"] is False


def test_screen_share_shows_only_the_sharer():
    room = parse_live_room(_json_list(_three(), {"screen_share_member": "2", "cam_off_2": "true"}), ROOM)
    assert room["screen_share_member_id"] == 2 and room["stale_screen_share"] is False
    views = {m["id"]: live_member_view(m, room, None) for m in room["members"]}
    assert views[2]["screen_sharing"] is True and views[2]["on_canvas"] is True
    assert views[1]["on_canvas"] is False and views[3]["on_canvas"] is False


def test_share_by_a_member_who_left_is_reported_stale():
    room = parse_live_room(_json_list(_three(), {"screen_share_member": "9"}), ROOM)
    assert room["screen_share_member_id"] is None
    assert room["stale_screen_share"] is True
    for junk in ("0", "", "abc", "-1"):
        r = parse_live_room(_json_list(_three(), {"screen_share_member": junk}), ROOM)
        assert r["screen_share_member_id"] is None and r["stale_screen_share"] is False


# --------------------------------------------------------------------------
# routes, against a fake FreeSWITCH
# --------------------------------------------------------------------------
class FakeFs:
    """Keeps one room's members and variables; answers the ESL commands the
    router sends and records them."""

    def __init__(self, members, variables=None, canvas_count=1, connected=True):
        self.members = {m["id"]: m for m in members}
        self.variables = dict(variables or {})
        self.canvas_count = canvas_count
        self.connected = connected
        self.commands = []
        self.layout = "group:grid"
        self.floor = None
        self.vmuted = set()

    async def send(self, command):
        self.commands.append(command)
        if not self.connected:
            return None
        parts = command.split()
        assert parts[0] == "conference"
        if parts[1] != ROOM:
            return f"-ERR Conference {parts[1]} not found"
        verb, args = parts[2], parts[3:]
        if verb == "json_list":
            if not self.members:
                return f"-ERR Conference {ROOM} not found"
            return _json_list(list(self.members.values()), self.variables, self.canvas_count)
        if verb == "setvar":
            self.variables[args[0]] = args[1]
            return "+OK"
        if verb == "vid-layout":
            self.layout = args[0]
            return "+OK"
        if verb == "clear-vid-floor":
            self.floor = None
            return "+OK floor Cleared"
        member = self.members.get(int(args[0])) if args and args[0].isdigit() else None
        if member is None:
            return f"-ERR Non-Existant ID {args[0] if args else ''}"
        if verb in ("mute", "unmute"):
            member["flags"]["can_speak"] = verb == "unmute"
        elif verb == "vmute":
            self.vmuted.add(member["id"])
        elif verb == "unvmute":
            self.vmuted.discard(member["id"])
        elif verb == "vid-floor":
            self.floor = member["id"]
        elif verb == "kick":
            del self.members[member["id"]]
        else:
            raise AssertionError(f"unexpected command: {command}")
        return f"+OK {verb} {member['id']}"

    def sent(self, verb):
        return [c for c in self.commands if c.split()[2] == verb]


CONF = {"id": 55, "customer_id": 7, "room_number": "100", "created_by": 900, "status": "active"}
USER = {"sub": "41", "role": "user", "customer_id": 7}


@pytest.fixture
def conf_router(monkeypatch):
    from routers import conference as router

    async def fake_get_active(conference_id, customer_filter):
        from fastapi import HTTPException
        if conference_id != CONF["id"] or customer_filter not in (None, 7):
            raise HTTPException(status_code=404, detail="Conference not found")
        return dict(CONF)

    async def fake_is_moderator(conf, user):
        return user.get("role") == "admin" or str(conf["created_by"]) == str(user["sub"])

    class _Db:
        @staticmethod
        async def fetch_one(*_a, **_k):
            return None

    monkeypatch.setattr(router, "_get_conference_active", fake_get_active)
    monkeypatch.setattr(router, "_is_moderator", fake_is_moderator)
    monkeypatch.setattr(router, "db", _Db)
    return router


def _use(monkeypatch, router, fs):
    monkeypatch.setattr(router, "_send_esl_command", fs.send)
    return fs


def _run(coro):
    return asyncio.run(coro)


def _me(router, **fields):
    return router.control_self(CONF["id"], router.SelfControl(**fields), customer_filter=7)


def test_live_lists_three_distinct_members_and_marks_self(conf_router, monkeypatch):
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    out = _run(conf_router.get_live_status(CONF["id"], call_id=UUID_C, customer_filter=7, current_user=USER))
    assert out["is_active"] is True and out["member_count"] == 3 and out["has_canvas"] is True
    assert sorted(m["name"] for m in out["members"]) == ["Jon Trabucco", "Kris Noonan", "Owner"]
    assert [m["id"] for m in out["members"] if m["is_self"]] == [3]
    assert all(m["on_canvas"] for m in out["members"])
    assert out["viewer_is_moderator"] is False
    assert UUID_A not in json.dumps(out)
    assert fs.commands == [f"conference {ROOM} json_list compact"]     # one command per poll


def test_live_when_room_is_empty_or_freeswitch_is_unreachable(conf_router, monkeypatch):
    for fs in (FakeFs([]), FakeFs(_three(), connected=False)):
        _use(monkeypatch, conf_router, fs)
        out = _run(conf_router.get_live_status(CONF["id"], call_id=None, customer_filter=7, current_user=USER))
        assert out["is_active"] is False and out["members"] == [] and out["has_canvas"] is False


def test_live_rejects_a_malformed_call_id(conf_router, monkeypatch):
    from fastapi import HTTPException
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    with pytest.raises(HTTPException) as exc:
        _run(conf_router.get_live_status(CONF["id"], call_id="1 kick all", customer_filter=7, current_user=USER))
    assert exc.value.status_code == 400
    assert fs.commands == []


def test_moderator_pin_member_and_creator_are_moderators(conf_router, monkeypatch):
    _use(monkeypatch, conf_router, FakeFs(_three()))
    as_mod_pin = _run(conf_router.get_live_status(CONF["id"], call_id=UUID_A, customer_filter=7, current_user=USER))
    assert as_mod_pin["viewer_is_moderator"] is True
    creator = {"sub": "900", "role": "user", "customer_id": 7}
    as_creator = _run(conf_router.get_live_status(CONF["id"], call_id=None, customer_filter=7, current_user=creator))
    assert as_creator["viewer_is_moderator"] is True


def test_self_mute_and_unmute_are_quiet_and_touch_only_the_caller(conf_router, monkeypatch):
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    out = _run(_me(conf_router, call_id=UUID_B, audio_muted=True))
    assert out == {"member_id": 2, "audio_muted": True, "camera_off": False, "screen_sharing": False}
    assert fs.sent("mute") == [f"conference {ROOM} mute 2 quiet"]
    # repeating it sends nothing more (idempotent)
    _run(_me(conf_router, call_id=UUID_B, audio_muted=True))
    assert len(fs.sent("mute")) == 1
    out = _run(_me(conf_router, call_id=UUID_B, audio_muted=False))
    assert out["audio_muted"] is False
    assert fs.sent("unmute") == [f"conference {ROOM} unmute 2 quiet"]
    assert fs.members[1]["flags"]["can_speak"] and fs.members[3]["flags"]["can_speak"]
    # nothing but the mute pair and the state reads was sent: no layout, floor or video command
    assert {c.split()[2] for c in fs.commands} == {"json_list", "mute", "unmute"}


def test_self_control_needs_the_callers_own_call(conf_router, monkeypatch):
    from fastapi import HTTPException
    from pydantic import ValidationError
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    with pytest.raises(HTTPException) as exc:
        _run(_me(conf_router, call_id=UUID_X, audio_muted=True))
    assert exc.value.status_code == 404
    assert fs.sent("mute") == []
    for bad in ("2", "all", UUID_B + " quiet", "2\nkick 1"):
        with pytest.raises(ValidationError):
            conf_router.SelfControl(call_id=bad, audio_muted=True)
    # another tenant never reaches FreeSWITCH
    before = len(fs.commands)
    with pytest.raises(HTTPException) as exc:
        _run(conf_router.control_self(CONF["id"], conf_router.SelfControl(call_id=UUID_B, audio_muted=True),
                                      customer_filter=8))
    assert exc.value.status_code == 404 and len(fs.commands) == before


def test_self_control_reports_freeswitch_failure(conf_router, monkeypatch):
    from fastapi import HTTPException
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    real = fs.send

    async def flaky(command):
        if " mute " in command:
            fs.commands.append(command)
            return None
        return await real(command)

    monkeypatch.setattr(conf_router, "_send_esl_command", flaky)
    with pytest.raises(HTTPException) as exc:
        _run(_me(conf_router, call_id=UUID_B, audio_muted=True))
    assert exc.value.status_code == 503


def test_camera_off_leaves_the_picture_and_comes_back(conf_router, monkeypatch):
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    out = _run(_me(conf_router, call_id=UUID_C, camera_off=True))
    assert out["camera_off"] is True
    assert fs.vmuted == {3} and fs.variables["cam_off_3"] == "true"
    assert fs.sent("vmute") == [f"conference {ROOM} vmute 3 quiet"]
    live = _run(conf_router.get_live_status(CONF["id"], call_id=UUID_C, customer_filter=7, current_user=USER))
    by_id = {m["id"]: m for m in live["members"]}
    assert by_id[3]["on_canvas"] is False and by_id[3]["camera_off"] is True
    assert by_id[1]["on_canvas"] and by_id[2]["on_canvas"]
    _run(_me(conf_router, call_id=UUID_C, camera_off=False))
    assert fs.vmuted == set() and fs.variables["cam_off_3"] == "false"


def test_screen_share_takes_the_picture_and_gives_it_back(conf_router, monkeypatch):
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    _run(_me(conf_router, call_id=UUID_B, camera_off=True))
    out = _run(_me(conf_router, call_id=UUID_B, screen_share=True))
    assert out["screen_sharing"] is True
    assert fs.layout == "share" and fs.floor == 2 and fs.variables["screen_share_member"] == "2"
    assert 2 not in fs.vmuted                      # the stream is drawn although the camera was off
    assert fs.sent("vid-floor") == [f"conference {ROOM} vid-floor 2 force"]
    # asking again must not send vid-floor a second time (it would toggle the pin off)
    _run(_me(conf_router, call_id=UUID_B, screen_share=True))
    assert len(fs.sent("vid-floor")) == 1

    live = _run(conf_router.get_live_status(CONF["id"], call_id=UUID_A, customer_filter=7, current_user=USER))
    assert live["screen_share_member_id"] == 2
    assert [m["id"] for m in live["members"] if m["on_canvas"]] == [2]

    out = _run(_me(conf_router, call_id=UUID_B, screen_share=False))
    assert out["screen_sharing"] is False
    assert fs.layout == "group:grid" and fs.floor is None and fs.variables["screen_share_member"] == "0"
    assert 2 in fs.vmuted                          # camera was off before the share: off again


def test_only_one_screen_share_at_a_time(conf_router, monkeypatch):
    from fastapi import HTTPException
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    _run(_me(conf_router, call_id=UUID_B, screen_share=True))
    with pytest.raises(HTTPException) as exc:
        _run(_me(conf_router, call_id=UUID_C, screen_share=True))
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "screen_share_in_use"
    assert fs.floor == 2 and fs.layout == "share"
    # somebody who is not the sharer cannot end it
    _run(_me(conf_router, call_id=UUID_C, screen_share=False))
    assert fs.floor == 2 and fs.layout == "share"


def test_audio_only_call_cannot_share(conf_router, monkeypatch):
    from fastapi import HTTPException
    members = [_member(1, UUID_A, "A", "101", video=False), _member(2, UUID_B, "B", "102")]
    fs = _use(monkeypatch, conf_router, FakeFs(members))
    with pytest.raises(HTTPException) as exc:
        _run(_me(conf_router, call_id=UUID_A, screen_share=True))
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "no_video"
    assert fs.layout == "group:grid"


def test_share_is_cleaned_up_when_the_sharer_leaves(conf_router, monkeypatch):
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    _run(_me(conf_router, call_id=UUID_B, screen_share=True))
    del fs.members[2]                              # the sharer's call dropped
    live = _run(conf_router.get_live_status(CONF["id"], call_id=UUID_A, customer_filter=7, current_user=USER))
    assert live["screen_share_member_id"] is None
    assert fs.layout == "group:grid" and fs.floor is None and fs.variables["screen_share_member"] == "0"
    assert all(m["on_canvas"] for m in live["members"])


def test_muting_or_removing_others_is_for_moderators_and_quiet(conf_router, monkeypatch):
    from fastapi import HTTPException
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    # an ordinary participant (call C) cannot mute or remove anyone
    for call in (
        conf_router.mute_member(CONF["id"], "2", conf_router.MuteAction(mute=True), call_id=UUID_C,
                                customer_filter=7, current_user=USER),
        conf_router.kick_member(CONF["id"], "2", call_id=UUID_C, customer_filter=7, current_user=USER),
    ):
        with pytest.raises(HTTPException) as exc:
            _run(call)
        assert exc.value.status_code == 403
    assert fs.sent("mute") == [] and fs.sent("kick") == []

    # the member who joined with the moderator PIN can, and it is quiet
    _run(conf_router.mute_member(CONF["id"], "2", conf_router.MuteAction(mute=True), call_id=UUID_A,
                                 customer_filter=7, current_user=USER))
    assert fs.sent("mute") == [f"conference {ROOM} mute 2 quiet"]
    _run(conf_router.mute_member(CONF["id"], "2", conf_router.MuteAction(mute=False), call_id=UUID_A,
                                 customer_filter=7, current_user=USER))
    assert fs.sent("unmute") == [f"conference {ROOM} unmute 2 quiet"]
    # the room's creator can without being in the call
    creator = {"sub": "900", "role": "user", "customer_id": 7}
    _run(conf_router.kick_member(CONF["id"], "3", call_id=None, customer_filter=7, current_user=creator))
    assert fs.sent("kick") == [f"conference {ROOM} kick 3"]


def test_profile_and_layouts_are_what_the_api_drives():
    """The layout names the API sends exist in the layouts file, the profile
    is in mux mode on the grid group, and no group member uses the syntax that
    made the group resolve to nothing (<layout name="x">n</layout>)."""
    import xml.etree.ElementTree as ET
    from routers import conference as router

    conf_dir = REPO / "docker" / "freeswitch" / "conf" / "autoload_configs"
    layouts = ET.parse(conf_dir / "conference_layouts.conf.xml").getroot()
    assert layouts.get("name") == "conference_layouts.conf"
    names = {el.get("name") for el in layouts.findall("./layout-settings/layouts/layout")}
    groups = {g.get("name"): g for g in layouts.findall("./layout-settings/groups/group")}

    assert router.SHARE_LAYOUT in names
    assert router.GRID_LAYOUT == "group:grid" and "grid" in groups
    sizes = []
    for el in groups["grid"].findall("layout"):
        assert el.get("name") is None, "a group member is named by its TEXT, not a name attribute"
        assert el.text in names, f"group member {el.text!r} is not a defined layout"
        layout = next(x for x in layouts.findall("./layout-settings/layouts/layout") if x.get("name") == el.text)
        sizes.append(len(layout.findall("image")))
    assert sizes == sorted(sizes) and sizes[0] == 1 and len(set(sizes)) == len(sizes)

    for el in layouts.findall("./layout-settings/layouts/layout"):
        for img in el.findall("image"):
            x, y, scale = int(img.get("x")), int(img.get("y")), int(img.get("scale"))
            assert 0 <= x and 0 <= y and scale > 0
            assert x + scale <= 360 and y + scale <= 360, f"{el.get('name')}: tile outside the canvas"

    profile = next(p for p in ET.parse(conf_dir / "conference.conf.xml").getroot().findall("./profiles/profile")
                   if p.get("name") == "video")
    params = {p.get("name"): p.get("value") for p in profile.findall("param")}
    assert params["video-mode"] == "mux"
    assert params["video-layout-name"] == router.GRID_LAYOUT
    assert int(params["video-auto-floor-msec"]) >= 3_600_000
    assert int(params["energy-level"]) > 0
    assert "muted-sound" not in params and "unmuted-sound" not in params
    flags = set(params["conference-flags"].split("|"))
    assert {"video-required-for-canvas", "video-mute-exit-canvas", "minimize-video-encoding"} <= flags
    # conference.conf.xml no longer carries layouts (mod_conference never read them there)
    assert ET.parse(conf_dir / "conference.conf.xml").getroot().find("layout-settings") is None


# --------------------------------------------------------------------------
# room size: one limit everywhere, and a tile for every camera
# --------------------------------------------------------------------------
def _grid_layouts():
    import xml.etree.ElementTree as ET
    conf_dir = REPO / "docker" / "freeswitch" / "conf" / "autoload_configs"
    root = ET.parse(conf_dir / "conference_layouts.conf.xml").getroot()
    by_name = {el.get("name"): el for el in root.findall("./layout-settings/layouts/layout")}
    group = next(g for g in root.findall("./layout-settings/groups/group") if g.get("name") == "grid")
    return [(el.text, by_name[el.text]) for el in group.findall("layout")]


def test_the_member_limit_is_the_same_everywhere_and_every_camera_has_a_tile():
    """A camera that finds no free tile is silently left out of the picture
    and FreeSWITCH cannot be asked who has one, so the largest grid must hold
    every member a room can have. The limit is one number in five places."""
    import re
    import xml.etree.ElementTree as ET
    from services import conference_rooms as rooms

    limit = rooms.MEETING_MAX_MEMBERS
    conf_dir = REPO / "docker" / "freeswitch" / "conf" / "autoload_configs"
    profile = next(p for p in ET.parse(conf_dir / "conference.conf.xml").getroot().findall("./profiles/profile")
                   if p.get("name") == "video")
    params = {p.get("name"): p.get("value") for p in profile.findall("param")}
    assert int(params["max-members"]) == limit

    lua = (REPO / "docker" / "freeswitch" / "scripts" / "lib" / "outbound_policy.lua").read_text()
    assert int(re.search(r"^M\.MEETING_MAX_MEMBERS\s*=\s*(\d+)", lua, re.M).group(1)) == limit

    ui = (REPO / "docker" / "ui" / "app" / "src" / "types" / "conference.ts").read_text()
    assert int(re.search(r"MEETING_MAX_MEMBERS\s*=\s*(\d+)", ui).group(1)) == limit

    join = (REPO / "docker" / "freeswitch" / "scripts" / "conference_join.lua").read_text()
    assert "conference_max_members" in join

    sizes = [len(layout.findall("image")) for _, layout in _grid_layouts()]
    assert max(sizes) >= limit, "the largest grid must have a tile for every member"
    assert max(sizes) <= 64, "mod_conference holds at most 64 tiles in a layout (MCU_MAX_LAYERS)"
    # no gap in coverage: every camera count from 1 to the limit has a layout
    assert sizes[0] == 1 and sizes == sorted(sizes)


def test_no_two_tiles_of_a_layout_overlap():
    """Tiles are scale x scale squares on the 360 grid (the canvas stretches
    them to its own shape). Two overlapping tiles would draw one camera over
    another."""
    for name, layout in _grid_layouts():
        tiles = [(int(i.get("x")), int(i.get("y")), int(i.get("scale"))) for i in layout.findall("image")]
        assert len(set(tiles)) == len(tiles), f"{name}: the same tile twice"
        for a in range(len(tiles)):
            ax, ay, asz = tiles[a]
            for b in range(a + 1, len(tiles)):
                bx, by, bsz = tiles[b]
                apart = ax + asz <= bx or bx + bsz <= ax or ay + asz <= by or by + bsz <= ay
                assert apart, f"{name}: tiles {tiles[a]} and {tiles[b]} overlap"


def test_a_full_room_of_cameras_lists_everyone_once_in_the_picture(conf_router, monkeypatch):
    from services import conference_rooms as rooms

    limit = rooms.MEETING_MAX_MEMBERS
    members = [
        _member(i, f"{i:08d}-0000-4000-8000-000000000000", f"Person {i}", str(1000 + i))
        for i in range(1, limit + 1)
    ]
    _use(monkeypatch, conf_router, FakeFs(members))
    out = _run(conf_router.get_live_status(
        CONF["id"], call_id=members[0]["uuid"], customer_filter=7, current_user=USER))
    assert out["member_count"] == limit and out["max_members"] == limit and out["is_full"] is True
    assert sorted(m["id"] for m in out["members"]) == list(range(1, limit + 1))
    assert all(m["on_canvas"] for m in out["members"])
    assert [m["id"] for m in out["members"] if m["is_self"]] == [1]


def test_live_reports_the_rooms_own_limit_capped_by_the_platform(conf_router, monkeypatch):
    from routers import conference as router
    from services import conference_rooms as rooms

    assert rooms.effective_max_members(25) == 25
    assert rooms.effective_max_members(500) == rooms.MEETING_MAX_MEMBERS
    assert rooms.effective_max_members(None) == rooms.MEETING_MAX_MEMBERS
    assert rooms.effective_max_members(1) == rooms.MEETING_MAX_MEMBERS

    async def small_room(conference_id, customer_filter):
        return dict(CONF, max_members=3)

    monkeypatch.setattr(router, "_get_conference_active", small_room)
    fs = _use(monkeypatch, conf_router, FakeFs(_three()))
    out = _run(conf_router.get_live_status(CONF["id"], call_id=None, customer_filter=7, current_user=USER))
    assert out["max_members"] == 3 and out["is_full"] is True
    del fs.members[3]
    out = _run(conf_router.get_live_status(CONF["id"], call_id=None, customer_filter=7, current_user=USER))
    assert out["is_full"] is False
    fs.members.clear()
    out = _run(conf_router.get_live_status(CONF["id"], call_id=None, customer_filter=7, current_user=USER))
    assert out["is_active"] is False and out["max_members"] == 3 and out["is_full"] is False


def test_a_room_cannot_be_created_or_changed_above_the_platform_limit():
    from pydantic import ValidationError
    from routers import conference as router
    from services import conference_rooms as rooms

    limit = rooms.MEETING_MAX_MEMBERS
    assert router.ConferenceCreate(name="Room").max_members == limit
    assert router.ConferenceCreate(name="Room", max_members=limit).max_members == limit
    assert router.ConferenceUpdate(max_members=2).max_members == 2
    for bad in (limit + 1, 500, 1, 0):
        with pytest.raises(ValidationError):
            router.ConferenceCreate(name="Room", max_members=bad)
        with pytest.raises(ValidationError):
            router.ConferenceUpdate(max_members=bad)
