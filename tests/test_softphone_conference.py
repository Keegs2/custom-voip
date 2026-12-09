"""Softphone "add a person to this call" — ``/softphone/calls/{call_id}/…``.

What is checked here:
* authorisation: the call must be the caller's OWN softphone leg (the channel's
  ``verto_user`` is their login); somebody else's call, another customer's
  call and a made-up id are all the same 404, and nothing is sent to
  FreeSWITCH for them;
* validation: only an active extension of the caller's own customer can be
  added; nothing a user typed reaches an Event Socket command;
* the order of the commands: the new person is rung first, and the two live
  legs are moved only after they answered — a failed invitation moves nothing;
* CDR safety: only a leg that posted no CDR before gets ``process_cdr=false``,
  and the ingest reads a conference leg's pre-conference caller profile.

FreeSWITCH is a small in-memory fake behind ``services.esl_client.get_esl_client``.
Real routes against a throwaway PostgreSQL (tests/pg_harness.py); those tests
SKIP when no PostgreSQL binaries are available (set TEST_PG_BIN).
"""
import asyncio
import itertools
import json
import re

import pytest

import api_harness as h
from api_harness import bearer

_seq = itertools.count(1)

A_UUID = "11111111-1111-4111-8111-111111111111"
B_UUID = "22222222-2222-4222-8222-222222222222"
X_UUID = "99999999-9999-4999-8999-999999999999"


# ---------------------------------------------------------------------------
# A fake FreeSWITCH
# ---------------------------------------------------------------------------
class FakeFS:
    """Channels, rooms and the handful of commands the feature issues."""

    def __init__(self):
        self.channels: dict[str, dict] = {}
        self.rooms: dict[str, list[str]] = {}
        self.commands: list[str] = []
        self.originate_result = "+OK"     # or "-ERR USER_BUSY", ...
        self.connected = True
        self._member_ids = itertools.count(1)

    # -- building blocks ---------------------------------------------------
    def softphone_leg(self, uuid, customer_id, ext, *, b_leg=False, partner=None, **variables):
        dump = {
            "Answer-State": "answered",
            "variable_verto_user": f"{ext}@customer_{customer_id}.voiceplatform.local",
            "variable_customer_id": str(customer_id),
            "Caller-Caller-ID-Number": "101",
        }
        if b_leg:
            dump["Other-Type"] = "originator"
        if partner:
            dump["variable_signal_bond"] = partner
        dump.update({f"variable_{k}": v for k, v in variables.items()})
        self.channels[uuid] = dump
        return dump

    def two_party_call(self, customer_id, a_ext="101", b_ext="102"):
        self.softphone_leg(A_UUID, customer_id, a_ext, partner=B_UUID)
        self.softphone_leg(B_UUID, customer_id, b_ext, b_leg=True, partner=A_UUID)

    def _join(self, uuid, room):
        ch = self.channels[uuid]
        ch.pop("variable_signal_bond", None)
        ch["variable_current_application"] = "conference"
        ch["variable_conference_name"] = room
        ch["variable_conference_member_id"] = str(next(self._member_ids))
        self.rooms.setdefault(room, []).append(uuid)

    def sent(self, verb):
        return [c for c in self.commands if c.split()[0] == verb]

    # -- the ESL client surface the service uses ---------------------------
    async def api(self, command):
        self.commands.append(command)
        if not self.connected:
            return None
        parts = command.split()
        verb = parts[0]
        if verb == "uuid_dump":
            ch = self.channels.get(parts[1])
            return json.dumps(ch) if ch is not None else "-ERR No such channel!\n"
        if verb == "uuid_exists":
            return "true" if parts[1] in self.channels else "false"
        if verb == "uuid_getvar":
            ch = self.channels.get(parts[1])
            if ch is None:
                return "-ERR No such channel!\n"
            return ch.get(f"variable_{parts[2]}", "_undef_")
        if verb == "uuid_setvar_multi":
            ch = self.channels.get(parts[1])
            if ch is None:
                return "-ERR No such channel!\n"
            for pair in parts[2].split(";"):
                name, _, value = pair.partition("=")
                if value:
                    ch[f"variable_{name}"] = value
                else:
                    ch.pop(f"variable_{name}", None)
            return "+OK\n"
        if verb == "uuid_kill":
            self.channels.pop(parts[1], None)
            for members in self.rooms.values():
                if parts[1] in members:
                    members.remove(parts[1])
            return "+OK\n"
        if verb == "uuid_transfer":
            leg, flag, room = parts[1], parts[2], parts[3]
            assert flag == "-both" and parts[4:] == ["XML", "softphone_conf"]
            partner = self.channels[leg]["variable_signal_bond"]
            self._join(partner, room)
            self._join(leg, room)
            return "+OK\n"
        if verb == "conference":
            room = parts[1]
            if parts[2] == "json_list":
                if not self.rooms.get(room):
                    return f"-ERR Conference {room} not found\n"
                return json.dumps([{"conference_name": room, "members": [
                    {"id": int(self.channels[u]["variable_conference_member_id"]), "uuid": u,
                     "flags": {"can_speak": True, "can_hear": True, "talking": False}}
                    for u in self.rooms[room]]}])
            return f"+OK {parts[2]} {parts[3]}\n"
        raise AssertionError(f"unexpected ESL command: {command}")

    async def bgapi_submit(self, command):
        self.commands.append(command)
        fut = asyncio.get_running_loop().create_future()
        if self.originate_result.startswith("+OK"):
            new_uuid = re.search(r"origination_uuid=([0-9a-f-]{36})", command).group(1)
            room = command.split()[-3]
            party = re.search(r"softphone_party=(ext:\d+)", command).group(1)
            inviter = re.search(r"softphone_conf_invited_by=([0-9a-f-]{36})", command).group(1)
            self.channels[new_uuid] = {
                "Answer-State": "answered", "variable_softphone_party": party,
                "variable_softphone_conf_invited_by": inviter,
            }
            self._join(new_uuid, room)
            fut.set_result(f"+OK {new_uuid}\n")
        else:
            fut.set_result(self.originate_result + "\n")
        return "accepted", fut

    async def wait_for_event(self, predicate, timeout=5.0):
        await asyncio.sleep(timeout)
        return None


