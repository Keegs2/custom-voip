"""Programmable Voice core — docs/PV_FOUNDATION_CONTRACT.md K1, K2, K3, K4.

Script 49 (schema, the FreeSWITCH views, ``pv_take_command``), the call state
machine under duplicated / out-of-order / multi-worker events, the events the
API accepts from FreeSWITCH, the dispatcher (no double placement, restart
recovery, failure reasons), commands to live calls and the reconciler.

Real database (tests/pg_harness.py, built from docker/postgres/init); a fake
FreeSWITCH and a fake Redis. No network.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_core.py -q
"""
import asyncio
import itertools
from datetime import datetime, timedelta, timezone

import pytest

import api_harness as h  # noqa: F401  (import path + test-only secrets)

_seq = itertools.count(1)


# ---------------------------------------------------------------------------
# Helpers shared with tests/test_pv_api.py
# ---------------------------------------------------------------------------

async def q(sql, *args):
    from db import database as db
    return [dict(r) for r in await db.fetch_all(sql, *args)]


async def q1(sql, *args):
    from db import database as db
    row = await db.fetch_one(sql, *args)
    return dict(row) if row else None


async def ex(sql, *args):
    from db import database as db
    return await db.execute(sql, *args)


def did() -> str:
    return f"+1339555{next(_seq):04d}"


async def mk_customer(account_type="api", balance=10, status="active", international=False,
                      max_concurrent=30) -> int:
    row = await q1(
        """INSERT INTO customers (name, account_type, balance, status,
                                  international_calling_enabled, max_concurrent_calls)
           VALUES ($1, $2, $3, $4, $5, $6) RETURNING id""",
        f"PV customer {next(_seq)}", account_type, balance, status, international, max_concurrent)
    return row["id"]


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    return (await q1(
        "INSERT INTO users (email, password_hash, customer_id, role, name) "
        "VALUES ($1, 'x', $2, $3, $4) RETURNING id",
        f"pv{n}@test.example", customer_id, role, f"PV User {n}"))["id"]


async def mk_inventory(customer_id, status="assigned", number=None) -> str:
    number = number or did()
    await ex("INSERT INTO did_inventory (did, customer_id, status, product_type) "
             "VALUES ($1, $2, $3, 'api')", number, customer_id, status)
    return number


