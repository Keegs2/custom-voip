"""The softphone's call history — ``GET /cdrs/my-history``.

Direction is per signed-in user (a call I placed is outbound, a call I received
is inbound, an inbound call my phone did not answer is missed), derived at read
time; the stored ``cdrs.direction`` is never changed.

The DB tests run the real CDR ingest and the real route against a throwaway
PostgreSQL built from docker/postgres/init/*.sql (tests/pg_harness.py). They
SKIP when no PostgreSQL binaries are available (set TEST_PG_BIN).

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_call_history.py -q
"""
import itertools
import time
import uuid as uuidlib

import api_harness as h
from api_harness import bearer

_seq = itertools.count(1)


# ---------------------------------------------------------------------------
# Pure derivation
# ---------------------------------------------------------------------------

def _row(caller, dest, *, billable_ms=0, bridged=False, uuid="a-leg"):
    return {
        "uuid": uuid, "caller_id": caller, "destination": dest,
        "billable_ms": billable_ms, "hangup_cause": "NORMAL_CLEARING",
        "bridge_uuid": "b-leg" if bridged else uuid, "start_time": None,
    }


def test_canonical_makes_every_spelling_of_a_number_equal():
    from services import call_history as ch
    assert ch.canonical("+16175550101") == ch.canonical("16175550101") \
        == ch.canonical("6175550101") == "6175550101"
    assert ch.canonical("101") == "101"
    assert ch.canonical(None) == ""
    assert set(ch.number_variants("+16175550101")) == {
        "+16175550101", "16175550101", "6175550101"}
    assert ch.number_variants("101") == ["101"]
    assert ch.number_variants(None) == []


def test_one_extension_call_is_outbound_for_the_caller_and_inbound_for_the_callee():
    from services import call_history as ch
    names = {"101": "Alice", "102": "Bob"}
    row = _row("101", "102", billable_ms=42_000, bridged=True)

    caller = ch.derive_entry(row, ch.own_keys("101", None), names)
    callee = ch.derive_entry(row, ch.own_keys("102", None), names)
    other = ch.derive_entry(row, ch.own_keys("103", None), names)

    assert (caller["direction"], caller["remote_number"], caller["remote_name"]) == \
        ("outbound", "102", "Bob")
    assert (callee["direction"], callee["remote_number"], callee["remote_name"]) == \
        ("inbound", "101", "Alice")
    assert caller["missed"] is False and callee["missed"] is False
    assert caller["duration_seconds"] == callee["duration_seconds"] == 42
    assert other is None


def test_missed_is_an_inbound_call_my_phone_did_not_answer():
    from services import call_history as ch
    # Rang out, nobody answered.
    rang = _row("101", "102")
    assert ch.derive_entry(rang, ch.own_keys("102", None), {})["missed"] is True
    # ...and it is never "missed" for the person who placed it.
    placed = ch.derive_entry(rang, ch.own_keys("101", None), {})
    assert (placed["direction"], placed["missed"]) == ("outbound", False)

    # Voicemail answered the caller's leg: talk time, but never bridged to my phone.
    voicemail = _row("101", "102", billable_ms=20_000, bridged=False)
    entry = ch.derive_entry(voicemail, ch.own_keys("102", None), {})
    assert (entry["missed"], entry["duration_seconds"]) == (True, 0)

    # A row with no bridge information falls back to talk time.
    legacy = dict(_row("101", "102", billable_ms=20_000), bridge_uuid=None)
    assert ch.derive_entry(legacy, ch.own_keys("102", None), {})["missed"] is False


def test_outside_calls_match_the_assigned_number_in_any_spelling():
    from services import call_history as ch
    mine = ch.own_keys("101", "+16175550101")
    inbound = ch.derive_entry(_row("+15085551234", "6175550101", billable_ms=5000, bridged=True), mine, {})
    assert (inbound["direction"], inbound["remote_number"]) == ("inbound", "+15085551234")
    outbound = ch.derive_entry(_row("101", "+15085551234", billable_ms=5000, bridged=True), mine, {})
    assert (outbound["direction"], outbound["remote_number"]) == ("outbound", "+15085551234")
    # A colleague's number is named.
    named = ch.derive_entry(_row("101", "16175550102"), mine, {"6175550102": "Bob"})
    assert named["remote_name"] == "Bob"


# ---------------------------------------------------------------------------
# Real ingest + real route
# ---------------------------------------------------------------------------

async def _q1(sql, *args):
    from db import database as db
    row = await db.fetch_one(sql, *args)
    return dict(row) if row else None


async def _mk_customer() -> int:
    return (await _q1(
        "INSERT INTO customers (name, account_type) VALUES ($1, 'ucaas') RETURNING id",
        f"History customer {next(_seq)}"))["id"]


async def _mk_user_with_extension(customer_id: int, extension: str, name: str,
                                  did: str | None = None) -> int:
    user_id = (await _q1(
        "INSERT INTO users (email, password_hash, name, role, customer_id, status) "
        "VALUES ($1, 'not-a-hash', $2, 'user', $3, 'active') RETURNING id",
        f"hist{next(_seq)}@history.example", name, customer_id))["id"]
    await _q1(
        "INSERT INTO extensions (extension, user_id, customer_id, display_name, assigned_did) "
        "VALUES ($1, $2, $3, $4, $5) RETURNING id",
        extension, user_id, customer_id, name, did)
    return user_id