@pytest.fixture
def fs(monkeypatch):
    from services import esl_client, softphone_conference
    fake = FakeFS()
    monkeypatch.setattr(esl_client, "get_esl_client", lambda: fake)
    softphone_conference._party_cache.clear()
    softphone_conference._adding.clear()
    return fake


# ---------------------------------------------------------------------------
# Pure rules (no database)
# ---------------------------------------------------------------------------
def test_originate_command_is_built_from_checked_parts_only():
    from services import softphone_conference as conf
    cmd = conf.build_originate(
        new_uuid=X_UUID, room="call_5_0123456789abcdef", customer_id=5, target="103",
        from_extension="101", from_name=conf.safe_caller_name("Alice O'Hara <x>; $${y}", "101"),
        inviter_uuid=A_UUID)
    assert cmd == (
        "originate {origination_uuid=" + X_UUID + ",origination_caller_id_number=101,"
        "origination_caller_id_name='Alice O Hara x y',originate_timeout=20,"
        "ignore_early_media=true,customer_id=5,softphone_party=ext:103,"
        "softphone_conf_invited_by=" + A_UUID + ",process_cdr=false}"
        "verto.rtc/103@customer_5.voiceplatform.local call_5_0123456789abcdef XML softphone_conf")

    good = dict(new_uuid=X_UUID, room="call_5_0123456789abcdef", customer_id=5, target="103",
                from_extension="101", from_name="Alice", inviter_uuid=A_UUID)
    for field, bad in (
        ("target", "103 &park()"), ("target", "+15085551234"), ("target", "103,104"),
        ("from_extension", "101}sofia/external/x"), ("from_name", "a'b"), ("from_name", "a,b=c"),
        ("room", "room_5_100"), ("room", "call_5_0123456789abcdef x"),
        ("room", "call_6_0123456789abcdef"),            # another customer's room
        ("new_uuid", "not-a-uuid"), ("inviter_uuid", X_UUID + "\nuuid_kill"),
    ):
        with pytest.raises(ValueError):
            conf.build_originate(**{**good, field: bad})