async def mk_number(customer_id, enabled=True, **cols) -> str:
    """A number assigned to the customer and attached to Programmable Voice."""
    number = await mk_inventory(customer_id)
    await ex(
        """INSERT INTO api_dids (customer_id, did, voice_url, voice_method, fallback_url,
                                 status_callback, status_callback_events, enabled)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
        customer_id, number, cols.get("voice_url", "https://app.example.com/voice"),
        cols.get("voice_method", "POST"), cols.get("fallback_url"),
        cols.get("status_callback"), cols.get("status_callback_events", ["completed"]), enabled)
    return number


class FakeRedis:
    """The few commands ``pv.limits`` uses."""

    def __init__(self):
        self.counts = {}
        self.ttls = {}
        self.fail = False

    def pipeline(self, transaction=True):
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def incr(self, key):
        self.ops.append(("incr", key, None))

    def expire(self, key, ttl):
        self.ops.append(("expire", key, ttl))

    async def execute(self):
        if self.redis.fail:
            raise ConnectionError("redis is down")
        out = []
        for op, key, arg in self.ops:
            if op == "incr":
                self.redis.counts[key] = self.redis.counts.get(key, 0) + 1
                out.append(self.redis.counts[key])
            else:
                self.redis.ttls[key] = arg
                out.append(True)
        return out


@pytest.fixture()
def redis(monkeypatch):
    from db import redis_client as cache
    fake = FakeRedis()
    monkeypatch.setattr(cache, "client", fake)
    return fake


@pytest.fixture()
def no_redis(monkeypatch):
    """Redis is down, and nothing tries to reach it."""
    from db import redis_client as cache

    async def nothing():
        return None
    monkeypatch.setattr(cache, "client", None)
    monkeypatch.setattr(cache, "_try_reinit", nothing)


class FakeSwitch:
    """FreeSWITCH as ``pv`` sees it through ``services.esl_client``."""

    def __init__(self):
        self.connected = True
        self.commands = []          # every command handed over
        self.submit = "accepted"    # outcome of submit_originate
        self.jobs = []              # job futures of accepted originates
        self.exists = False         # answer of channel_exists
        self.control = True         # answer of kill / reenter / send_digits

    async def submit_originate(self, command):
        self.commands.append(command)
        if self.submit != "accepted":
            return self.submit, None
        job = asyncio.get_running_loop().create_future()
        self.jobs.append(job)
        return "accepted", job

    async def channel_exists(self, call_uuid):
        self.commands.append(f"uuid_exists {call_uuid}")
        return self.exists

    async def kill_channel(self, call_uuid, cause="NORMAL_CLEARING"):
        self.commands.append(f"uuid_kill {call_uuid} {cause}")
        return self.control

    async def reenter_call(self, call_uuid):
        self.commands.append(f"uuid_transfer {call_uuid} pv_reenter XML pv_control")
        return self.control

    def get_call(self, call_uuid):
        return None                 # the live-call registry knows no call

    def get_call(self, call_uuid):
        return None                 # the live-call registry knows no call

    async def send_digits(self, call_uuid, digits):
        self.commands.append(f"uuid_send_dtmf {call_uuid} {digits}")
        return self.control

    def originates(self):
        return [c for c in self.commands if c.startswith("originate ")]


@pytest.fixture()
def switch(monkeypatch):
    from services import esl_client
    fake = FakeSwitch()
    monkeypatch.setattr(esl_client, "get_esl_client", lambda: fake)
    for name in ("submit_originate", "channel_exists", "kill_channel", "reenter_call",
                 "send_digits"):
        monkeypatch.setattr(esl_client, name, getattr(fake, name))
    monkeypatch.setenv("SBC_PROXY_IP", "10.0.0.5")
    monkeypatch.delenv("TEST_MODE", raising=False)
    return fake


@pytest.fixture()
def fresh(pg):
    """The database with no live call left over from another test (the
    dispatcher and the reconciler look at every customer's calls)."""
    pg.run(ex("UPDATE pv_calls SET status = 'failed', failure_reason = 'test_cleanup' "
              "WHERE status IN ('queued', 'initiated', 'ringing', 'in-progress')"))
    return pg


@pytest.fixture()
def callbacks(monkeypatch):
    """Records the status callbacks ``apply_event`` queues: (call_sid, event, status)."""
    from pv import delivery
    seen = []

    async def record(conn, call, event):
        seen.append((call["call_sid"], event, call["status"]))
    monkeypatch.setattr(delivery, "enqueue_status_callback", record)
    return seen


def new_sid() -> str:
    from pv import ids
    return ids.call_sid_from_uuid(ids.new_call_uuid())


#: A fixed time for events, away from the day the tests run on.
T0 = datetime(2031, 3, 4, 15, 0, 0, tzinfo=timezone.utc)


def ev(call_sid, customer_id, event_type, detail=None, *, at=T0, event_id=None, fact=None):
    from pv import ids
    return {
        "event_id": event_id or (ids.derived_event_id(call_sid, fact) if fact else ids.new_event_id()),
        "call_sid": call_sid, "customer_id": customer_id, "at": at, "type": event_type,
        "detail": detail or {},
    }


async def queued_call(customer_id, **cols) -> str:
    """An API-placed call in the queue, written the way create_call writes it."""
    sid = new_sid()
    await ex(
        """INSERT INTO pv_calls (call_sid, customer_id, direction, from_number, to_number, status,
                                 voice_url, status_callback, status_callback_events,
                                 ring_timeout_seconds, max_duration_seconds, queued_at)
           VALUES ($1, $2, 'outbound-api', $3, $4, 'queued', 'https://app.example.com/voice',
                   $5, $6, 30, $7, NOW() - make_interval(secs => $8::int))""",
        sid, customer_id, cols.get("from_number", "+16175550100"),
        cols.get("to_number", "+16175550199"), cols.get("status_callback"),
        cols.get("status_callback_events", ["initiated", "ringing", "answered", "completed"]),
        cols.get("max_duration", 3600), cols.get("age", 0))
    return sid


async def call_row(call_sid):
    return await q1("SELECT * FROM pv_calls WHERE call_sid = $1", call_sid)


async def apply(event):
    from pv import calls
    return await calls.emit(event)


INBOUND = {"direction": "inbound", "from": "+12125550111", "to": "+16175550100"}


# ---------------------------------------------------------------------------
# K1 — identifiers
# ---------------------------------------------------------------------------

def test_call_sid_is_the_channel_uuid_without_dashes():
    from pv import ids
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    sid = ids.call_sid_from_uuid(uuid)
    assert sid == "CA0f8fad5bd9cb469fa16570867728950e" and ids.is_call_sid(sid)
    assert ids.call_uuid_from_sid(sid) == uuid
    for bad in ("CA123", "ca0f8fad5bd9cb469fa16570867728950e", "CA0F8FAD5BD9CB469FA16570867728950E",
                "CA0f8fad5bd9cb469fa16570867728950e\n", None, 7):
        assert not ids.is_call_sid(bad)
    with pytest.raises(ValueError):
        ids.call_uuid_from_sid("CAzz")
    with pytest.raises(ValueError):
        ids.call_sid_from_uuid("not-a-uuid")


def test_api_key_format_and_hash():
    from pv import ids
    seen = set()
    for _ in range(50):
        key, prefix, secret_hash = ids.generate_api_key()
        assert ids.API_KEY_RE.match(key)
        parsed = ids.parse_api_key(key)
        assert parsed.prefix == prefix and len(parsed.secret) == 40
        assert secret_hash == ids.hash_secret(parsed.secret) and len(secret_hash) == 64
        assert parsed.secret not in secret_hash and key not in secret_hash
        assert ids.secret_matches(parsed.secret, secret_hash)
        assert not ids.secret_matches(parsed.secret[:-1] + "!", secret_hash)
        seen.add(key)
    assert len(seen) == 50
    for bad in ("", "crag_live_short_x", "crag_test_" + "a" * 12 + "_" + "b" * 40,
                "crag_live_" + "a" * 12 + "_" + "b" * 39, "crag_live_" + "a" * 12 + "_" + "b" * 40 + "\n",
                "crag_live_" + "a" * 11 + "-_" + "b" * 40, None):
        assert ids.parse_api_key(bad) is None


def test_derived_event_ids_are_the_same_on_every_worker():
    from pv import ids
    sid = new_sid()
    assert ids.derived_event_id(sid, "call.answered") == ids.derived_event_id(sid, "call.answered")
    assert ids.derived_event_id(sid, "call.answered") != ids.derived_event_id(sid, "call.completed")
    assert ids.derived_event_id(sid, "x") != ids.derived_event_id(new_sid(), "x")


# ---------------------------------------------------------------------------
# K2 — script 49
# ---------------------------------------------------------------------------

PV_TABLES = ("pv_api_keys", "pv_calls", "pv_call_events", "pv_call_commands", "pv_idempotency")

VIEW_COLUMNS = {
    "pv_fs_number": ["did", "customer_id", "account_sid", "enabled", "voice_url", "voice_method",
                     "fallback_url", "customer_active", "international_enabled",
                     "max_concurrent_calls"],
    "pv_fs_call": ["call_uuid", "call_sid", "customer_id", "account_sid", "from_number",
                   "to_number", "voice_url", "voice_method", "fallback_url",
                   "ring_timeout_seconds", "max_duration_seconds", "customer_active",
                   "international_enabled", "max_concurrent_calls"],
    "pv_fs_command": ["id", "call_uuid", "command", "args"],
}

CALL_COLUMNS = {
    "call_sid", "customer_id", "parent_call_sid", "direction", "from_number", "to_number",
    "status", "number_did", "voice_url", "voice_method", "fallback_url", "status_callback",
    "status_callback_events", "ring_timeout_seconds", "max_duration_seconds", "queued_at",
    "started_at", "answered_at", "ended_at", "duration_seconds", "hangup_cause", "sip_code",
    "failure_reason", "node", "price", "price_unit", "billed_seconds", "rated_at", "created_at",
    "updated_at",
}


def test_schema_objects_and_grants(pg):
    async def go():
        tables = {r["tablename"] for r in await q(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        assert set(PV_TABLES) <= tables
        cols = {r["column_name"] for r in await q(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'pv_calls'")}
        assert CALL_COLUMNS <= cols
        for table, wanted in {
            "pv_api_keys": {"id", "customer_id", "name", "prefix", "secret_hash", "scopes",
                            "created_by", "created_at", "last_used_at", "expires_at", "revoked_at"},
            "pv_call_events": {"event_id", "call_sid", "customer_id", "at", "seq", "type", "detail"},
            "pv_call_commands": {"id", "call_sid", "customer_id", "command", "args", "created_at",
                                 "taken_at"},
            "pv_idempotency": {"customer_id", "key", "request_hash", "status_code", "response",
                               "created_at"},
        }.items():
            got = {r["column_name"] for r in await q(
                "SELECT column_name FROM information_schema.columns WHERE table_name = $1", table)}
            assert got == wanted, table
        for table in PV_TABLES:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert (await q1("SELECT has_table_privilege('api', $1, $2) AS ok", table, priv))["ok"]
                assert not (await q1("SELECT has_table_privilege('freeswitch', $1, $2) AS ok",
                                     table, priv))["ok"], (table, priv)
        for seq in ("pv_api_keys_id_seq", "pv_call_events_seq_seq", "pv_call_commands_id_seq"):
            assert (await q1("SELECT has_sequence_privilege('api', $1, 'USAGE') AS ok", seq))["ok"]
        idx = {r["indexdef"] for r in await q(
            "SELECT indexdef FROM pg_indexes WHERE tablename IN ('pv_idempotency', 'pv_api_keys')")}
        assert any("UNIQUE" in d and "(customer_id, key)" in d for d in idx)
        assert any("UNIQUE" in d and "(prefix)" in d for d in idx)
    pg.run(go())


def test_every_customer_has_a_unique_account_sid(pg):
    async def go():
        from pv import ids
        rows = await q("SELECT id, account_sid FROM customers")
        assert rows and all(ids.is_account_sid(r["account_sid"]) for r in rows)
        assert len({r["account_sid"] for r in rows}) == len(rows)
        # a customer created by any writer gets one
        cid = await mk_customer()
        sid = (await q1("SELECT account_sid FROM customers WHERE id = $1", cid))["account_sid"]
        assert ids.is_account_sid(sid)
        import asyncpg
        with pytest.raises(asyncpg.UniqueViolationError):
            await ex("UPDATE customers SET account_sid = $1 WHERE id = $2", sid, await mk_customer())
        with pytest.raises(asyncpg.CheckViolationError):
            await ex("UPDATE customers SET account_sid = 'AC123' WHERE id = $1", cid)
    pg.run(go())


def test_views_as_the_freeswitch_role(pg):
    """FreeSWITCH reads the three views (columns exactly as K2), runs
    pv_take_command, and nothing else."""
    async def go():
        from db import database as db
        from pv import ids
        cid = await mk_customer(international=True, max_concurrent=7)
        number = await mk_number(cid, fallback_url="https://app.example.com/fallback",
                                 voice_method="GET")
        off = await mk_number(cid, enabled=False)
        live = await queued_call(cid)
        done = await queued_call(cid)
        await apply(ev(done, cid, "call.completed", {"status": "failed"}))
        inbound = new_sid()
        await apply(ev(inbound, cid, "call.initiated", INBOUND))
        account_sid = (await q1("SELECT account_sid FROM customers WHERE id = $1", cid))["account_sid"]

        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE freeswitch")
                for view, cols in VIEW_COLUMNS.items():
                    actual = [r["column_name"] for r in await conn.fetch(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = $1 ORDER BY ordinal_position", view)]
                    assert actual == cols, view

                row = dict(await conn.fetchrow("SELECT * FROM pv_fs_number WHERE did = $1", number))
                assert row == {
                    "did": number, "customer_id": cid, "account_sid": account_sid, "enabled": True,
                    "voice_url": "https://app.example.com/voice", "voice_method": "GET",
                    "fallback_url": "https://app.example.com/fallback", "customer_active": True,
                    "international_enabled": True, "max_concurrent_calls": 7}
                assert (await conn.fetchrow(
                    "SELECT enabled FROM pv_fs_number WHERE did = $1", off))["enabled"] is False

                # one row per NON-TERMINAL API-placed call, found by the dashed UUID
                row = dict(await conn.fetchrow(
                    "SELECT * FROM pv_fs_call WHERE call_uuid = $1::uuid",
                    ids.call_uuid_from_sid(live)))
                assert str(row.pop("call_uuid")) == ids.call_uuid_from_sid(live)
                assert row == {
                    "call_sid": live, "customer_id": cid, "account_sid": account_sid,
                    "from_number": "+16175550100", "to_number": "+16175550199",
                    "voice_url": "https://app.example.com/voice", "voice_method": "POST",
                    "fallback_url": None, "ring_timeout_seconds": 30,
                    "max_duration_seconds": 3600, "customer_active": True,
                    "international_enabled": True, "max_concurrent_calls": 7}
                for other in (done, inbound):
                    assert await conn.fetchrow("SELECT 1 FROM pv_fs_call WHERE call_sid = $1",
                                               other) is None
        for table in PV_TABLES:
            assert not (await q1("SELECT has_table_privilege('freeswitch', $1, 'SELECT') AS ok",
                                 table))["ok"], table
        for view in VIEW_COLUMNS:
            assert (await q1("SELECT has_table_privilege('freeswitch', $1, 'SELECT') AS ok", view))["ok"]
            for priv in ("INSERT", "UPDATE", "DELETE"):
                assert not (await q1("SELECT has_table_privilege('freeswitch', $1, $2) AS ok",
                                     view, priv))["ok"]
        assert (await q1("SELECT has_function_privilege('freeswitch', 'pv_take_command(uuid)', "
                         "'EXECUTE') AS ok"))["ok"]
        assert not (await q1("SELECT has_function_privilege('public', 'pv_take_command(uuid)', "
                             "'EXECUTE') AS ok"))["ok"]
    pg.run(go())


def test_number_view_drops_a_number_no_longer_assigned(pg):
    async def go():
        cid, other = await mk_customer(), await mk_customer()
        number = await mk_number(cid)
        assert await q1("SELECT 1 FROM pv_fs_number WHERE did = $1", number)
        await ex("UPDATE did_inventory SET customer_id = $1 WHERE did = $2", other, number)
        assert await q1("SELECT 1 FROM pv_fs_number WHERE did = $1", number) is None
        await ex("UPDATE did_inventory SET customer_id = $1, status = 'reserved' WHERE did = $2",
                 cid, number)
        assert await q1("SELECT 1 FROM pv_fs_number WHERE did = $1", number) is None
        await ex("UPDATE customers SET status = 'suspended' WHERE id = $1", cid)
        await ex("UPDATE did_inventory SET status = 'assigned' WHERE did = $1", number)
        assert (await q1("SELECT customer_active FROM pv_fs_number WHERE did = $1",
                         number))["customer_active"] is False
    pg.run(go())


def test_take_command_as_freeswitch_takes_each_command_once_oldest_first(pg):
    async def go():
        from db import database as db
        from pv import ids
        cid = await mk_customer()
        sid, other = await queued_call(cid), await queued_call(cid)
        for call_sid, url in ((sid, "https://a.example.com/1"), (sid, "https://a.example.com/2"),
                              (other, "https://a.example.com/other")):
            await ex("INSERT INTO pv_call_commands (call_sid, customer_id, command, args) "
                     "VALUES ($1, $2, 'redirect', jsonb_build_object('url', $3::text, 'method', 'POST'))",
                     call_sid, cid, url)
        uuid = ids.call_uuid_from_sid(sid)
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE freeswitch")
                waiting = await conn.fetch(
                    "SELECT id, command, args::text AS args FROM pv_fs_command "
                    "WHERE call_uuid = $1::uuid ORDER BY id", uuid)
                assert len(waiting) == 2
                taken = [await conn.fetchrow(
                    "SELECT id, command, args::text AS args FROM pv_take_command($1::uuid)", uuid)
                    for _ in range(3)]
                assert [t["id"] if t else None for t in taken] == [waiting[0]["id"],
                                                                    waiting[1]["id"], None]
                assert taken[0]["command"] == "redirect" and "a.example.com/1" in taken[0]["args"]
                assert await conn.fetch("SELECT 1 FROM pv_fs_command WHERE call_uuid = $1::uuid",
                                        uuid) == []
        # the other call's command is untouched
        assert (await q1("SELECT taken_at FROM pv_call_commands WHERE call_sid = $1",
                         other))["taken_at"] is None

        # two sessions asking at the same moment never get the same command
        await ex("INSERT INTO pv_call_commands (call_sid, customer_id, command) "
                 "VALUES ($1, $2, 'redirect')", sid, cid)

        async def take():
            return await q("SELECT id FROM pv_take_command($1::uuid)", uuid)
        results = await asyncio.gather(*[take() for _ in range(4)])
        assert sum(len(r) for r in results) == 1
    pg.run(go())


def test_a_terminal_status_is_final_in_the_database(pg):
    async def go():
        import asyncpg
        cid = await mk_customer()
        sid = await queued_call(cid)
        await ex("UPDATE pv_calls SET status = 'completed' WHERE call_sid = $1", sid)
        with pytest.raises(asyncpg.PostgresError, match="is final"):
            await ex("UPDATE pv_calls SET status = 'in-progress' WHERE call_sid = $1", sid)
        with pytest.raises(asyncpg.PostgresError, match="is final"):
            await ex("UPDATE pv_calls SET status = 'failed' WHERE call_sid = $1", sid)
        # rating the finished call is still possible
        await ex("UPDATE pv_calls SET price = 0.012, price_unit = 'USD', billed_seconds = 60, "
                 "rated_at = NOW() WHERE call_sid = $1", sid)
        with pytest.raises(asyncpg.CheckViolationError):
            await ex("UPDATE pv_calls SET status = 'paused' WHERE call_sid = $1",
                     await queued_call(cid))
    pg.run(go())


# ---------------------------------------------------------------------------
# K3 — the state machine
# ---------------------------------------------------------------------------

def _call(status, **cols):
    return {"status": status, "started_at": None, "answered_at": None, "node": None,
            "failure_reason": None, **cols}


@pytest.mark.parametrize("status,event,expected", [
    ("queued", "call.initiated", "initiated"),
    ("queued", "call.ringing", "ringing"),
    ("queued", "call.answered", "in-progress"),
    ("initiated", "call.initiated", None),
    ("initiated", "call.ringing", "ringing"),
    ("ringing", "call.initiated", None),
    ("ringing", "call.ringing", None),
    ("ringing", "call.answered", "in-progress"),
    ("in-progress", "call.initiated", None),
    ("in-progress", "call.ringing", None),
    ("in-progress", "call.answered", None),
    ("in-progress", "call.completed", "failed"),      # no status, never answered -> failed
])
def test_transition_only_moves_forward(status, event, expected):
    from pv import calls
    changes = calls.transition(_call(status), event, T0, {})
    assert (changes or {}).get("status") == expected


@pytest.mark.parametrize("terminal", ["completed", "busy", "no-answer", "failed", "canceled"])
@pytest.mark.parametrize("event", ["call.initiated", "call.ringing", "call.answered",
                                   "call.completed"])
def test_transition_never_leaves_a_terminal_status(terminal, event):
    from pv import calls
    assert calls.transition(_call(terminal), event, T0, {"status": "completed"}) is None


def test_transition_completed_details():
    from pv import calls
    answered = T0 - timedelta(seconds=42)
    done = calls.transition(_call("in-progress", answered_at=answered, started_at=answered),
                            "call.completed", T0, {"hangup_cause": "NORMAL_CLEARING", "sip_code": 200})
    assert done == {"status": "completed", "ended_at": T0, "duration_seconds": 42,
                    "hangup_cause": "NORMAL_CLEARING", "sip_code": 200}
    busy = calls.transition(_call("ringing"), "call.completed", T0,
                            {"status": "busy", "hangup_cause": "USER_BUSY", "sip_code": "486",
                             "duration_seconds": 0})
    assert busy["status"] == "busy" and busy["sip_code"] == 486 and "failure_reason" not in busy
    failed = calls.transition(_call("queued"), "call.completed", T0,
                              {"status": "failed", "failure_reason": "switch_unavailable"})
    assert failed["status"] == "failed" and failed["failure_reason"] == "switch_unavailable"
    # an unknown status from the wire never reaches the row
    odd = calls.transition(_call("ringing"), "call.completed", T0,
                           {"status": "exploded", "sip_code": 99999, "duration_seconds": -4})
    assert odd["status"] == "failed" and odd["sip_code"] is None and odd["duration_seconds"] == 0
    assert odd["failure_reason"] == "call_failed"


def test_api_placed_call_goes_through_every_state_once(pg, callbacks):
    async def go():
        cid = await mk_customer()
        sid = await queued_call(cid)
        steps = [("call.initiated", {"node": "fs-1"}, "initiated"), ("call.ringing", {}, "ringing"),
                 ("call.answered", {}, "in-progress"),
                 ("call.completed", {"status": "completed", "hangup_cause": "NORMAL_CLEARING",
                                     "sip_code": 200, "duration_seconds": 12, "billsec": 12,
                                     "ended_by": "callee"}, "completed")]
        for i, (event_type, detail, status) in enumerate(steps):
            event = ev(sid, cid, event_type, detail, at=T0 + timedelta(seconds=i), fact=event_type)
            changed = await apply(event)
            assert changed["status"] == status and changed["call_sid"] == sid
            assert await apply(event) is None            # the same event again: nothing
        row = await call_row(sid)
        assert row["status"] == "completed" and row["node"] == "fs-1"
        assert row["started_at"] == T0 and row["answered_at"] == T0 + timedelta(seconds=2)
        assert row["ended_at"] == T0 + timedelta(seconds=3) and row["duration_seconds"] == 12
        assert row["hangup_cause"] == "NORMAL_CLEARING" and row["sip_code"] == 200
        assert row["failure_reason"] is None
        assert callbacks == [(sid, "initiated", "initiated"), (sid, "ringing", "ringing"),
                             (sid, "answered", "in-progress"), (sid, "completed", "completed")]
        events = await q("SELECT type FROM pv_call_events WHERE call_sid = $1 ORDER BY seq", sid)
        assert [e["type"] for e in events] == [s[0] for s in steps]
    pg.run(go())


def test_out_of_order_and_late_events_never_move_a_call_backwards(pg, callbacks):
    async def go():
        cid = await mk_customer()
        sid = await queued_call(cid)
        # answered arrives before ringing and initiated
        assert (await apply(ev(sid, cid, "call.answered", at=T0 + timedelta(seconds=5))))["status"] == "in-progress"
        assert await apply(ev(sid, cid, "call.ringing", at=T0 + timedelta(seconds=2))) is None
        assert await apply(ev(sid, cid, "call.initiated", at=T0)) is None
        assert (await call_row(sid))["status"] == "in-progress"
        assert (await apply(ev(sid, cid, "call.completed", {"status": "completed"},
                               at=T0 + timedelta(seconds=9))))["status"] == "completed"
        # everything after the end changes nothing, including another ending
        for event_type, detail in (("call.answered", {}), ("call.ringing", {}),
                                   ("call.completed", {"status": "failed"}),
                                   ("call.completed", {"status": "busy"})):
            assert await apply(ev(sid, cid, event_type, detail, at=T0 + timedelta(seconds=20))) is None
        row = await call_row(sid)
        assert row["status"] == "completed" and row["ended_at"] == T0 + timedelta(seconds=9)
        assert row["duration_seconds"] == 4 and row["failure_reason"] is None
        assert [c[1] for c in callbacks] == ["answered", "completed"]
        # ... but every event is on the timeline
        assert (await q1("SELECT COUNT(*) AS n FROM pv_call_events WHERE call_sid = $1", sid))["n"] == 8
    pg.run(go())


def test_inbound_call_is_created_by_its_first_event_with_its_numbers_settings(pg, callbacks):
    async def go():
        cid = await mk_customer()
        number = await mk_number(cid, voice_method="GET",
                                 fallback_url="https://app.example.com/fb",
                                 status_callback="https://app.example.com/status",
                                 status_callback_events=["initiated", "completed"])
        parent = new_sid()
        changed = await apply(ev(parent, cid, "call.initiated", {
            **INBOUND, "to": number, "number_did": number, "node": "fs-2",
            "voice_url": "https://app.example.com/voice"}))
        assert changed["status"] == "initiated" and changed["direction"] == "inbound"
        row = await call_row(parent)
        assert (row["from_number"], row["to_number"], row["number_did"]) == ("+12125550111", number, number)
        assert row["voice_method"] == "GET" and row["fallback_url"] == "https://app.example.com/fb"
        assert row["status_callback"] == "https://app.example.com/status"
        assert row["status_callback_events"] == ["initiated", "completed"]
        assert row["queued_at"] is None and row["started_at"] == T0 and row["node"] == "fs-2"

        # a <Dial> leg is its own call, with its parent
        child = new_sid()
        await apply(ev(child, cid, "call.initiated", {
            "direction": "outbound-dial", "from": number, "to": "+13105550123",
            "parent_call_sid": parent}))
        row = await call_row(child)
        assert row["direction"] == "outbound-dial" and row["parent_call_sid"] == parent
        assert row["status_callback"] is None

        # another customer's number is not consulted, a bad parent is dropped
        stranger = new_sid()
        await apply(ev(stranger, await mk_customer(), "call.initiated", {
            **INBOUND, "number_did": number, "parent_call_sid": "not-a-sid"}))
        row = await call_row(stranger)
        assert row["status_callback"] is None and row["parent_call_sid"] is None
    pg.run(go())


def test_events_that_arrive_before_the_call_exists_are_applied_when_it_appears(pg, callbacks):
    async def go():
        cid = await mk_customer()
        sid = new_sid()
        assert await apply(ev(sid, cid, "call.answered", at=T0 + timedelta(seconds=3))) is None
        assert await apply(ev(sid, cid, "fetch", {"purpose": "voice", "status_code": 200},
                              at=T0 + timedelta(seconds=1))) is None
        assert await call_row(sid) is None
        changed = await apply(ev(sid, cid, "call.initiated", INBOUND, at=T0))
        assert changed["status"] == "in-progress"
        row = await call_row(sid)
        assert row["started_at"] == T0 and row["answered_at"] == T0 + timedelta(seconds=3)
        assert [c[1] for c in callbacks] == ["initiated", "answered"]

        # the whole call before its first event
        sid2 = new_sid()
        await apply(ev(sid2, cid, "call.completed", {"status": "completed", "duration_seconds": 7},
                       at=T0 + timedelta(seconds=10)))
        await apply(ev(sid2, cid, "call.answered", at=T0 + timedelta(seconds=3)))
        changed = await apply(ev(sid2, cid, "call.initiated", INBOUND, at=T0))
        assert changed["status"] == "completed" and changed["duration_seconds"] == 7
    pg.run(go())


def test_four_workers_applying_the_same_events_apply_each_once(pg, callbacks):
    """Every worker receives every event. Each applies the same sequence, with
    the same event ids, at the same time."""
    async def go():
        cid = await mk_customer()
        api_call = await queued_call(cid)
        inbound = new_sid()
        script = []
        for sid, first in ((api_call, {}), (inbound, INBOUND)):
            script += [
                ev(sid, cid, "call.initiated", first, at=T0, fact="i"),
                ev(sid, cid, "call.ringing", at=T0 + timedelta(seconds=1), fact="r"),
                ev(sid, cid, "fetch", {"purpose": "voice", "status_code": 200}, fact="f"),
                ev(sid, cid, "call.answered", at=T0 + timedelta(seconds=2), fact="a"),
                ev(sid, cid, "call.completed", {"status": "completed", "duration_seconds": 30},
                   at=T0 + timedelta(seconds=32), fact="c"),
            ]

        async def worker():
            changed = 0
            for event in script:
                changed += 1 if await apply(event) is not None else 0
            return changed

        results = await asyncio.gather(*[worker() for _ in range(4)])
        assert sum(results) == 8                       # 4 status changes per call, once each
        for sid in (api_call, inbound):
            row = await call_row(sid)
            assert row["status"] == "completed" and row["duration_seconds"] == 30
            assert row["answered_at"] == T0 + timedelta(seconds=2)
            assert (await q1("SELECT COUNT(*) AS n FROM pv_call_events WHERE call_sid = $1",
                             sid))["n"] == 5
            assert sorted(c[1] for c in callbacks if c[0] == sid) == [
                "answered", "completed", "initiated", "ringing"]
    pg.run(go())


def test_workers_racing_different_events_of_a_new_call_lose_nothing(pg, callbacks):
    """No row yet, and the events of one call land on different workers at
    once: whichever order they commit in, the call ends where it should."""
    async def go():
        cid = await mk_customer()
        for _ in range(10):
            sid = new_sid()
            events = [
                ev(sid, cid, "call.completed", {"status": "completed", "duration_seconds": 5},
                   at=T0 + timedelta(seconds=9)),
                ev(sid, cid, "call.answered", at=T0 + timedelta(seconds=4)),
                ev(sid, cid, "call.initiated", INBOUND, at=T0),
                ev(sid, cid, "call.ringing", at=T0 + timedelta(seconds=1)),
            ]
            await asyncio.gather(*[apply(e) for e in events])
            row = await call_row(sid)
            assert row["status"] == "completed", row
            assert row["duration_seconds"] == 5 and row["started_at"] == T0
            mine = [c[1] for c in callbacks if c[0] == sid]
            assert mine.count("completed") == 1 and len(mine) == len(set(mine))
    pg.run(go())


def test_refusal_is_remembered_as_the_reason_of_the_failure(pg, callbacks):
    async def go():
        cid = await mk_customer()
        sid = await queued_call(cid)
        assert await apply(ev(sid, cid, "refused", {"what": "destination", "code": "premium_npa:900",
                                                     "message": "no"})) is None
        assert (await call_row(sid))["failure_reason"] == "premium_npa:900"
        await apply(ev(sid, cid, "refused", {"what": "balance", "code": "second"}))
        changed = await apply(ev(sid, cid, "call.completed", {"status": "failed",
                                                               "hangup_cause": "CALL_REJECTED"}))
        assert changed["status"] == "failed" and changed["failure_reason"] == "premium_npa:900"
    pg.run(go())


def test_apply_event_refuses_events_that_are_not_well_formed(pg):
    async def go():
        from db import database as db
        from pv import calls
        cid = await mk_customer()
        sid = await queued_call(cid)
        good = ev(sid, cid, "call.ringing")
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            for change in ({"call_sid": "CA12"}, {"call_sid": None}, {"type": "call.exploded"},
                           {"event_id": ""}, {"event_id": "x" * 65}, {"at": None},
                           {"detail": ["a"]}, {"detail": {"blob": "x" * 9000}}):
                with pytest.raises(ValueError):
                    await calls.apply_event(conn, {**good, **change})
            # an unknown call of an unknown customer is not written at all
            with pytest.raises(ValueError):
                await calls.apply_event(conn, ev(new_sid(), 99999999, "call.initiated", INBOUND))
            with pytest.raises(ValueError):
                await calls.apply_event(conn, ev(new_sid(), cid, "call.initiated", {"from": "x"}))
        assert (await call_row(sid))["status"] == "queued"
        assert await q("SELECT 1 FROM pv_call_events WHERE call_sid = $1", sid) == []
    pg.run(go())


def test_the_calls_customer_wins_over_the_events_customer(pg, callbacks):
    async def go():
        cid, other = await mk_customer(), await mk_customer()
        sid = await queued_call(cid)
        await apply(ev(sid, other, "call.ringing"))
        assert (await q1("SELECT customer_id FROM pv_call_events WHERE call_sid = $1",
                         sid))["customer_id"] == cid
    pg.run(go())


def test_a_status_change_queues_its_callback_in_the_same_transaction(pg):
    """With API-B's real ``enqueue_status_callback``: the outbox row exists
    exactly when the status change is committed."""
    async def go():
        from db import database as db
        from pv import calls
        cid = await mk_customer()
        sid = await queued_call(cid, status_callback="https://app.example.com/status",
                                status_callback_events=["answered", "completed"])

        async def outbox():
            return [r["event"] for r in await q(
                "SELECT event FROM pv_webhook_outbox WHERE call_sid = $1 ORDER BY seq", sid)]

        await apply(ev(sid, cid, "call.ringing"))           # not asked for
        assert await outbox() == []
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            await calls.apply_event(conn, ev(sid, cid, "call.answered"))
            await tx.rollback()
        assert await outbox() == [] and (await call_row(sid))["status"] == "ringing"
        await apply(ev(sid, cid, "call.answered"))
        await apply(ev(sid, cid, "call.completed", {"status": "completed"}))
        assert await outbox() == ["answered", "completed"]
    pg.run(go())


def test_get_call_is_scoped_to_the_customer(pg):
    async def go():
        from db import database as db
        from pv import calls
        cid, other = await mk_customer(), await mk_customer()
        sid = await queued_call(cid)
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            mine = await calls.get_call(conn, sid, cid)
            assert mine["call_sid"] == sid and mine["account_sid"].startswith("AC")
            assert await calls.get_call(conn, sid, other) is None
            assert (await calls.get_call(conn, sid, None))["customer_id"] == cid
            assert await calls.get_call(conn, "CAnot-a-sid", None) is None
            assert await calls.get_call(conn, new_sid(), None) is None
    pg.run(go())


# ---------------------------------------------------------------------------
# K3 — what the API accepts from FreeSWITCH
# ---------------------------------------------------------------------------

def _pv_headers(sid, **over):
    headers = {"Event-Name": "CUSTOM", "Event-Subclass": "pv::event",
               "PV-Event-Id": "2b1e0d2c-5d1e-4c7b-9a57-0c7f2c1f8e11", "PV-Call-Sid": sid,
               "PV-Customer-Id": "7", "PV-At": "2031-03-04T15:00:00.250Z", "PV-Type": "fetch"}
    headers.update(over)
    return headers


def test_engine_event_parsing():
    from pv import events
    sid = new_sid()
    event = events.engine_event(_pv_headers(sid), '{"purpose": "voice", "status_code": 200}')
    assert event == {"event_id": "2b1e0d2c-5d1e-4c7b-9a57-0c7f2c1f8e11", "call_sid": sid,
                     "customer_id": 7, "at": datetime(2031, 3, 4, 15, 0, 0, 250000, tzinfo=timezone.utc),
                     "type": "fetch", "detail": {"purpose": "voice", "status_code": 200}}
    assert events.engine_event(_pv_headers(sid), "")["detail"] == {}
    for bad_headers, body in (
        (_pv_headers(sid, **{"Event-Subclass": "other::event"}), "{}"),
        (_pv_headers(sid, **{"Event-Name": "CHANNEL_CREATE"}), "{}"),
        (_pv_headers("CA123"), "{}"),
        (_pv_headers(sid, **{"PV-Customer-Id": "7; DROP"}), "{}"),
        (_pv_headers(sid, **{"PV-Customer-Id": "0"}), "{}"),
        (_pv_headers(sid, **{"PV-Type": "command"}), "{}"),       # an API-side type
        (_pv_headers(sid, **{"PV-Type": "anything"}), "{}"),
        (_pv_headers(sid, **{"PV-Event-Id": ""}), "{}"),
        (_pv_headers(sid), "not json"),
        (_pv_headers(sid), "[1, 2]"),
        (_pv_headers(sid), '{"blob": "' + "x" * 9000 + '"}'),
    ):
        assert events.engine_event(bad_headers, body) is None
    # a time that cannot be read falls back to the event's own timestamp
    event = events.engine_event(_pv_headers(sid, **{"PV-At": "yesterday",
                                                   "Event-Date-Timestamp": "1796828400000000"}), "{}")
    assert event["at"] == datetime.fromtimestamp(1796828400, tz=timezone.utc)


def _channel(sid, name, **over):
    from pv import ids
    headers = {"Event-Name": name, "Unique-ID": ids.call_uuid_from_sid(sid),
               "variable_pv_origin": "rest", "variable_pv_call_sid": sid,
               "variable_pv_customer_id": "7", "Event-Date-Timestamp": "1796828400000000",
               "FreeSWITCH-Switchname": "fs-1"}
    headers.update(over)
    return headers


def test_derived_events_of_api_placed_calls():
    from pv import events, ids
    sid = new_sid()
    at = datetime.fromtimestamp(1796828400, tz=timezone.utc)
    got = events.derived_event(_channel(sid, "CHANNEL_CREATE"))
    assert got == {"event_id": ids.derived_event_id(sid, "call.initiated"), "call_sid": sid,
                   "customer_id": 7, "at": at, "type": "call.initiated", "detail": {"node": "fs-1"}}
    for name in ("CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA"):
        got = events.derived_event(_channel(sid, name))
        assert got["type"] == "call.ringing"
        assert got["event_id"] == ids.derived_event_id(sid, "call.ringing")   # both: one fact
    assert events.derived_event(_channel(sid, "CHANNEL_ANSWER"))["type"] == "call.answered"

    def completed(**over):
        return events.derived_event(_channel(sid, "CHANNEL_HANGUP_COMPLETE", **over))["detail"]

    assert completed(**{"Hangup-Cause": "NORMAL_CLEARING", "variable_billsec": "17",
                        "variable_sip_term_status": "200",
                        "variable_sip_hangup_disposition": "recv_bye"}) == {
        "status": "completed", "hangup_cause": "NORMAL_CLEARING", "sip_code": 200,
        "duration_seconds": 17, "billsec": 17, "ended_by": "callee"}
    assert completed(**{"Hangup-Cause": "NORMAL_CLEARING", "variable_billsec": "17",
                        "variable_sip_hangup_disposition": "send_bye"})["ended_by"] == "caller"
    busy = completed(**{"Hangup-Cause": "USER_BUSY", "variable_billsec": "0",
                        "variable_sip_invite_failure_status": "486"})
    assert (busy["status"], busy["sip_code"], busy["duration_seconds"]) == ("busy", 486, 0)
    assert completed(**{"Hangup-Cause": "NO_ANSWER"})["status"] == "no-answer"
    assert completed(**{"Hangup-Cause": "ORIGINATOR_CANCEL"})["status"] == "canceled"
    failed = completed(**{"Hangup-Cause": "NORMAL_TEMPORARY_FAILURE",
                          "variable_proto_specific_hangup_cause": "sip:503"})
    assert (failed["status"], failed["sip_code"], failed["ended_by"]) == ("failed", 503, "error")
    limit = completed(**{"Hangup-Cause": "ALLOTTED_TIMEOUT", "variable_billsec": "3600"})
    assert (limit["status"], limit["ended_by"]) == ("completed", "limit")

    # not an API-placed call, or not the leg the API created
    assert events.derived_event(_channel(sid, "CHANNEL_ANSWER", variable_pv_origin="")) is None
    assert events.derived_event(_channel(sid, "CHANNEL_ANSWER",
                                         **{"Unique-ID": ids.new_call_uuid()})) is None
    assert events.derived_event(_channel(sid, "CHANNEL_ANSWER", variable_pv_call_sid="CA1")) is None
    assert events.derived_event(_channel(sid, "CHANNEL_ANSWER", variable_pv_customer_id="x")) is None
    assert events.derived_event(_channel(sid, "DTMF")) is None


def test_esl_consumer_subscribes_and_hands_events_to_listeners():
    from services import esl_client
    from services.esl_client import ESLClient
    assert {"CHANNEL_CREATE", "CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA", "CHANNEL_ANSWER",
            "CHANNEL_HANGUP_COMPLETE", "BACKGROUND_JOB"} <= set(esl_client.SUBSCRIBED_EVENTS)
    assert esl_client.SUBSCRIBED_CUSTOM_SUBCLASSES == ("pv::event",)

    client = ESLClient(host="h", password="p")
    got = []
    client.add_listener(lambda headers, body: got.append((headers, body)))
    client.add_listener(lambda headers, body: 1 / 0)       # a bad listener is contained
    sid = new_sid()
    block = ("Event-Name: CUSTOM\nEvent-Subclass: pv%3A%3Aevent\n"
             f"PV-Event-Id: e-1\nPV-Call-Sid: {sid}\nPV-Customer-Id: 7\n"
             "PV-At: 2031-03-04T15%3A00%3A00.000Z\nPV-Type: verb\nContent-Length: 28\n\n"
             '{"index": 0, "name": "Say"}\n').encode()
    client._handle_event_block(block)
    client._handle_event_block(b"Event-Name: BACKGROUND_JOB\nJob-UUID: j\n\n+OK x\n")
    assert len(got) == 1
    headers, body = got[0]
    assert headers["Event-Subclass"] == "pv::event" and headers["PV-Call-Sid"] == sid
    assert body == '{"index": 0, "name": "Say"}'
    from pv import events
    assert events.engine_event(headers, body)["detail"] == {"index": 0, "name": "Say"}


def test_the_event_consumer_applies_what_freeswitch_sends(pg, callbacks):
    async def go():
        from pv import events
        cid = await mk_customer()
        sid = await queued_call(cid)
        task = asyncio.create_task(events.consume())
        await asyncio.sleep(0)
        try:
            over = {"variable_pv_customer_id": str(cid)}
            events.on_esl_event(_channel(sid, "CHANNEL_CREATE", **over), "")
            events.on_esl_event(_pv_headers(sid, **{"PV-Customer-Id": str(cid), "PV-Type": "nope"}), "{}")
            events.on_esl_event(_channel(sid, "CHANNEL_ANSWER", **over), "")
            events.on_esl_event(_pv_headers(sid, **{"PV-Customer-Id": str(cid)}),
                                '{"purpose": "voice", "status_code": 500, "signed": true}')
            # this worker's copy of an event another worker already applied
            events.on_esl_event(_channel(sid, "CHANNEL_ANSWER", **over), "")
            events.on_esl_event(_channel(sid, "CHANNEL_HANGUP_COMPLETE", **{
                **over, "Hangup-Cause": "NORMAL_CLEARING", "variable_billsec": "9",
                "variable_sip_hangup_disposition": "send_bye"}), "")
            for _ in range(200):
                if (await call_row(sid))["status"] == "completed":
                    break
                await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        row = await call_row(sid)
        assert row["status"] == "completed" and row["duration_seconds"] == 9 and row["node"] == "fs-1"
        timeline = await q("SELECT type, detail::text AS detail FROM pv_call_events "
                           "WHERE call_sid = $1 ORDER BY seq", sid)
        assert [e["type"] for e in timeline] == ["call.initiated", "call.answered", "fetch",
                                                 "call.completed"]
        assert '"ended_by": "caller"' in timeline[-1]["detail"]
        assert [c[1] for c in callbacks] == ["initiated", "answered", "completed"]
    pg.run(go())


def test_a_call_the_api_hung_up_is_ended_by_api(pg, callbacks, switch):
    async def go():
        from pv import calls, events
        cid = await mk_customer()
        sid = await queued_call(cid)
        await apply(ev(sid, cid, "call.answered"))
        await calls.hangup(await call_row(sid))
        event = events.derived_event(_channel(sid, "CHANNEL_HANGUP_COMPLETE", **{
            "variable_pv_customer_id": str(cid), "Hangup-Cause": "NORMAL_CLEARING",
            "variable_billsec": "3", "variable_sip_hangup_disposition": "send_bye"}))
        await events.handle(event)
        detail = (await q1("SELECT detail::text AS d FROM pv_call_events WHERE call_sid = $1 "
                           "AND type = 'call.completed'", sid))["d"]
        assert '"ended_by": "api"' in detail and (await call_row(sid))["status"] == "completed"
    pg.run(go())


# ---------------------------------------------------------------------------
# K4 — placing calls: the dispatcher
# ---------------------------------------------------------------------------

def test_the_originate_command_carries_ids_and_digits_and_no_url(switch):
    from pv import ids
    from services.esl_client import build_pv_originate
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    sid = ids.call_sid_from_uuid(uuid)
    args = dict(call_uuid=uuid, call_sid=sid, customer_id=7, caller_id_digits="6175550100",
                to_digits="6175550199", ring_timeout=30, traffic_grade="standard")
    command = build_pv_originate(**args)
    assert command == (
        "originate {origination_uuid=0f8fad5b-d9cb-469f-a165-70867728950e,pv_origin=rest,"
        f"pv_call_sid={sid},pv_customer_id=7,origination_caller_id_number=6175550100,"
        "originate_timeout=30,ignore_early_media=true,customer_id=7,product_type=api,"
        "direction=outbound,traffic_grade=standard,sip_h_X-Carrier=primary,rtp_timer_name=soft,"
        "jitterbuffer_msec=60:200}"
        "sofia/external/6175550199@10.0.0.5:5060 &lua(outbound_api.lua)")
    assert "http" not in command and command.count("{") == 1 and command.count("}") == 1
    # The carrier sees an ordinary SIP call: the only SIP header the originate
    # adds is X-Carrier, which the gateway removes before the call leaves.
    assert command.count("sip_h_") == 1 and "sip_h_X-Carrier=primary" in command
    assert "sip_ph_" not in command and "sip_rh_" not in command
    for field, value in (
        ("call_uuid", "abc def"), ("call_uuid", uuid.upper()), ("call_sid", new_sid()),
        ("call_sid", "CA1,x=1"), ("customer_id", "7,x=1"), ("customer_id", 0),
        ("caller_id_digits", "+16175550100"), ("caller_id_digits", "617555,x=1"),
        ("to_digits", "6175550199 &system(x)"), ("to_digits", "911"), ("to_digits", "+16175550199"),
        ("ring_timeout", "30,x=1"), ("ring_timeout", 0),
        ("traffic_grade", "standard,sip_h_X-Carrier=evil"),
    ):
        assert build_pv_originate(**{**args, field: value}) is None, (field, value)


def test_a_test_mode_originate_is_marked_for_the_test_tone_extension(switch, monkeypatch):
    """With TEST_MODE the call is a loopback leg into the `default` context.
    Only a leg marked outbound_api=true reaches the test tone; an unmarked one
    falls through to the softphone extension and is rejected."""
    from pv import ids
    from services.esl_client import build_pv_originate
    monkeypatch.setenv("TEST_MODE", "true")
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    command = build_pv_originate(
        call_uuid=uuid, call_sid=ids.call_sid_from_uuid(uuid), customer_id=7,
        caller_id_digits="6175550100", to_digits="6175550199", ring_timeout=30)
    assert command.endswith(
        ",outbound_api=true}loopback/6175550199/default &lua(outbound_api.lua)")
    assert "sofia/" not in command and command.count("{") == 1 and command.count("}") == 1


def test_dispatcher_places_a_queued_call_exactly_once(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher, ids
        cid = await mk_customer()
        sid = await queued_call(cid, from_number="+16175550100", to_number="+442071234567")
        assert await dispatcher.run_once() == 1
        assert await dispatcher.run_once() == 0
        assert await dispatcher.run_once() == 0
        commands = switch.originates()
        assert len(commands) == 1
        assert f"origination_uuid={ids.call_uuid_from_sid(sid)}," in commands[0]
        assert f"pv_call_sid={sid},pv_customer_id={cid}," in commands[0]
        assert "origination_caller_id_number=6175550100," in commands[0]
        assert "sofia/external/442071234567@10.0.0.5:5060 " in commands[0]
        assert "app.example.com" not in commands[0]
        row = await call_row(sid)
        # placing is not answering: the call moves when FreeSWITCH reports it
        assert row["status"] == "queued" and row["dispatched_at"] is not None
        await dispatcher.drain_watchers()
    fresh.run(go())


def test_many_workers_dispatching_at_once_place_each_call_once(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher, ids
        cid = await mk_customer()
        sids = [await queued_call(cid) for _ in range(12)]
        for _ in range(3):
            await asyncio.gather(*[dispatcher.run_once() for _ in range(4)])
        placed = [c.split("origination_uuid=")[1].split(",")[0] for c in switch.originates()]
        mine = [u for u in placed if u in {ids.call_uuid_from_sid(s) for s in sids}]
        assert sorted(mine) == sorted(ids.call_uuid_from_sid(s) for s in sids)
        assert len(mine) == len(set(mine)) == 12
        await dispatcher.drain_watchers()
    fresh.run(go())


def test_queued_calls_survive_a_restart(fresh, switch, callbacks):
    """The queue is the table. Nothing is in memory: a worker that starts
    after the request was answered finds the call and places it."""
    async def go():
        from pv import dispatcher
        cid = await mk_customer()
        switch.connected = False                       # FreeSWITCH away while the call is queued
        sid = await queued_call(cid)
        assert await dispatcher.run_once() == 0 and switch.originates() == []
        assert (await call_row(sid))["dispatched_at"] is None
        dispatcher._wake = None                        # the process restarts
        switch.connected = True
        assert await dispatcher.run_once() == 1 and len(switch.originates()) == 1
        await dispatcher.drain_watchers()
    fresh.run(go())


def test_a_call_that_could_not_be_handed_over_goes_back_or_fails(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher
        cid = await mk_customer()
        # nothing was written: back to the queue, placed on the next pass
        sid = await queued_call(cid)
        switch.submit = "not_sent"
        assert await dispatcher.run_once() == 0
        assert (await call_row(sid))["dispatched_at"] is None
        switch.submit = "accepted"
        assert await dispatcher.run_once() == 1

        # FreeSWITCH refused the command
        sid = await queued_call(cid)
        switch.submit = "rejected"
        assert await dispatcher.run_once() == 0
        row = await call_row(sid)
        assert (row["status"], row["failure_reason"]) == ("failed", "originate_rejected")

        # no reply: it may be running. It is NOT sent again by the queue.
        sid = await queued_call(cid)
        switch.submit = "unknown"
        before = len(switch.originates())
        assert await dispatcher.run_once() == 0 and await dispatcher.run_once() == 0
        assert len(switch.originates()) == before + 1
        row = await call_row(sid)
        assert row["status"] == "queued" and row["dispatched_at"] is not None

        # a stored value the command cannot carry
        sid = await queued_call(cid, to_number="+1617")
        switch.submit = "accepted"
        await dispatcher.run_once()
        row = await call_row(sid)
        assert (row["status"], row["failure_reason"]) == ("failed", "invalid_call")
        assert [c[1:] for c in callbacks if c[0] == sid] == [("completed", "failed")]
        await dispatcher.drain_watchers()
    fresh.run(go())


def test_a_call_not_placed_in_time_fails_instead_of_being_placed_late(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher
        cid = await mk_customer()
        switch.connected = False
        old = await queued_call(cid, age=dispatcher.MAX_QUEUE_SECONDS + 5)
        young = await queued_call(cid, age=5)
        await dispatcher.recover()
        row = await call_row(old)
        assert (row["status"], row["failure_reason"]) == ("failed", "switch_unavailable")
        assert row["ended_at"] is not None and row["duration_seconds"] == 0
        assert (await call_row(young))["status"] == "queued"
        # FreeSWITCH is back: the old call is never placed, not even by a worker
        # that read it before it was failed
        late = await queued_call(cid, age=dispatcher.MAX_QUEUE_SECONDS + 5)
        switch.connected = True
        assert await dispatcher.run_once() == 1        # only the young one
        assert all(late[2:] not in c.replace("-", "") for c in switch.originates())
        await dispatcher.drain_watchers()
    fresh.run(go())


async def _claimed(cid, seconds_ago, **cols):
    sid = await queued_call(cid, **cols)
    await ex("UPDATE pv_calls SET dispatched_at = NOW() - make_interval(secs => $2::int) "
             "WHERE call_sid = $1", sid, seconds_ago)
    return sid


def test_a_claimed_call_that_never_started_is_sent_again_once(fresh, switch, callbacks):
    """The worker died between the claim and the send. After the wait,
    FreeSWITCH is asked; it has no such channel and nothing was ever seen of
    the call, so it is sent — once."""
    async def go():
        from pv import dispatcher, ids
        cid = await mk_customer()
        fresh = await _claimed(cid, 2)
        stale = await _claimed(cid, dispatcher.RECHECK_AFTER_SECONDS + 5, age=20)
        switch.exists = False
        await asyncio.gather(*[dispatcher.recover() for _ in range(4)])   # four workers look
        await dispatcher.recover()
        uuid = ids.call_uuid_from_sid(stale)
        assert [c for c in switch.originates() if uuid in c] == [switch.originates()[0]]
        assert len(switch.originates()) == 1                # and the fresh claim was left alone
        assert f"uuid_exists {ids.call_uuid_from_sid(fresh)}" not in switch.commands
        assert (await call_row(stale))["status"] == "queued"
        await dispatcher.drain_watchers()
    fresh.run(go())


def test_a_claimed_call_is_never_sent_again_when_it_may_have_run(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher
        cid = await mk_customer()
        wait = dispatcher.RECHECK_AFTER_SECONDS + 5

        # FreeSWITCH has the channel: the call is live
        live = await _claimed(cid, wait, age=20)
        switch.exists = True
        await dispatcher.recover()
        assert (await call_row(live))["status"] == "initiated"

        # FreeSWITCH cannot be asked: nothing is decided
        unknown = await _claimed(cid, wait, age=20)
        switch.exists = None
        await dispatcher.recover()
        row = await call_row(unknown)
        assert row["status"] == "queued" and row["failure_reason"] is None

        # the engine was seen working on the call: it ran
        seen = await _claimed(cid, wait, age=20)
        await apply(ev(seen, cid, "fetch", {"purpose": "voice"}))
        # too old to be placed at all
        old = await _claimed(cid, wait, age=dispatcher.MAX_QUEUE_SECONDS + 30)
        switch.exists = False
        await ex("UPDATE pv_calls SET status = 'failed' WHERE call_sid = $1", unknown)
        await dispatcher.recover()
        for sid in (seen, old):
            row = await call_row(sid)
            assert (row["status"], row["failure_reason"]) == ("failed", "dispatch_lost"), sid
        assert switch.originates() == []
    fresh.run(go())


def test_the_originates_own_result_ends_a_call_that_never_connected(fresh, switch, callbacks, monkeypatch):
    async def go():
        from pv import dispatcher
        monkeypatch.setattr(dispatcher, "_JOB_RESULT_DELAY_SECONDS", 0)
        cid = await mk_customer()
        outcomes = {}
        for result, expected in (("-ERR USER_BUSY\n", ("busy", None, "USER_BUSY")),
                                 ("-ERR NO_ANSWER", ("no-answer", None, "NO_ANSWER")),
                                 ("-ERR GATEWAY_DOWN", ("failed", "originate_failed", "GATEWAY_DOWN")),
                                 ("+OK 0f8fad5b-d9cb-469f-a165-70867728950e", ("queued", None, None))):
            sid = await queued_call(cid)
            await dispatcher.run_once()
            switch.jobs[-1].set_result(result)
            outcomes[sid] = expected
        # the connection dropped before a result: nothing is concluded here
        lost = await queued_call(cid)
        await dispatcher.run_once()
        switch.jobs[-1].set_exception(ConnectionError("ESL disconnected"))
        outcomes[lost] = ("queued", None, None)
        await asyncio.gather(*dispatcher._watchers)
        for sid, expected in outcomes.items():
            row = await call_row(sid)
            assert (row["status"], row["failure_reason"], row["hangup_cause"]) == expected, sid

        # the channel's own hang-up, applied first, is what stays
        sid = await queued_call(cid)
        await dispatcher.run_once()
        await apply(ev(sid, cid, "call.completed", {"status": "no-answer", "hangup_cause": "NO_ANSWER",
                                                     "sip_code": 480}, fact="call.completed"))
        switch.jobs[-1].set_result("-ERR NO_ANSWER")
        await asyncio.gather(*dispatcher._watchers)
        assert (await call_row(sid))["sip_code"] == 480
    fresh.run(go())


def test_the_dispatcher_loop_places_a_call_when_kicked(fresh, switch, callbacks):
    async def go():
        from pv import dispatcher, worker
        dispatcher._wake = None
        cid = await mk_customer()
        task = asyncio.create_task(worker._run_dispatcher())
        await asyncio.sleep(0.05)
        try:
            sid = await queued_call(cid)
            dispatcher.kick()
            for _ in range(100):
                if any(sid[2:] in c.replace("-", "") for c in switch.originates()):
                    break
                await asyncio.sleep(0.01)
            assert any(sid[2:] in c.replace("-", "") for c in switch.originates())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await dispatcher.drain_watchers()
            dispatcher._wake = None
    fresh.run(go())


# ---------------------------------------------------------------------------
# K3 — the reconciler
# ---------------------------------------------------------------------------

def test_reconciler_closes_calls_that_never_reported_their_end(fresh, callbacks):
    async def go():
        from pv import dispatcher
        cid = await mk_customer()
        overdue = await queued_call(cid, max_duration=600)
        await apply(ev(overdue, cid, "call.answered", at=datetime.now(timezone.utc) - timedelta(seconds=950)))
        await ex("UPDATE pv_calls SET started_at = NOW() - INTERVAL '950 seconds' WHERE call_sid = $1",
                 overdue)
        within = await queued_call(cid, max_duration=600)
        await ex("UPDATE pv_calls SET started_at = NOW() - INTERVAL '850 seconds', "
                 "status = 'in-progress' WHERE call_sid = $1", within)
        never_started = await queued_call(cid, max_duration=60, age=400)
        await ex("UPDATE pv_calls SET dispatched_at = NOW() WHERE call_sid = $1", never_started)
        finished = await queued_call(cid, max_duration=60, age=4000)
        await apply(ev(finished, cid, "call.completed", {"status": "busy"}))
        no_limit = new_sid()
        await apply(ev(no_limit, cid, "call.initiated", INBOUND,
                       at=datetime.now(timezone.utc) - timedelta(seconds=14400 + 200)))

        assert await dispatcher.reconcile() >= 2
        for sid in (overdue, never_started):
            row = await call_row(sid)
            assert (row["status"], row["failure_reason"]) == ("failed", "unknown"), sid
            assert row["ended_at"] is not None
        assert (await call_row(overdue))["duration_seconds"] >= 940
        assert (await call_row(within))["status"] == "in-progress"
        assert (await call_row(finished))["status"] == "busy"
        # a call with no limit of its own gets the platform's 4 hours + 5 minutes
        assert (await call_row(no_limit))["status"] == "initiated"
        await ex("UPDATE pv_calls SET started_at = started_at - INTERVAL '200 seconds' "
                 "WHERE call_sid = $1", no_limit)
        await dispatcher.reconcile()
        assert (await call_row(no_limit))["status"] == "failed"
        assert await dispatcher.reconcile() == 0          # nothing left, nothing changes
        assert (overdue, "completed", "failed") in callbacks
    fresh.run(go())


# ---------------------------------------------------------------------------
# K4 — commands to a live call
# ---------------------------------------------------------------------------

async def _live_call(cid, direction, status):
    """An inbound or API-placed call in the given state."""
    if direction == "inbound":
        sid = new_sid()
        await apply(ev(sid, cid, "call.initiated", INBOUND))
    else:
        sid = await queued_call(cid)
        await ex("UPDATE pv_calls SET dispatched_at = NOW() WHERE call_sid = $1", sid)
        await apply(ev(sid, cid, "call.initiated"))
    if status in ("ringing", "in-progress"):
        await apply(ev(sid, cid, "call.ringing"))
    if status == "in-progress":
        await apply(ev(sid, cid, "call.answered"))
    return sid


def _code(excinfo):
    return excinfo.value.code


@pytest.mark.parametrize("direction", ["inbound", "outbound-api"])
def test_hangup_kills_the_channel(pg, switch, callbacks, direction):
    async def go():
        from pv import calls, ids
        from pv.errors import PVError
        cid = await mk_customer()
        ringing = await _live_call(cid, direction, "ringing")
        talking = await _live_call(cid, direction, "in-progress")
        await calls.hangup(await call_row(ringing))
        await calls.hangup(await call_row(talking))
        assert switch.commands == [
            f"uuid_kill {ids.call_uuid_from_sid(ringing)} ORIGINATOR_CANCEL",
            f"uuid_kill {ids.call_uuid_from_sid(talking)} NORMAL_CLEARING"]
        # the call ends when FreeSWITCH says so, not when the API asked
        assert (await call_row(talking))["status"] == "in-progress"
        timeline = await q("SELECT type, detail::text AS d FROM pv_call_events WHERE call_sid = $1 "
                           "AND type = 'command'", talking)
        assert len(timeline) == 1 and '"action": "hangup"' in timeline[0]["d"]

        switch.control = None
        with pytest.raises(PVError) as e:
            await calls.hangup(await call_row(talking))
        assert _code(e) == "switch_unavailable"
        switch.control = False                          # no such channel any more
        with pytest.raises(PVError) as e:
            await calls.hangup(await call_row(talking))
        assert _code(e) == "call_not_active"

        await apply(ev(talking, cid, "call.completed", {"status": "completed"}))
        switch.control, before = True, len(switch.commands)
        with pytest.raises(PVError) as e:
            await calls.hangup(await call_row(talking))
        assert _code(e) == "call_not_active" and len(switch.commands) == before
    pg.run(go())


def test_hangup_of_a_call_still_in_the_queue_cancels_it_without_placing_it(fresh, switch, callbacks):
    async def go():
        from pv import calls, dispatcher
        cid = await mk_customer()
        sid = await queued_call(cid)
        await calls.hangup(await call_row(sid))
        row = await call_row(sid)
        assert row["status"] == "canceled" and row["ended_at"] is not None
        assert switch.commands == []
        assert await dispatcher.run_once() == 0 and switch.originates() == []
        assert (sid, "completed", "canceled") in callbacks
    fresh.run(go())


@pytest.mark.parametrize("direction", ["inbound", "outbound-api"])
def test_redirect_stores_the_command_and_sends_the_call_back_into_the_engine(pg, switch, callbacks,
                                                                           direction):
    async def go():
        from pv import calls, ids
        from pv.errors import PVError
        cid = await mk_customer()
        sid = await _live_call(cid, direction, "in-progress")
        uuid = ids.call_uuid_from_sid(sid)
        await calls.redirect(await call_row(sid), False, "https://app.example.com/next?a=1", "GET")
        assert switch.commands == [f"uuid_transfer {uuid} pv_reenter XML pv_control"]
        waiting = await q("SELECT command, args::text AS args FROM pv_fs_command "
                          "WHERE call_uuid = $1::uuid", uuid)
        assert len(waiting) == 1 and waiting[0]["command"] == "redirect"
        import json
        assert json.loads(waiting[0]["args"]) == {"url": "https://app.example.com/next?a=1",
                                                   "method": "GET"}
        taken = await q1("SELECT command FROM pv_take_command($1::uuid)", uuid)
        assert taken["command"] == "redirect"

        # not delivered: the command must not wait for some later re-entry
        for answer, code in ((False, "call_not_active"), (None, "switch_unavailable")):
            switch.control = answer
            with pytest.raises(PVError) as e:
                await calls.redirect(await call_row(sid), False, "https://app.example.com/x", "POST")
            assert _code(e) == code
            assert await q("SELECT 1 FROM pv_fs_command WHERE call_uuid = $1::uuid", uuid) == []
        switch.control = True

        # the URL is checked before anything is stored or sent
        before = len(switch.commands)
        for bad in ("http://127.0.0.1:8088/ivr/webhook/1", "https://10.0.0.8/x", "ftp://a.example.com/",
                    "https://app.example.com/x,y=1", "https://app.example.com/${x}", ""):
            with pytest.raises(PVError) as e:
                await calls.redirect(await call_row(sid), False, bad, "POST")
            assert _code(e) == "invalid_url", bad
        assert len(switch.commands) == before
        assert await q("SELECT 1 FROM pv_call_commands WHERE call_sid = $1 AND taken_at IS NULL",
                       sid) == []

        # only a call in progress can be redirected or sent digits
        ringing = await _live_call(cid, direction, "ringing")
        for action in (calls.redirect(await call_row(ringing), False, "https://app.example.com/n", "POST"),
                       calls.send_digits(await call_row(ringing), "1")):
            with pytest.raises(PVError) as e:
                await action
            assert _code(e) == "call_not_in_progress"
        await apply(ev(sid, cid, "call.completed", {"status": "completed"}))
        with pytest.raises(PVError) as e:
            await calls.redirect(await call_row(sid), False, "https://app.example.com/n", "POST")
        assert _code(e) == "call_not_active"
    pg.run(go())


@pytest.mark.parametrize("direction", ["inbound", "outbound-api"])
def test_send_digits(pg, switch, callbacks, direction):
    async def go():
        from pv import calls, ids
        from pv.errors import PVError
        cid = await mk_customer()
        sid = await _live_call(cid, direction, "in-progress")
        await calls.send_digits(await call_row(sid), "12#*A")
        assert switch.commands == [f"uuid_send_dtmf {ids.call_uuid_from_sid(sid)} 12#*A"]
        switch.control = None
        with pytest.raises(PVError) as e:
            await calls.send_digits(await call_row(sid), "1")
        assert _code(e) == "switch_unavailable"
    pg.run(go())


def test_live_call_commands_refuse_arguments_that_are_not_single_tokens(monkeypatch):
    from services import esl_client as e

    class Recorder:
        connected = True
        commands = []

        async def api(self, command):
            self.commands.append(command)
            return "+OK"
    fake = Recorder()
    monkeypatch.setattr(e, "get_esl_client", lambda: fake)
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    run = asyncio.run
    assert run(e.kill_channel(uuid + " extra")) is False
    assert run(e.kill_channel(uuid, "NORMAL_CLEARING x")) is False
    assert run(e.reenter_call(uuid + "\nuuid_kill x")) is False
    assert run(e.send_digits(uuid, "12 34")) is False
    assert run(e.channel_exists("a b")) is False
    assert fake.commands == []
    assert run(e.kill_channel(uuid, "ORIGINATOR_CANCEL")) is True
    assert run(e.reenter_call(uuid)) is True
    assert run(e.send_digits(uuid, "1#")) is True
    assert fake.commands == [f"uuid_kill {uuid} ORIGINATOR_CANCEL",
                             f"uuid_transfer {uuid} pv_reenter XML pv_control",
                             f"uuid_send_dtmf {uuid} 1#"]


def test_bgapi_submit_tells_apart_what_a_dispatcher_must_know():
    """Not connected: nothing was written. Accepted: the job future resolves
    with the result. A lost reply: unknown."""
    from services import esl_client as e
    from services.esl_client import ESLClient

    async def go():
        client = ESLClient(host="h", password="p")
        assert await client.bgapi_submit("originate x") == (e.SUBMIT_NOT_SENT, None)
        assert await client.bgapi_submit("originate x\napi evil") == (e.SUBMIT_NOT_SENT, None)

        class Writer:
            def __init__(self):
                self.data = b""

            def write(self, data):
                self.data += data

            async def drain(self):
                return None
        client._connected, client._writer = True, Writer()

        async def reply(text):
            while not client._pending:
                await asyncio.sleep(0)
            client._resolve_command({"Content-Type": "command/reply", "Reply-Text": text}, b"")

        submit = asyncio.create_task(client.bgapi_submit("originate {a=b}sofia/external/1@h &park()"))
        await reply("+OK Job-UUID: x")
        outcome, job = await submit
        assert outcome == e.SUBMIT_ACCEPTED and not job.done()
        sent = client._writer.data.decode()
        assert sent.startswith("bgapi originate {a=b}sofia/external/1@h &park()\nJob-UUID: ")
        job_uuid = sent.split("Job-UUID: ")[1].strip()
        client._handle_event_block(
            f"Event-Name: BACKGROUND_JOB\nJob-UUID: {job_uuid}\nContent-Length: 15\n\n-ERR USER_BUSY\n".encode())
        assert await job == "-ERR USER_BUSY" and client._jobs == {}

        submit = asyncio.create_task(client.bgapi_submit("originate y"))
        await reply("-ERR command not found")
        assert await submit == (e.SUBMIT_REJECTED, None)

        e_timeout = e._COMMAND_TIMEOUT
        e._COMMAND_TIMEOUT = 0.01
        try:
            assert await client.bgapi_submit("originate z") == (e.SUBMIT_UNKNOWN, None)
        finally:
            e._COMMAND_TIMEOUT = e_timeout
        assert client._jobs == {}
    asyncio.run(go())