def _verto_extension_cdr(customer_id: int, caller: str, dest: str, *,
                         billsec: int, answered_by_callee: bool) -> dict:
    """The A-leg CDR mod_json_cdr posts for a softphone dialling an extension
    (dialplan ``local_extension``): FreeSWITCH's own ``direction`` is
    ``inbound`` and no product is set."""
    call_uuid = str(uuidlib.uuid4())
    now = int(time.time())
    variables = {
        "uuid": call_uuid, "call_uuid": call_uuid, "direction": "inbound",
        "customer_id": str(customer_id), "destination_number": dest,
        "start_epoch": str(now - 60), "end_epoch": str(now - 10),
        "duration": "50", "billsec": str(billsec),
        "hangup_cause": "NORMAL_CLEARING" if billsec else "NO_ANSWER",
    }
    if billsec:
        variables["answer_epoch"] = str(now - 10 - billsec)
    if answered_by_callee:
        variables["bridge_uuid"] = str(uuidlib.uuid4())
    return {
        "core-uuid": call_uuid,
        "variables": variables,
        "callflow": [{"caller_profile": {
            "caller_id_number": caller, "destination_number": dest, "uuid": call_uuid}}],
    }


async def _ingest(body: dict) -> str:
    async with h.client() as c:
        r = await c.post("/v1/cdrs/ingest", json=body,
                         headers={"X-Ingest-Secret": h.INGEST_SECRET})
    assert r.status_code == 200, r.text
    return body["variables"]["uuid"]


async def _history(user_id: int, customer_id: int, role: str = "user") -> dict:
    async with h.client() as c:
        r = await c.get("/v1/cdrs/my-history", headers=bearer(user_id, role, customer_id))
    assert r.status_code == 200, r.text
    return r.json()


def test_history_gives_caller_and_callee_their_own_view_of_one_cdr(pg):
    async def scenario():
        cid = await _mk_customer()
        other_cid = await _mk_customer()
        alice = await _mk_user_with_extension(cid, "101", "Alice", "+16175550101")
        bob = await _mk_user_with_extension(cid, "102", "Bob")
        carol = await _mk_user_with_extension(cid, "103", "Carol")
        # Another customer may use the same extension numbers.
        stranger = await _mk_user_with_extension(other_cid, "101", "Stranger")

        answered = await _ingest(_verto_extension_cdr(cid, "101", "102", billsec=30, answered_by_callee=True))
        rang_out = await _ingest(_verto_extension_cdr(cid, "101", "102", billsec=0, answered_by_callee=False))
        to_voicemail = await _ingest(_verto_extension_cdr(cid, "102", "101", billsec=12, answered_by_callee=False))

        # What is stored is untouched: the platform's direction, one row a call.
        stored = await _q1(
            "SELECT count(*) AS n, min(direction) AS lo, max(direction) AS hi FROM cdrs "
            "WHERE uuid = ANY($1::text[])", [answered, rang_out, to_voicemail])
        assert (stored["n"], stored["lo"], stored["hi"]) == (3, "inbound", "inbound")

        a = {i["uuid"]: i for i in (await _history(alice, cid))["items"]}
        b = {i["uuid"]: i for i in (await _history(bob, cid))["items"]}

        # Each party sees each call exactly once.
        assert set(a) == set(b) == {answered, rang_out, to_voicemail}

        # Alice placed two calls to Bob and missed one from him.
        assert (a[answered]["direction"], a[answered]["missed"]) == ("outbound", False)
        assert (a[answered]["remote_number"], a[answered]["remote_name"]) == ("102", "Bob")
        assert a[answered]["duration_seconds"] == 30
        assert (a[rang_out]["direction"], a[rang_out]["missed"]) == ("outbound", False)
        assert (a[to_voicemail]["direction"], a[to_voicemail]["missed"]) == ("inbound", True)
        assert a[to_voicemail]["remote_name"] == "Bob"

        # Bob received them: one answered, one missed; his own call is outbound.
        assert (b[answered]["direction"], b[answered]["missed"]) == ("inbound", False)
        assert (b[answered]["remote_number"], b[answered]["remote_name"]) == ("101", "Alice")
        assert (b[rang_out]["direction"], b[rang_out]["missed"]) == ("inbound", True)
        assert (b[to_voicemail]["direction"], b[to_voicemail]["missed"]) == ("outbound", False)

        # Nobody else's calls: a colleague, and the same extension elsewhere.
        assert (await _history(carol, cid))["items"] == []
        assert (await _history(stranger, other_cid))["items"] == []

        # Only party, time and talk time leave the API.
        assert set(a[answered]) == {
            "uuid", "direction", "missed", "answered", "remote_number",
            "remote_name", "duration_seconds", "hangup_cause", "start_time"}

    pg.run(scenario())


def test_history_is_empty_without_a_softphone_extension(pg):
    async def scenario():
        cid = await _mk_customer()
        user_id = (await _q1(
            "INSERT INTO users (email, password_hash, name, role, customer_id, status) "
            "VALUES ($1, 'not-a-hash', 'No Phone', 'user', $2, 'active') RETURNING id",
            f"hist{next(_seq)}@history.example", cid))["id"]
        body = await _history(user_id, cid)
        assert (body["items"], body["extension"]) == ([], None)
        # An administrator without a home customer and without an extension.
        admin = await _history(990001, None, role="admin")
        assert admin["items"] == []

        async with h.client() as c:
            assert (await c.get("/v1/cdrs/my-history")).status_code == 401

    pg.run(scenario())