def test_caller_name_is_reduced_to_safe_characters():
    from services import softphone_conference as conf
    assert conf.safe_caller_name("  Dr. Ana-María  Núñez ", "101") == "Dr. Ana-Mar a N ez"
    assert conf.safe_caller_name("{}'\",;=", "101") == "101"
    assert conf.safe_caller_name(None, "101") == "101"
    assert len(conf.safe_caller_name("x" * 200, "101")) == 32


def test_failed_invitations_are_explained_in_plain_words():
    from services import softphone_conference as conf
    assert conf.failure_from_job("-ERR USER_BUSY\n", "Bob")["reason"] == "busy"
    assert conf.failure_from_job("-ERR NO_ANSWER", "Bob") == {
        "reason": "no_answer", "message": "Bob did not answer."}
    assert conf.failure_from_job("-ERR CALL_REJECTED", "Bob")["reason"] == "declined"
    assert conf.failure_from_job("-ERR USER_NOT_REGISTERED", "Bob")["reason"] == "offline"
    assert conf.failure_from_job("-ERR ORIGINATOR_CANCEL", "Bob")["reason"] == "cancelled"
    assert conf.failure_from_job("-ERR something odd; x", "Bob")["reason"] == "failed"
    assert conf.failure_from_job(None, "Bob")["reason"] == "failed"


def test_who_is_on_a_leg_and_which_legs_may_be_moved():
    from services import softphone_conference as conf
    verto = {"variable_verto_user": "102@customer_5.voiceplatform.local"}
    assert conf.party_of(verto, 5) == "ext:102"
    assert conf.party_of(verto, 6) == "unknown"          # not this customer's softphone
    assert conf.party_of({"Caller-Caller-ID-Number": "+15085551234"}, 5) == "pstn:+15085551234"
    assert conf.party_of({"Other-Type": "originator", "Caller-Callee-ID-Number": "5085551234",
                          "Caller-Caller-ID-Number": "101"}, 5) == "pstn:5085551234"
    assert conf.party_of({"Caller-Caller-ID-Number": "anonymous;x=1"}, 5) == "unknown"
    for dump in ({}, verto, {"variable_product_type": "ucaas"}):
        assert conf.movable(dump)
    for dump in ({"variable_product_type": "api"}, {"variable_product_type": "rcf"},
                 {"variable_product_type": "trunk"}, {"variable_product_type": "bot"},
                 {"variable_pv_call_sid": "CA" + "0" * 32}, {"variable_fifo_role": "caller"}):
        assert not conf.movable(dump)
    # a meeting room or another customer's room is not an add-a-person room
    in_conf = {"variable_current_application": "conference"}
    assert conf.conference_room_of({**in_conf, "variable_conference_name": "call_5_0123456789abcdef"}, 5)
    assert conf.conference_room_of({**in_conf, "variable_conference_name": "call_5_0123456789abcdef"}, 6) is None
    assert conf.conference_room_of({**in_conf, "variable_conference_name": "room_5_100"}, 5) is None


def test_cdr_ingest_reads_the_profile_from_before_the_conference():
    h.app()
    from routers import cdrs
    before = {"caller_id_number": "101", "destination_number": "102", "context": "default"}
    room = {"caller_id_number": "101", "destination_number": "call_5_0123456789abcdef",
            "context": "softphone_conf"}
    assert cdrs._get_callflow_caller_profile({"callflow": [{"caller_profile": room},
                                                           {"caller_profile": before}]}) == before
    # unchanged for every other call
    assert cdrs._get_callflow_caller_profile({"callflow": [{"caller_profile": before}]}) == before
    assert cdrs._get_callflow_caller_profile({"callflow": {"caller_profile": before}}) == before
    assert cdrs._get_callflow_caller_profile({"callflow": [{"caller_profile": room}]}) == room
    assert cdrs._get_callflow_caller_profile({}) == {}


def test_a_readonly_login_may_use_its_own_call_routes_only():
    from auth.dependencies import readonly_allowed
    assert readonly_allowed("POST", f"/v1/softphone/calls/{A_UUID}/participants")
    assert readonly_allowed("DELETE", f"/softphone/calls/{A_UUID}/participants/pending")
    assert readonly_allowed("PUT", f"/v1/softphone/calls/{A_UUID}/conference/me")
    assert not readonly_allowed("POST", "/v1/softphone/calls/x/participants")
    assert not readonly_allowed("DELETE", f"/v1/softphone/calls/{A_UUID}/participants")


# ---------------------------------------------------------------------------
# Routes (real database, fake FreeSWITCH)
# ---------------------------------------------------------------------------
async def _q1(sql, *args):
    from db import database as db
    row = await db.fetch_one(sql, *args)
    return dict(row) if row else None


async def _mk_customer(account_type="ucaas") -> int:
    return (await _q1(
        "INSERT INTO customers (name, account_type) VALUES ($1, $2) RETURNING id",
        f"Three-way customer {next(_seq)}", account_type))["id"]


async def _mk_user(cid, ext, name, role="user", status="active") -> int:
    uid = (await _q1(
        "INSERT INTO users (email, password_hash, name, role, customer_id, status) "
        "VALUES ($1, 'not-a-hash', $2, $3, $4, 'active') RETURNING id",
        f"tw{next(_seq)}@threeway.example", name, role, cid))["id"]
    await _q1(
        "INSERT INTO extensions (extension, user_id, customer_id, display_name, status) "
        "VALUES ($1, $2, $3, $4, $5) RETURNING id", ext, uid, cid, name, status)
    return uid


async def _call(method, path, headers, **kw):
    async with h.client() as c:
        return await c.request(method, path, headers=headers, **kw)


async def _setup():
    """Customer with extensions 101 Alice, 102 Bob, 103 Cara; plus another
    customer that also has an extension 101."""
    from auth import dependencies
    cid = await _mk_customer()
    alice = await _mk_user(cid, "101", "Alice Adams")
    bob = await _mk_user(cid, "102", "Bob Brown")
    await _mk_user(cid, "103", "Cara Cole")
    other_cid = await _mk_customer()
    mallory = await _mk_user(other_cid, "101", "Mallory")
    dependencies.clear_entitlement_cache()
    return cid, alice, bob, other_cid, mallory


def _add_path(call_id=A_UUID):
    return f"/v1/softphone/calls/{call_id}/participants"


def test_adding_a_person_rings_first_and_moves_the_two_legs_only_after_the_answer(pg, fs):
    async def scenario():
        cid, alice, _bob, _o, _m = await _setup()
        fs.two_party_call(cid)

        r = await _call("POST", _add_path(), bearer(alice, "user", cid), json={"target": "103"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "joined"
        members = body["conference"]["members"]
        assert [(m["number"], m["name"], m["is_me"]) for m in members] == [
            ("101", "Alice Adams", True), ("103", "Cara Cole", False), ("102", "Bob Brown", False)]
        assert body["conference"]["in_conference"] is True

        # ONE originate, built from generated / validated values only.
        (originate,) = fs.sent("originate")
        room = originate.split()[-3]
        assert re.fullmatch(rf"call_{cid}_[0-9a-f]{{16}}", room)
        assert originate.endswith(f"verto.rtc/103@customer_{cid}.voiceplatform.local {room} XML softphone_conf")
        assert "origination_caller_id_number=101," in originate
        assert "origination_caller_id_name='Alice Adams'," in originate
        assert "process_cdr=false}" in originate          # the added leg posts no CDR

        # Order: ring -> (answered) -> prepare both legs -> one transfer of both.
        order = [c.split()[0] for c in fs.commands]
        assert order.index("originate") < order.index("uuid_transfer")
        (transfer,) = fs.sent("uuid_transfer")
        assert transfer == f"uuid_transfer {B_UUID} -both {room} XML softphone_conf"
        prepared = {c.split()[1]: c.split()[2] for c in fs.sent("uuid_setvar_multi")
                    if "park_after_bridge=true" in c}
        # The caller's leg keeps posting its CDR; the callee's leg (which never
        # posted one) must not start now.
        assert prepared[A_UUID] == "park_after_bridge=true;softphone_party=ext:101"
        assert prepared[B_UUID] == "park_after_bridge=true;softphone_party=ext:102;process_cdr=false"
        # The ringing marker is cleared again.
        assert "variable_softphone_conf_invite" not in fs.channels[A_UUID]

        # Either original party may add; a person already on the call is refused.
        r = await _call("POST", _add_path(), bearer(alice, "user", cid), json={"target": "102"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "already_on_call"
        assert len(fs.sent("originate")) == 1 and len(fs.sent("uuid_transfer")) == 1

    pg.run(scenario())


@pytest.mark.parametrize("result,reason", [
    ("-ERR USER_BUSY", "busy"), ("-ERR NO_ANSWER", "no_answer"),
    ("-ERR CALL_REJECTED", "declined"), ("-ERR USER_NOT_REGISTERED", "offline"),
])
def test_a_failed_invitation_leaves_the_two_people_talking(pg, fs, result, reason):
    async def scenario():
        cid, alice, _bob, _o, _m = await _setup()
        fs.two_party_call(cid)
        fs.originate_result = result

        r = await _call("POST", _add_path(), bearer(alice, "user", cid), json={"target": "103"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "failed" and r.json()["reason"] == reason
        assert "Cara Cole" in r.json()["message"]
        # Nothing was moved or changed on the live call.
        assert fs.sent("uuid_transfer") == []
        assert not any("park_after_bridge" in c or "process_cdr" in c for c in fs.sent("uuid_setvar_multi"))
        assert fs.channels[A_UUID]["variable_signal_bond"] == B_UUID
        assert fs.channels[B_UUID]["variable_signal_bond"] == A_UUID
        assert "variable_softphone_conf_invite" not in fs.channels[A_UUID]

    pg.run(scenario())


def test_only_the_callers_own_call_can_be_touched(pg, fs):
    async def scenario():
        cid, alice, bob, other_cid, mallory = await _setup()
        fs.two_party_call(cid)                      # Alice (A leg) <-> Bob (B leg)
        cara = (await _q1("SELECT user_id FROM extensions WHERE customer_id = $1 AND extension = '103'", cid))["user_id"]

        outsiders = [
            bearer(cara, "user", cid),              # same customer, not on the call
            bearer(mallory, "user", other_cid),     # another customer's extension 101
        ]
        for who in outsiders:
            for method, path, kw in (
                ("POST", _add_path(), {"json": {"target": "103"}}),
                ("GET", f"/v1/softphone/calls/{A_UUID}/conference", {}),
                ("DELETE", _add_path() + "/pending", {}),
                ("PUT", f"/v1/softphone/calls/{A_UUID}/conference/me", {"json": {"muted": True}}),
            ):
                r = await _call(method, path, who, **kw)
                assert r.status_code == 404, (method, path, r.text)
                assert r.json()["detail"]["code"] in ("call_not_found", "extension_not_found")
        # Bob may not act on Alice's leg id either: only on his own.
        r = await _call("POST", _add_path(A_UUID), bearer(bob, "user", cid), json={"target": "103"})
        assert r.status_code == 404
        # Nothing but look-ups was ever sent.
        assert {c.split()[0] for c in fs.commands} <= {"uuid_dump"}

        # A call that does not exist, and ids that are not call ids.
        for call_id in (X_UUID, "nope", "ABCDEF11-1111-4111-8111-111111111111", A_UUID + "%20x"):
            r = await _call("POST", _add_path(call_id), bearer(alice, "user", cid), json={"target": "103"})
            assert r.status_code == 404, call_id
        assert fs.sent("originate") == []

        # No session at all.
        assert (await _call("POST", _add_path(), {}, json={"target": "103"})).status_code == 401

        # Bob, on his own leg (the B leg), is allowed.
        r = await _call("POST", _add_path(B_UUID), bearer(bob, "user", cid), json={"target": "103"})
        assert r.status_code == 200 and r.json()["status"] == "joined", r.text
        (transfer,) = fs.sent("uuid_transfer")
        assert transfer.startswith(f"uuid_transfer {A_UUID} -both call_{cid}_")

    pg.run(scenario())


def test_only_an_extension_of_the_same_customer_can_be_added(pg, fs):
    async def scenario():
        cid, alice, _bob, other_cid, _m = await _setup()
        await _mk_user(other_cid, "555", "Only elsewhere")
        await _mk_user(cid, "104", "Gone", status="disabled")
        fs.two_party_call(cid)
        me = bearer(alice, "user", cid)

        for target in ("", "abc", "1", "1234567", "+15085551234", "5085551234", "103 x",
                       "103;uuid_kill", "10\n3", "*97", None, 103, ["103"], "101"):
            r = await _call("POST", _add_path(), me, json={"target": target})
            assert r.status_code == 422, (target, r.text)
            assert r.json()["detail"]["code"] == "invalid_target"
        for target in ("555", "104", "999"):        # other customer's / disabled / none
            r = await _call("POST", _add_path(), me, json={"target": target})
            assert r.status_code == 404 and r.json()["detail"]["code"] == "extension_not_found"
        assert fs.sent("originate") == [] and fs.sent("uuid_transfer") == []

    pg.run(scenario())


def test_only_a_plain_two_party_call_can_become_a_conference(pg, fs):
    async def scenario():
        cid, alice, _bob, _o, _m = await _setup()
        me = bearer(alice, "user", cid)

        # Not bridged to anybody (voicemail, an announcement, a meeting room).
        fs.softphone_leg(A_UUID, cid, "101", current_application="conference",
                         conference_name=f"room_{cid}_100")
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_a_two_party_call"
        view = (await _call("GET", f"/v1/softphone/calls/{A_UUID}/conference", me)).json()
        assert view["in_conference"] is False and view["can_add"] is False

        # Still ringing.
        fs.softphone_leg(A_UUID, cid, "101", partner=B_UUID)["Answer-State"] = "ringing"
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "call_not_connected"

        # The other leg belongs to a call engine (Programmable Voice here).
        fs.softphone_leg(A_UUID, cid, "101", b_leg=True, partner=B_UUID)
        fs.channels[B_UUID] = {"Answer-State": "answered", "variable_signal_bond": A_UUID,
                               "variable_product_type": "api", "Caller-Caller-ID-Number": "+15085551234"}
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_a_two_party_call"

        # The "partner" is not bridged back to this leg.
        fs.softphone_leg(B_UUID, cid, "102", b_leg=True, partner=X_UUID)
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409

        assert fs.sent("originate") == [] and fs.sent("uuid_transfer") == []

        # FreeSWITCH not reachable: 503, never a guess.
        fs.connected = False
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 503

    pg.run(scenario())


def test_a_softphone_call_to_the_phone_network_can_add_a_colleague(pg, fs):
    async def scenario():
        cid, alice, _bob, _o, _m = await _setup()
        fs.softphone_leg(A_UUID, cid, "101", partner=B_UUID, product_type="ucaas")
        fs.channels[B_UUID] = {"Answer-State": "answered", "Other-Type": "originator",
                               "variable_signal_bond": A_UUID, "Caller-Callee-ID-Number": "5085551234",
                               "Caller-Caller-ID-Number": "6175550101"}
        r = await _call("POST", _add_path(), bearer(alice, "user", cid), json={"target": "103"})
        assert r.status_code == 200 and r.json()["status"] == "joined", r.text
        outside = [m for m in r.json()["conference"]["members"] if m["kind"] == "external"]
        assert [(m["number"], m["name"]) for m in outside] == [("5085551234", None)]

    pg.run(scenario())


def test_invitations_are_bounded(pg, fs, monkeypatch):
    async def scenario():
        from db import redis_client
        from services import softphone_conference as conf
        cid, alice, _bob, _o, _m = await _setup()
        fs.two_party_call(cid)
        me = bearer(alice, "user", cid)

        # One invitation at a time per call (the marker lives on the channel,
        # so every API worker sees it).
        fs.channels[A_UUID]["variable_softphone_conf_invite"] = X_UUID
        fs.channels[X_UUID] = {"Answer-State": "ringing", "variable_softphone_conf_invited_by": A_UUID}
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "invite_in_progress"

        # Cancel stops exactly that invitation ...
        r = await _call("DELETE", _add_path() + "/pending", me)
        assert r.json() == {"cancelled": True}
        assert fs.sent("uuid_kill") == [f"uuid_kill {X_UUID} ORIGINATOR_CANCEL"]
        # ... and never a channel this call did not invite, or one that answered.
        fs.channels[X_UUID] = {"Answer-State": "ringing", "variable_softphone_conf_invited_by": B_UUID}
        assert (await _call("DELETE", _add_path() + "/pending", me)).json() == {"cancelled": False}
        fs.channels[X_UUID] = {"Answer-State": "answered", "variable_softphone_conf_invited_by": A_UUID}
        assert (await _call("DELETE", _add_path() + "/pending", me)).json() == {"cancelled": False}
        assert len(fs.sent("uuid_kill")) == 1
        fs.channels.pop(X_UUID)

        # Per-user rate limit.
        async def over(_key, _ttl=60):
            return 11
        monkeypatch.setattr(redis_client, "incr_with_ttl", over)
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 429 and r.json()["detail"]["code"] == "too_many_invites"
        assert fs.sent("originate") == []

        # A full call.
        async def under(_key, _ttl=60):
            return 1
        monkeypatch.setattr(redis_client, "incr_with_ttl", under)
        room = f"call_{cid}_0123456789abcdef"
        fs.channels[B_UUID].pop("variable_signal_bond")
        fs.channels[A_UUID].pop("variable_signal_bond")
        fs.channels[A_UUID].pop("variable_softphone_conf_invite", None)
        fs._join(A_UUID, room)
        for i in range(conf.MAX_MEMBERS - 1):
            u = f"33333333-3333-4333-8333-{i:012d}"
            fs.channels[u] = {"Answer-State": "answered", "variable_softphone_party": "unknown"}
            fs._join(u, room)
        r = await _call("POST", _add_path(), me, json={"target": "103"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "call_full"
        assert fs.sent("originate") == []

    pg.run(scenario())


def test_own_mute_and_hold_in_a_conference_touch_only_the_callers_member(pg, fs):
    async def scenario():
        cid, alice, _bob, _o, _m = await _setup()
        fs.two_party_call(cid)
        me = bearer(alice, "user", cid)
        path = f"/v1/softphone/calls/{A_UUID}/conference/me"

        r = await _call("PUT", path, me, json={"muted": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_in_conference"

        assert (await _call("POST", _add_path(), me, json={"target": "103"})).json()["status"] == "joined"
        room = fs.channels[A_UUID]["variable_conference_name"]
        mine = fs.channels[A_UUID]["variable_conference_member_id"]
        fs.commands.clear()

        assert (await _call("PUT", path, me, json={"muted": True, "held": False})).status_code == 200
        assert fs.sent("conference") == [f"conference {room} mute {mine}", f"conference {room} undeaf {mine}"]
        fs.commands.clear()
        # Hold = cannot hear and cannot be heard; nothing is played to the room.
        assert (await _call("PUT", path, me, json={"muted": False, "held": True})).status_code == 200
        assert fs.sent("conference") == [f"conference {room} mute {mine}", f"conference {room} deaf {mine}"]
        fs.commands.clear()
        assert (await _call("PUT", path, me, json={})).status_code == 200
        assert fs.sent("conference") == [f"conference {room} unmute {mine}", f"conference {room} undeaf {mine}"]

    pg.run(scenario())


def test_product_gate_and_readonly(pg, fs):
    async def scenario():
        from auth import dependencies
        cid, _alice, _bob, _o, _m = await _setup()
        viewer = await _mk_user(cid, "105", "Viewer", role="readonly")
        rcf_cid = await _mk_customer("rcf")
        rcf_user = await _mk_user(rcf_cid, "101", "No UCaaS")
        dependencies.clear_entitlement_cache()

        # A read-only login places calls like anybody else: its own call is its own.
        fs.softphone_leg(A_UUID, cid, "105", partner=B_UUID)
        fs.softphone_leg(B_UUID, cid, "102", b_leg=True, partner=A_UUID)
        r = await _call("POST", _add_path(), bearer(viewer, "readonly", cid), json={"target": "103"})
        assert r.status_code == 200 and r.json()["status"] == "joined", r.text

        # A customer without unified communications has no softphone routes.
        r = await _call("POST", _add_path(), bearer(rcf_user, "user", rcf_cid), json={"target": "103"})
        assert r.status_code == 403 and r.json() == {"detail": "product_not_enabled"}

    pg.run(scenario())
