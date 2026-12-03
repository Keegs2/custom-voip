"""Build-a-Bot — tests against a REAL database built from init/
(docs/BUILD_A_BOT_CONTRACT.md).

The API's real routers and SQL run against a throwaway PostgreSQL built from
docker/postgres/init/*.sql (tests/pg_harness.py). FreeSWITCH, SMTP and the
customers' webhook servers are fakes. They SKIP when no PostgreSQL binaries
are available (set TEST_PG_BIN).

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_bots_db.py -q
"""
import datetime as dt
import itertools
import json
import uuid

import pytest

import api_harness as h
import bab_fixtures as fx
from api_harness import INGEST_SECRET, admin_headers, bearer

_seq = itertools.count(1)
FS = {"X-Ingest-Secret": INGEST_SECRET}


@pytest.fixture()
def bots_on(pg, monkeypatch):
    """The database, with Build-a-Bot switched on and email off."""
    from services.bots import engine
    monkeypatch.setenv("BOTS_ENABLED", "true")
    for name in ("SMTP_HOST", "SMTP_FROM", "SMTP_USERNAME", "BOTS_COLLECTIONS_EMAIL_TO",
                 "BOTS_OUTBOUND_CONCURRENCY", "BOTS_TRANSCRIPT_RETENTION_DAYS"):
        monkeypatch.delenv(name, raising=False)
    engine.clear_cache()
    return pg


def did() -> str:
    return f"+1508555{next(_seq):04d}"


async def q(sql, *args):
    from db import database as db
    return await db.fetch_all(sql, *args)


async def q1(sql, *args):
    from db import database as db
    return await db.fetch_one(sql, *args)


async def ex(sql, *args):
    from db import database as db
    return await db.execute(sql, *args)


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


async def mk_customer(bots=True, **cols) -> int:
    row = await q1(
        "INSERT INTO customers (name, account_type, status, bots_enabled, international_calling_enabled) "
        "VALUES ($1, 'hybrid', 'active', $2, $3) RETURNING id",
        f"BAB customer {next(_seq)}", bots, cols.get("international", False))
    await ex("UPDATE customers SET webhook_signing_secret = 'bab-test-signing-secret' WHERE id = $1",
             row["id"])
    return row["id"]


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    return (await q1("INSERT INTO users (email, password_hash, customer_id, role, name) "
                     "VALUES ($1, 'x', $2, $3, $4) RETURNING id",
                     f"bab{n}@test.example", customer_id, role, f"BAB User {n}"))["id"]


async def mk_extensions(customer_id, *exts):
    for e in exts or fx.EXTENSIONS:
        await ex("INSERT INTO extensions (extension, customer_id, status) VALUES ($1, $2, 'active')",
                 e, customer_id)


async def mk_number(customer_id, status="assigned", number=None) -> str:
    number = number or did()
    await ex("INSERT INTO did_inventory (did, customer_id, status, product_type, city, state) "
             "VALUES ($1, $2, $3, 'bot', 'SALEM', 'MA')", number, customer_id, status)
    return number


async def tenant(bots=True, role="user"):
    """A customer with extensions 101-103 and one user; returns (cid, headers)."""
    cid = await mk_customer(bots)
    await mk_extensions(cid)
    uid = await mk_user(cid, role)
    return cid, bearer(uid, role, cid)


async def mk_bot(headers, mold="receptionist", answers=None, name="Front desk"):
    mode = "developer" if mold == "custom" else "guided"
    r = await call("POST", "/v1/bots", headers=headers, json={"name": name, "mold": mold, "mode": mode})
    assert r.status_code == 201, r.text
    bot = r.json()
    body = ({"developer": fx.DEVELOPER} if mold == "custom"
            else {"answers": answers if answers is not None else fx.ANSWERS[mold]})
    r = await call("PUT", f"/v1/bots/{bot['id']}", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def result(bot, **over):
    body = {"call_uuid": str(uuid.uuid4()), "bot_id": bot["id"], "bot_version": 1,
            "customer_id": bot["customer_id"], "direction": "inbound", "test": False,
            "outbound_call_id": None, "caller": "+16175550111", "called": "+16175550100",
            "started_at": "2026-12-03T15:04:05Z", "ended_at": "2026-12-03T15:05:28Z",
            "talk_seconds": 83, "segments": 1, "outcome": "collected",
            "routed_to": None, "route_result": None, "caller_mood": "neutral",
            "collections": [{"collect_id": "message",
                             "fields": {"caller_name": "Dana", "callback_number": "16175550111",
                                        "message": "Call me"}}],
            "transcript": [{"at_ms": 1200, "speaker": "caller", "text": "Hello"},
                           {"at_ms": 2400, "speaker": "bot", "text": "Hi, how can I help?"}],
            "model": "gemini-live-2.5-flash-native-audio", "error": None}
    body.update(over)
    return body


async def post_result(body):
    return await call("POST", "/v1/bots/fs/conversations", headers=FS, json=body)


# ===========================================================================
# Item 1 — schema
# ===========================================================================
def test_schema_objects_exist(pg):
    async def go():
        tables = {r["tablename"] for r in await q(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        assert {"bots", "bot_versions", "bot_numbers", "bot_conversations", "bot_transcripts",
                "bot_collections", "bot_outbox", "bot_do_not_call", "bot_jobs",
                "bot_outbound_calls", "bot_usage_daily", "ai_agents"} <= tables
        cols = {r["column_name"] for r in await q(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'customers'")}
        assert "bots_enabled" in cols
        idx = {r["indexname"] for r in await q("SELECT indexname FROM pg_indexes")}
        assert {"uq_bot_numbers_did", "uq_bot_numbers_bot", "uq_bot_conversations_call_uuid"} <= idx
        # 'bot' is an inventory product type now, the old ones still are
        await ex("INSERT INTO did_inventory (did, status, product_type) VALUES ($1, 'available', 'bot')",
                 did())
        await ex("INSERT INTO did_inventory (did, status, product_type) VALUES ($1, 'available', 'voicemail')",
                 did())
    pg.run(go())


def test_api_role_can_use_every_new_table_and_sequence(pg):
    async def go():
        for table in ("bots", "bot_versions", "bot_numbers", "bot_conversations", "bot_transcripts",
                      "bot_collections", "bot_outbox", "bot_do_not_call", "bot_jobs",
                      "bot_outbound_calls", "bot_usage_daily"):
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert (await q1("SELECT has_table_privilege('api', $1, $2) AS ok", table, priv))["ok"], (table, priv)
        seqs = [r["sequencename"] for r in await q(
            "SELECT sequencename FROM pg_sequences WHERE sequencename LIKE 'bot%'")]
        assert len(seqs) >= 9
        for seq in seqs:
            assert (await q1("SELECT has_sequence_privilege('api', $1, 'USAGE') AS ok", seq))["ok"], seq
    pg.run(go())


VIEW_COLUMNS = {
    "bab_fs_number": ["did", "bot_id", "customer_id", "status", "customer_active", "bots_enabled"],
    "bab_fs_bot": ["bot_id", "customer_id", "customer_active", "bots_enabled", "status",
                   "published_version", "published_plan", "draft_plan", "draft_ok"],
    "bab_fs_outbound_call": ["id", "bot_id", "customer_id", "job_id", "destination", "caller_id",
                             "status", "contact"],
}


def test_views_as_the_freeswitch_role(pg):
    """FreeSWITCH reads the three views (exact columns) and nothing else new."""
    async def go():
        from db import database as db
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE freeswitch")
                for view, cols in VIEW_COLUMNS.items():
                    stmt = await conn.prepare(f"SELECT {', '.join(cols)} FROM {view} LIMIT 1")
                    assert [a.name for a in stmt.get_attributes()] == cols
                    actual = [r["column_name"] for r in await conn.fetch(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = $1 ORDER BY ordinal_position", view)]
                    assert actual == cols, view
        for table in ("bots", "bot_versions", "bot_numbers", "bot_conversations",
                      "bot_transcripts", "bot_collections", "bot_jobs", "bot_outbound_calls",
                      "bot_outbox", "bot_do_not_call", "bot_usage_daily"):
            assert not (await q1("SELECT has_table_privilege('freeswitch', $1, 'SELECT') AS ok",
                                 table))["ok"], table
        for view in VIEW_COLUMNS:
            assert (await q1("SELECT has_table_privilege('freeswitch', $1, 'SELECT') AS ok",
                             view))["ok"]
            assert not (await q1("SELECT has_table_privilege('freeswitch', $1, 'INSERT') AS ok",
                                 view))["ok"]
    pg.run(go())


def test_versions_are_immutable(bots_on):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H)
        assert (await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)).status_code == 200
        with pytest.raises(Exception, match="immutable"):
            await ex("UPDATE bot_versions SET plan = '{}'::jsonb WHERE bot_id = $1", bot["id"])
    bots_on.run(go())


# ===========================================================================
# Item 3 — REST: the bot lifecycle
# ===========================================================================
def test_create_defaults_save_validate_publish(bots_on):
    async def go():
        cid, H = await tenant()
        r = await call("POST", "/v1/bots", headers=H,
                       json={"name": "Front desk", "mold": "receptionist", "mode": "guided"})
        assert r.status_code == 201
        bot = r.json()
        assert set(bot) == {"id", "customer_id", "name", "mold", "mode", "status", "voice",
                            "language", "answers", "developer", "number", "published_version",
                            "has_unpublished_changes", "include_transcript", "created_at",
                            "updated_at"}
        assert bot["customer_id"] == cid and bot["status"] == "draft" and bot["voice"] == "Kore"
        assert bot["answers"]["take_messages"] is True and bot["answers"]["routes"] == []
        assert bot["number"] is None and bot["published_version"] is None
        assert bot["has_unpublished_changes"] is True and bot["developer"] is None
        bid = bot["id"]

        fsrow = await q1("SELECT draft_ok, draft_plan FROM bab_fs_bot WHERE bot_id = $1", bid)
        assert fsrow["draft_ok"] is False and fsrow["draft_plan"] is None

        v = (await call("POST", f"/v1/bots/{bid}/validate", headers=H)).json()
        assert v["ok"] is False
        assert {"answers.business_name", "answers.routes"} <= {i["field"] for i in v["issues"]}
        assert all(set(i) == {"field", "code", "message"} for i in v["issues"])

        r = await call("POST", f"/v1/bots/{bid}/publish", headers=H)
        assert r.status_code == 422 and r.json()["detail"] == "validation_failed"
        assert r.json()["issues"]

        # partial autosave keeps every other answer (defaults included)
        r = await call("PUT", f"/v1/bots/{bid}", headers=H,
                       json={"answers": {"business_name": "Acme Plumbing"}})
        assert r.status_code == 200
        assert r.json()["answers"]["business_name"] == "Acme Plumbing"
        assert r.json()["answers"]["message_fields"]

        # a save-blocking issue: refused, nothing stored
        r = await call("PUT", f"/v1/bots/{bid}", headers=H,
                       json={"answers": dict(fx.ANSWERS["receptionist"], facts="Costs $20")})
        assert r.status_code == 422 and r.json()["detail"] == "validation_failed"
        assert r.json()["issues"][0] == {"field": "answers.facts", "code": "invalid_characters",
                                         "message": r.json()["issues"][0]["message"]}
        assert (await call("GET", f"/v1/bots/{bid}", headers=H)).json()["answers"]["facts"] is None
        r = await call("PUT", f"/v1/bots/{bid}", headers=H, json={"name": "  "})
        assert r.status_code == 422
        r = await call("PUT", f"/v1/bots/{bid}", headers=H, json={"mold": "faq"})
        assert r.status_code == 422          # not a writable field

        r = await call("PUT", f"/v1/bots/{bid}", headers=H,
                       json={"answers": fx.ANSWERS["receptionist"], "voice": "Puck"})
        assert r.status_code == 200 and r.json()["voice"] == "Puck"
        fsrow = await q1("SELECT draft_ok, draft_plan FROM bab_fs_bot WHERE bot_id = $1", bid)
        plan = json.loads(fsrow["draft_plan"])
        assert fsrow["draft_ok"] is True and plan["version"] == 0 and plan["bot_id"] == bid
        assert plan["voice"] == "Puck" and plan["customer_id"] == cid

        r = await call("POST", f"/v1/bots/{bid}/publish", headers=H)
        assert r.status_code == 200
        assert r.json()["status"] == "draft" and r.json()["published_version"] == 1
        assert r.json()["has_unpublished_changes"] is False
        number = await mk_number(cid)
        r = await call("PUT", f"/v1/bots/{bid}/number", headers=H, json={"did": number})
        assert r.status_code == 200 and r.json()["number"] == number
        r = await call("POST", f"/v1/bots/{bid}/publish", headers=H)
        assert r.json()["status"] == "live" and r.json()["published_version"] == 1  # nothing changed
        fsrow = await q1("SELECT * FROM bab_fs_bot WHERE bot_id = $1", bid)
        assert fsrow["published_version"] == 1
        assert json.loads(fsrow["published_plan"])["version"] == 1
        n = await q1("SELECT * FROM bab_fs_number WHERE did = $1", number)
        assert (n["bot_id"], n["status"], n["customer_active"], n["bots_enabled"]) == (bid, "live", True, True)

        await call("PUT", f"/v1/bots/{bid}", headers=H, json={"voice": "Kore"})
        r = await call("GET", f"/v1/bots/{bid}", headers=H)
        assert r.json()["has_unpublished_changes"] is True
        r = await call("POST", f"/v1/bots/{bid}/publish", headers=H)
        assert r.json()["published_version"] == 2
        versions = (await call("GET", f"/v1/bots/{bid}/versions", headers=H)).json()
        assert [v["version"] for v in versions] == [2, 1]
        assert set(versions[0]) == {"version", "published_at", "published_by"}
        assert versions[0]["published_by"].startswith("BAB User")

        assert (await call("GET", f"/v1/bots/{bid}/test", headers=H)).json() == \
            {"dial": f"*268{bid}", "requires_softphone": True}

        r = await call("POST", f"/v1/bots/{bid}/pause", headers=H)
        assert r.json()["status"] == "paused"
        assert (await q1("SELECT status FROM bab_fs_number WHERE did = $1", number))["status"] == "paused"
        assert (await call("POST", f"/v1/bots/{bid}/pause", headers=H)).status_code == 409
        r = await call("POST", f"/v1/bots/{bid}/resume", headers=H)
        assert r.json()["status"] == "live"

        listed = (await call("GET", "/v1/bots", headers=H)).json()
        assert [b["id"] for b in listed] == [bid]
        assert "answers" not in listed[0] and "developer" not in listed[0]
        assert listed[0]["last_7_days"] == {"conversations": 0, "talk_seconds": 0}

        r = await call("DELETE", f"/v1/bots/{bid}", headers=H)
        assert r.status_code == 204
        assert (await call("GET", f"/v1/bots/{bid}", headers=H)).status_code == 404
        assert await q1("SELECT 1 FROM bot_numbers WHERE did = $1", number) is None
        assert await q1("SELECT 1 FROM bab_fs_bot WHERE bot_id = $1", bid) is None
        assert (await call("GET", "/v1/bots", headers=H)).json() == []
    bots_on.run(go())


def test_developer_bot_and_admin_customer_id(bots_on):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H, "custom")
        assert bot["mode"] == "developer" and bot["mold"] == "custom" and bot["answers"] == {}
        assert (await call("POST", f"/v1/bots/{bot['id']}/validate", headers=H)).json() == \
            {"ok": True, "issues": []}
        # admins must name the customer, and may act on any
        r = await call("POST", "/v1/bots", headers=admin_headers(),
                       json={"name": "X", "mold": "faq", "mode": "guided"})
        assert r.status_code == 422
        r = await call("POST", "/v1/bots", headers=admin_headers(),
                       json={"customer_id": cid, "name": "Admin made", "mold": "faq"})
        assert r.status_code == 201 and r.json()["customer_id"] == cid and r.json()["mode"] == "guided"
        r = await call("GET", f"/v1/bots?customer_id={cid}", headers=admin_headers())
        assert len(r.json()) == 2
        # a tenant cannot create for another customer: its own customer is used
        other, _ = await tenant()
        r = await call("POST", "/v1/bots", headers=H,
                       json={"customer_id": other, "name": "Mine", "mold": "faq", "mode": "guided"})
        assert r.json()["customer_id"] == cid
        # mold / mode mismatches
        for body in ({"name": "x", "mold": "custom", "mode": "guided"},
                     {"name": "x", "mold": "faq", "mode": "developer"},
                     {"name": "x", "mold": "nope", "mode": "guided"},
                     {"name": "", "mold": "faq", "mode": "guided"}):
            assert (await call("POST", "/v1/bots", headers=H, json=body)).status_code == 422, body
    bots_on.run(go())


# ===========================================================================
# Tenant isolation on every route
# ===========================================================================
def test_tenant_isolation_on_every_route(bots_on):
    async def go():
        a, HA = await tenant()
        b, HB = await tenant()
        bot = await mk_bot(HA, "operations_worker", name="A's caller")
        bid = bot["id"]
        await call("POST", f"/v1/bots/{bid}/publish", headers=HA)
        caller_id = await mk_number(a)
        r = await call("POST", f"/v1/bots/{bid}/jobs", headers=HA, json={
            "name": "J", "purpose": "Confirm.", "caller_id": caller_id,
            "contacts": [{"name": "Dana", "number": "+16175550111"}],
            "window": {"time_zone": "UTC", "start": "00:00", "end": "24:00", "days": [1, 2, 3, 4, 5, 6, 7]},
            "max_attempts": 1, "retry_minutes": 30, "leave_voicemail": False})
        assert r.status_code == 201, r.text
        job_id = r.json()["id"]
        res = result(bot, direction="outbound", outcome="do_not_call", called="+16175550111",
                     bot_version=1)
        conv_id = (await post_result(res)).json()["conversation_id"]
        dnc_id = (await q1("SELECT id FROM bot_do_not_call WHERE customer_id = $1", a))["id"]

        for method, path in [
            ("GET", f"/v1/bots/{bid}"), ("PUT", f"/v1/bots/{bid}"), ("DELETE", f"/v1/bots/{bid}"),
            ("POST", f"/v1/bots/{bid}/validate"), ("POST", f"/v1/bots/{bid}/publish"),
            ("POST", f"/v1/bots/{bid}/pause"), ("POST", f"/v1/bots/{bid}/resume"),
            ("GET", f"/v1/bots/{bid}/versions"), ("PUT", f"/v1/bots/{bid}/number"),
            ("GET", f"/v1/bots/{bid}/test"), ("GET", f"/v1/bots/{bid}/conversations"),
            ("GET", f"/v1/bots/conversations/{conv_id}"), ("POST", f"/v1/bots/{bid}/jobs"),
            ("GET", f"/v1/bots/{bid}/jobs"), ("GET", f"/v1/bots/jobs/{job_id}"),
            ("POST", f"/v1/bots/jobs/{job_id}/cancel"), ("DELETE", f"/v1/bots/do-not-call/{dnc_id}"),
        ]:
            body = {"did": None} if path.endswith("/number") else {}
            r = await call(method, path, headers=HB, json=body)
            assert r.status_code == 404, (method, path, r.status_code, r.text)

        # lists: B sees nothing of A's, even when it asks for A's customer id
        for path in ("/v1/bots", "/v1/bots/collections", "/v1/bots/do-not-call"):
            for suffix in ("", f"?customer_id={a}"):
                r = (await call("GET", path + suffix, headers=HB)).json()
                items = r if isinstance(r, list) else r["items"]
                assert items == [], (path, suffix)
        usage = (await call("GET", f"/v1/bots/usage?customer_id={a}&from=2026-12-03&to=2026-12-03",
                            headers=HB)).json()
        assert usage["totals"] == {"conversations": 0, "talk_seconds": 0, "outbound_calls": 0}
        r = await call("GET", f"/v1/bots/numbers/available?customer_id={a}", headers=HB)
        assert caller_id not in [n["did"] for n in r.json()]

        # A still sees everything; an admin sees it too
        assert (await call("GET", f"/v1/bots/{bid}", headers=HA)).status_code == 200
        assert (await call("GET", f"/v1/bots/conversations/{conv_id}", headers=admin_headers())).status_code == 200
        assert (await call("GET", "/v1/bots/do-not-call", headers=HA)).json()["total"] == 1
    bots_on.run(go())


def test_product_gate_kill_switch_and_readonly(bots_on, monkeypatch):
    async def go():
        plain, HP = await tenant(bots=False)
        r = await call("GET", "/v1/bots", headers=HP)
        assert r.status_code == 403 and r.json() == {"detail": "product_not_enabled"}
        st = (await call("GET", "/v1/bots/status", headers=HP)).json()
        assert st["entitled"] is False and st["product_enabled"] is True and st["can_write"] is False
        # an admin flips the entitlement with PUT /customers/{id}; it shows on the user payload
        r = await call("PUT", f"/v1/customers/{plain}", headers=admin_headers(), json={"bots_enabled": True})
        assert r.status_code == 200 and r.json()["bots_enabled"] is True
        from auth import dependencies
        dependencies.clear_entitlement_cache()
        assert (await call("GET", "/v1/bots", headers=HP)).status_code == 200
        me = await call("GET", "/v1/auth/me", headers=HP)
        assert me.status_code == 200 and me.json()["bots_enabled"] is True
        # tenants cannot set the entitlement themselves
        r = await call("PUT", f"/v1/customers/{plain}", headers=HP, json={"bots_enabled": False})
        assert r.status_code == 403
        # readonly reads, never writes
        cid, H = await tenant()
        bot = await mk_bot(H)
        ro = bearer(await mk_user(cid, "readonly"), "readonly", cid)
        assert (await call("GET", f"/v1/bots/{bot['id']}", headers=ro)).status_code == 200
        for method, path in (("PUT", f"/v1/bots/{bot['id']}"), ("POST", f"/v1/bots/{bot['id']}/publish"),
                             ("DELETE", f"/v1/bots/{bot['id']}"), ("POST", "/v1/bots")):
            assert (await call(method, path, headers=ro, json={})).status_code == 403
        # kill switch: everything but status disappears
        monkeypatch.setenv("BOTS_ENABLED", "false")
        assert (await call("GET", f"/v1/bots/{bot['id']}", headers=H)).status_code == 404
        assert (await call("GET", "/v1/bots/status", headers=H)).json()["product_enabled"] is False
    bots_on.run(go())


def test_user_payload_carries_bots_enabled(bots_on):
    async def go():
        cid = await mk_customer(bots=True)
        uid = await mk_user(cid)
        me = (await call("GET", "/v1/auth/me", headers=bearer(uid, "user", cid))).json()
        assert me["bots_enabled"] is True
        off = await mk_customer(bots=False)
        uid2 = await mk_user(off)
        assert (await call("GET", "/v1/auth/me", headers=bearer(uid2, "user", off))).json()["bots_enabled"] is False
        r = await call("GET", f"/v1/customers/{cid}", headers=admin_headers())
        assert r.json()["bots_enabled"] is True
        src = (h.API_SRC / "routers" / "auth.py").read_text()
        login = src[src.index("async def login"):src.index("async def get_me")]
        assert '"bots_enabled": bool(user.get("bots_enabled"))' in login
    bots_on.run(go())


# ===========================================================================
# Numbers: binding conflicts
# ===========================================================================
def test_number_binding_conflicts(bots_on):
    async def go():
        a, HA = await tenant()
        b, HB = await tenant()
        bot1 = await mk_bot(HA, name="One")
        bot2 = await mk_bot(HA, name="Two")
        free = await mk_number(a)
        used_by_rcf = await mk_number(a)
        await ex("INSERT INTO rcf_numbers (customer_id, did, forward_to) VALUES ($1, $2, '+16175550100')",
                 a, used_by_rcf)
        used_by_ext = await mk_number(a)
        await ex("UPDATE extensions SET assigned_did = $1 WHERE customer_id = $2 AND extension = '101'",
                 used_by_ext, a)
        pending = await mk_number(a, status="reserved")
        others = await mk_number(b)

        avail = (await call("GET", "/v1/bots/numbers/available", headers=HA)).json()
        dids = [n["did"] for n in avail]
        assert free in dids and used_by_rcf not in dids and used_by_ext not in dids
        assert pending not in dids and others not in dids
        assert all(set(n) == {"did", "label"} for n in avail)
        assert any(n["label"].endswith("(Salem, MA)") for n in avail)

        put = lambda bot, number, H=HA: call("PUT", f"/v1/bots/{bot['id']}/number", headers=H,  # noqa: E731
                                             json={"did": number})
        assert (await put(bot1, free)).status_code == 200
        r = await put(bot2, free)
        assert r.status_code == 409 and r.json()["detail"] == "number_in_use"
        assert (await put(bot2, used_by_rcf)).json()["detail"] == "number_in_use"
        assert (await put(bot2, used_by_ext)).status_code == 409
        assert (await put(bot2, pending)).status_code == 409
        assert (await put(bot2, others)).status_code == 403
        assert (await put(bot2, "not a number")).status_code == 422
        assert free not in [n["did"] for n in (await call("GET", "/v1/bots/numbers/available",
                                                          headers=HA)).json()]
        # same number again is a no-op; moving the bot to another number releases the first
        assert (await put(bot1, free)).status_code == 200
        second = await mk_number(a)
        assert (await put(bot1, second)).json()["number"] == second
        assert (await put(bot2, free)).status_code == 200

        # the other products refuse a bot's number
        from fastapi import HTTPException
        from services import number_ownership
        with pytest.raises(HTTPException) as exc:
            await number_ownership.require_assigned(free, a, is_admin=False)
        assert exc.value.status_code == 409
        await number_ownership.require_assigned(free, a, is_admin=False, for_bot=True)
        # ... and another customer learns nothing from it
        with pytest.raises(HTTPException) as exc:
            await number_ownership.require_assigned(free, b, is_admin=False)
        assert exc.value.status_code == 403

        # unbinding a live bot's number puts it back to draft
        await call("POST", f"/v1/bots/{bot2['id']}/publish", headers=HA)
        assert (await call("GET", f"/v1/bots/{bot2['id']}", headers=HA)).json()["status"] == "live"
        r = await put(bot2, None)
        assert r.json()["number"] is None and r.json()["status"] == "draft"

        # an admin unassigning the number removes the binding
        await call("POST", f"/v1/bots/{bot1['id']}/publish", headers=HA)
        r = await call("POST", f"/v1/numbers/{second}/unassign", headers=admin_headers(), json={})
        assert r.status_code == 200, r.text
        got = (await call("GET", f"/v1/bots/{bot1['id']}", headers=HA)).json()
        assert got["number"] is None and got["status"] == "draft"

        # an outbound bot has no number
        ow = await mk_bot(HA, "operations_worker")
        third = await mk_number(a)
        assert (await put(ow, third)).status_code == 422
    bots_on.run(go())


def test_bab_fs_number_hides_numbers_the_customer_no_longer_owns(bots_on):
    async def go():
        a, H = await tenant()
        bot = await mk_bot(H)
        number = await mk_number(a)
        await call("PUT", f"/v1/bots/{bot['id']}/number", headers=H, json={"did": number})
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        assert await q1("SELECT 1 FROM bab_fs_number WHERE did = $1", number)
        await ex("UPDATE did_inventory SET status = 'suspended' WHERE did = $1", number)
        assert await q1("SELECT 1 FROM bab_fs_number WHERE did = $1", number) is None
        await ex("UPDATE did_inventory SET status = 'assigned' WHERE did = $1", number)
        await ex("UPDATE customers SET status = 'suspended' WHERE id = $1", a)
        row = await q1("SELECT customer_active FROM bab_fs_number WHERE did = $1", number)
        assert row["customer_active"] is False
    bots_on.run(go())


# ===========================================================================
# Item 4 — ingest
# ===========================================================================
@pytest.mark.parametrize("outcome", ["routed", "collected", "completed", "caller_hangup", "fallback",
                                     "failed", "no_answer", "busy", "do_not_call", "voicemail"])
def test_ingest_stores_each_outcome(bots_on, outcome):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H)
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        body = result(bot, outcome=outcome, routed_to="sales" if outcome == "routed" else None,
                      route_result="answered" if outcome == "routed" else None)
        r = await post_result(body)
        assert r.status_code == 200 and r.json()["status"] == "stored"
        conv = (await call("GET", f"/v1/bots/conversations/{r.json()['conversation_id']}",
                           headers=H)).json()
        assert conv["outcome"] == outcome and conv["bot_version"] == 1
        assert conv["has_transcript"] is True and len(conv["transcript"]) == 2
        assert conv["collections"][0]["label"] == "Message"
        dnc = await q1("SELECT number FROM bot_do_not_call WHERE customer_id = $1", cid)
        assert (dnc is not None) == (outcome == "do_not_call")
        if dnc:
            assert dnc["number"] == "+16175550111"
    bots_on.run(go())


def test_ingest_is_idempotent_and_shapes(bots_on):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H)
        body = result(bot, bot_version=0, test=True, started_at="2026-11-02T10:00:00Z", talk_seconds=40)
        first = await post_result(body)
        again = await post_result(body)
        assert first.json()["status"] == "stored"
        assert again.status_code == 200 and again.json() == {
            "status": "duplicate", "conversation_id": first.json()["conversation_id"]}
        n = await q1("SELECT COUNT(*) AS n FROM bot_conversations WHERE call_uuid = $1", body["call_uuid"])
        assert n["n"] == 1
        k = await q1("SELECT COUNT(*) AS n FROM bot_collections WHERE customer_id = $1", cid)
        assert k["n"] == 1
        u = await q1("SELECT conversations, talk_seconds FROM bot_usage_daily WHERE customer_id = $1", cid)
        assert (u["conversations"], u["talk_seconds"]) == (1, 40)

        page = (await call("GET", f"/v1/bots/{bot['id']}/conversations", headers=H)).json()
        assert page["total"] == 1
        assert set(page["items"][0]) == {"id", "bot_id", "bot_version", "direction", "test", "caller",
                                         "called", "started_at", "ended_at", "talk_seconds", "outcome",
                                         "routed_to", "route_result", "caller_mood",
                                         "collections_count", "has_transcript"}
        assert page["items"][0]["test"] is True and page["items"][0]["collections_count"] == 1
        flt = (await call("GET", f"/v1/bots/{bot['id']}/conversations?outcome=routed", headers=H)).json()
        assert flt["total"] == 0
        flt = (await call("GET", f"/v1/bots/{bot['id']}/conversations?from=2026-11-02&to=2026-11-02",
                          headers=H)).json()
        assert flt["total"] == 1
        assert (await call("GET", f"/v1/bots/{bot['id']}/conversations?from=yesterday",
                           headers=H)).status_code == 422

        coll = (await call("GET", "/v1/bots/collections", headers=H)).json()
        assert coll["total"] == 1
        assert set(coll["items"][0]) == {"id", "bot_id", "bot_name", "conversation_id", "collect_id",
                                         "label", "fields", "caller", "created_at", "emailed"}
        assert coll["items"][0]["emailed"] == "not_configured"
        assert coll["items"][0]["fields"]["caller_name"] == "Dana"
        assert coll["items"][0]["bot_name"] == "Front desk"
    bots_on.run(go())


def test_ingest_auth_and_unusable_bodies(bots_on, monkeypatch):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H)
        assert (await call("POST", "/v1/bots/fs/conversations", json=result(bot))).status_code == 401
        r = await call("POST", "/v1/bots/fs/conversations", headers=FS, content=b"{nope")
        assert r.status_code == 200 and r.json()["status"] == "ignored"
        r = await post_result(result(bot, bot_id=99999999, customer_id=99999999))
        assert r.status_code == 200 and r.json() == {"status": "ignored", "reason": "unknown_bot"}
        # a mismatched customer id is corrected to the bot's owner
        other = await mk_customer()
        r = await post_result(result(bot, customer_id=other))
        conv = await q1("SELECT customer_id FROM bot_conversations WHERE id = $1",
                        r.json()["conversation_id"])
        assert conv["customer_id"] == cid
        monkeypatch.delenv("INGEST_SHARED_SECRET")
        assert (await post_result(result(bot))).status_code == 503
    bots_on.run(go())


def test_ingest_never_loses_a_result_when_the_database_refuses(bots_on, monkeypatch):
    async def go():
        from services.bots import conversations
        cid, H = await tenant()
        bot = await mk_bot(H)
        parked = []

        class FakeRedis:
            async def rpush(self, key, value):
                parked.append((key, value))

            async def lpop(self, key):
                return parked.pop(0)[1] if parked else None

            async def lpush(self, key, value):
                parked.insert(0, (key, value))

        import db.redis_client as rc

        async def fake_client():
            return FakeRedis()
        monkeypatch.setattr(rc, "get_client", fake_client)
        real = conversations.store_result

        async def broken(result_):
            raise RuntimeError("database is down")
        monkeypatch.setattr(conversations, "store_result", broken)
        body = result(bot)
        r = await post_result(body)
        assert r.status_code == 200 and r.json() == {"status": "queued"} and len(parked) == 1
        monkeypatch.setattr(conversations, "store_result", real)
        assert await conversations.replay_spill() == 1 and parked == []
        assert await q1("SELECT 1 FROM bot_conversations WHERE call_uuid = $1", body["call_uuid"])

        async def no_redis():
            return None
        monkeypatch.setattr(rc, "get_client", no_redis)
        monkeypatch.setattr(conversations, "store_result", broken)
        r = await post_result(result(bot))
        assert r.status_code == 503      # nowhere safe to keep it: FreeSWITCH retries
    bots_on.run(go())


# ===========================================================================
# Item 5 — email outbox
# ===========================================================================
@pytest.fixture()
def smtp(monkeypatch):
    """SMTP configured, with a fake transport that records or fails."""
    from services.bots import mailer
    monkeypatch.setenv("SMTP_HOST", "smtp.example")
    monkeypatch.setenv("SMTP_FROM", "bots@crag.example")
    monkeypatch.setenv("BOTS_COLLECTIONS_EMAIL_TO", "ops@crag.example")
    state = {"sent": [], "fail": False}

    def fake(cfg, message):
        if state["fail"]:
            raise OSError("connection refused")
        state["sent"].append(message)
    monkeypatch.setattr(mailer, "transport", fake)
    return state


def test_email_not_configured_without_smtp(bots_on):
    async def go():
        from services.bots import mailer
        cid, H = await tenant()
        bot = await mk_bot(H)
        conv = (await post_result(result(bot))).json()["conversation_id"]
        row = await q1("SELECT status FROM bot_outbox WHERE conversation_id = $1 AND kind = 'email'", conv)
        assert row["status"] == "not_configured"
        await mailer.drain()
        st = await q1("SELECT email_state FROM bot_collections WHERE conversation_id = $1", conv)
        assert st["email_state"] == "not_configured"
        # nothing collected, nothing to email
        conv2 = (await post_result(result(bot, collections=[]))).json()["conversation_id"]
        assert await q1("SELECT 1 FROM bot_outbox WHERE conversation_id = $1", conv2) is None
    bots_on.run(go())


def test_email_sent_and_failed(bots_on, smtp):
    async def go():
        from services.bots import mailer, outbox
        cid, H = await tenant()
        bot = await mk_bot(H)
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        conv = (await post_result(result(bot))).json()["conversation_id"]
        assert (await q1("SELECT email_state FROM bot_collections WHERE conversation_id = $1",
                         conv))["email_state"] == "pending"
        while await mailer.drain():
            pass
        mine = [m for m in smtp["sent"] if f"/bots/{bot['id']}/conversations/{conv}" in
                m.get_body(("plain",)).get_content()]
        assert len(mine) == 1
        assert mine[0]["Subject"] == "[Build-a-Bot] Front desk: Message from (617) 555-0111"
        assert mine[0]["To"] == "ops@crag.example"
        plain = mine[0].get_body(("plain",)).get_content()
        assert "Caller's name: Dana" in plain and "Hello" not in plain       # no transcript
        assert (await q1("SELECT email_state FROM bot_collections WHERE conversation_id = $1",
                         conv))["email_state"] == "sent"
        listed = (await call("GET", "/v1/bots/collections", headers=H)).json()["items"]
        assert listed[0]["emailed"] == "sent"

        smtp["fail"] = True
        conv2 = (await post_result(result(bot))).json()["conversation_id"]
        for attempt in range(1, outbox.MAX_ATTEMPTS + 1):
            await ex("UPDATE bot_outbox SET next_attempt_at = NOW() WHERE conversation_id = $1", conv2)
            await mailer.drain()
            row = await q1("SELECT status, attempts, last_error FROM bot_outbox "
                           "WHERE conversation_id = $1", conv2)
            assert row["attempts"] == attempt
            expected = "failed" if attempt == outbox.MAX_ATTEMPTS else "pending"
            assert row["status"] == expected and "OSError" in row["last_error"]
        assert (await q1("SELECT email_state FROM bot_collections WHERE conversation_id = $1",
                         conv2))["email_state"] == "failed"
    bots_on.run(go())


def test_unanswered_on_call_incident_is_emailed(bots_on, smtp):
    async def go():
        from services.bots import mailer
        cid, H = await tenant()
        bot = await mk_bot(H, "on_call", name="Gas line")
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        conv = (await post_result(result(bot, collections=[], outcome="no_answer", routed_to="on_call",
                                         route_result="no_answer"))).json()["conversation_id"]
        assert await q1("SELECT 1 FROM bot_outbox WHERE conversation_id = $1 AND kind = 'email'", conv)
        while await mailer.drain():
            pass
        assert any(m["Subject"] == "[Build-a-Bot] Gas line: Unanswered on-call incident from (617) 555-0111"
                   for m in smtp["sent"])
        conv2 = (await post_result(result(bot, collections=[], outcome="routed", routed_to="on_call",
                                          route_result="answered"))).json()["conversation_id"]
        assert await q1("SELECT 1 FROM bot_outbox WHERE conversation_id = $1", conv2) is None
    bots_on.run(go())


def test_completion_webhook_for_developer_bots(bots_on, monkeypatch):
    async def go():
        from services.bots import webhooks
        posted = []

        async def fake_post(url, body, headers):
            posted.append((url, body, headers))
            return 204
        monkeypatch.setattr(webhooks, "post", fake_post)
        monkeypatch.setattr(webhooks, "is_safe_webhook_url", lambda url: True)
        cid, H = await tenant()
        bot = await mk_bot(H, "custom", name="Luigi's")
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        body = result(bot, collections=[{"collect_id": "booking", "fields": {"party_size": 4}}])
        conv = (await post_result(body)).json()["conversation_id"]
        while await webhooks.drain():
            pass
        mine = [p for p in posted if json.loads(p[1])["call_uuid"] == body["call_uuid"]]
        assert len(mine) == 1
        url, raw, headers = mine[0]
        assert url == fx.DEVELOPER["completion_webhook_url"]
        payload = json.loads(raw)
        assert "transcript" not in payload and payload["outcome"] == "collected"
        assert headers["X-Revup-Signature"] == webhooks.sign("bab-test-signing-secret", url, raw)
        row = await q1("SELECT status FROM bot_outbox WHERE conversation_id = $1 AND kind = 'webhook'", conv)
        assert row["status"] == "sent"
        # include_transcript on the bot (published) adds the transcript
        await call("PUT", f"/v1/bots/{bot['id']}", headers=H, json={"include_transcript": True})
        await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
        body2 = result(bot, bot_version=2)
        await post_result(body2)
        while await webhooks.drain():
            pass
        payload2 = [json.loads(p[1]) for p in posted if json.loads(p[1])["call_uuid"] == body2["call_uuid"]][0]
        assert len(payload2["transcript"]) == 2
    bots_on.run(go())


# ===========================================================================
# Item 6 — Operations Worker jobs and the dialler
# ===========================================================================
ALWAYS = {"time_zone": "UTC", "start": "00:00", "end": "24:00", "days": [1, 2, 3, 4, 5, 6, 7]}


def job_body(caller_id, numbers, **over):
    body = {"name": "Dec 3 confirmations", "purpose": "Confirm tomorrow's delivery.",
            "caller_id": caller_id,
            "contacts": [{"name": f"Contact {i}", "number": n, "notes": f"Order {i}"}
                         for i, n in enumerate(numbers)],
            "window": ALWAYS, "max_attempts": 2, "retry_minutes": 30, "leave_voicemail": False}
    body.update(over)
    return body


@pytest.fixture()
def esl(monkeypatch):
    """A fake ESL client recording every bgapi command; replies +OK."""
    from services import esl_client

    class FakeESL:
        def __init__(self):
            self.commands = []
            self.reply = "+OK\n"

        async def bgapi(self, command, timeout=None):
            self.commands.append(command)
            return self.reply
    fake = FakeESL()
    monkeypatch.setattr(esl_client, "get_esl_client", lambda: fake)
    return fake


async def quiesce():
    """The dialler works across customers: stop every other test's jobs so a
    test counts only its own calls."""
    await ex("UPDATE bot_outbound_calls SET status = 'cancelled' WHERE status IN ('queued', 'calling')")
    await ex("UPDATE bot_jobs SET status = 'cancelled' WHERE status = 'active'")


async def worker_bot(H, cid):
    await quiesce()
    bot = await mk_bot(H, "operations_worker", name="Caller")
    r = await call("POST", f"/v1/bots/{bot['id']}/publish", headers=H)
    assert r.json()["status"] == "live"
    return bot, await mk_number(cid)


def test_job_create_validation_and_do_not_call(bots_on, esl):
    async def go():
        cid, H = await tenant()
        bot, caller_id = await worker_bot(H, cid)
        await ex("INSERT INTO bot_do_not_call (customer_id, number) VALUES ($1, '+16175550102')", cid)
        r = await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                       json=job_body(caller_id, ["+16175550101", "+16175550102", "617-555-0101"]))
        assert r.status_code == 201, r.text
        job = r.json()
        assert set(job) == {"id", "bot_id", "name", "purpose", "caller_id", "window", "max_attempts",
                            "retry_minutes", "leave_voicemail", "status", "created_at",
                            "completed_at", "cancelled_at", "counts", "contacts"}
        assert job["counts"]["total"] == 2 and job["counts"]["skipped_do_not_call"] == 1
        assert [c["status"] for c in job["contacts"]] == ["queued", "skipped_do_not_call"]
        assert set(job["contacts"][0]) == {"id", "name", "number", "notes", "status", "attempts",
                                           "outcome", "caller_mood", "collections",
                                           "conversation_id", "last_attempt_at", "next_attempt_at"}
        listed = (await call("GET", f"/v1/bots/{bot['id']}/jobs", headers=H)).json()
        assert [j["id"] for j in listed] == [job["id"]] and "contacts" not in listed[0]

        r = await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                       json=job_body(await mk_number(await mk_customer()), ["+16175550101"]))
        assert r.status_code == 422                              # not the customer's number
        r = await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                       json=job_body(caller_id, ["+19005550100"], max_attempts=0))
        assert r.status_code == 422 and {i["field"] for i in r.json()["issues"]} >= {
            "contacts[0].number", "max_attempts"}
        inbound = await mk_bot(H)
        r = await call("POST", f"/v1/bots/{inbound['id']}/jobs", headers=H,
                       json=job_body(caller_id, ["+16175550101"]))
        assert r.status_code == 409
        await call("POST", f"/v1/bots/{bot['id']}/pause", headers=H)
        r = await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                       json=job_body(caller_id, ["+16175550101"]))
        assert r.status_code == 409
        # the FreeSWITCH view carries the contact and the job's caller id
        row = await q1("SELECT * FROM bab_fs_outbound_call WHERE job_id = $1", job["id"])
        assert row["destination"] == "+16175550101" and row["caller_id"] == caller_id
        assert row["status"] == "queued"
        assert json.loads(row["contact"]) == {"name": "Contact 0", "notes": "Order 0",
                                              "purpose": "Confirm tomorrow's delivery.",
                                              "leave_voicemail": False}
    bots_on.run(go())


def test_dialler_window_concurrency_retries_and_no_double_dial(bots_on, esl, monkeypatch):
    async def go():
        from services.bots import outbound
        monkeypatch.setenv("BOTS_OUTBOUND_CONCURRENCY", "2")
        cid, H = await tenant()
        bot, caller_id = await worker_bot(H, cid)
        weekdays = {"time_zone": "UTC", "start": "09:00", "end": "17:00", "days": [1]}
        job = (await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                          json=job_body(caller_id, ["+16175550201", "+16175550202", "+16175550203"],
                                        window=weekdays))).json()
        monday_8 = dt.datetime(2026, 12, 7, 8, 0, tzinfo=dt.timezone.utc)
        monday_10 = dt.datetime(2026, 12, 7, 10, 0, tzinfo=dt.timezone.utc)
        assert await outbound.dial_tick(monday_8) == 0 and esl.commands == []

        assert await outbound.dial_tick(monday_10) == 2
        ids = [c["id"] for c in (await call("GET", f"/v1/bots/jobs/{job['id']}", headers=H)).json()["contacts"]]
        assert esl.commands == [f"luarun bab_originate.lua {ids[0]}", f"luarun bab_originate.lua {ids[1]}"]
        # a second worker / tick: nothing more (concurrency full) and no re-dial
        assert await outbound.dial_tick(monday_10) == 0 and len(esl.commands) == 2
        view = await q1("SELECT status FROM bab_fs_outbound_call WHERE id = $1", ids[0])
        assert view["status"] == "calling"

        # call 1: no answer -> queued again for a retry; call 2 completes
        r1 = result(bot, direction="outbound", outbound_call_id=ids[0], outcome="no_answer",
                    called="+16175550201", collections=[], talk_seconds=0)
        r2 = result(bot, direction="outbound", outbound_call_id=ids[1], outcome="collected",
                    called="+16175550202",
                    collections=[{"collect_id": "outcome", "fields": {"reply": "Yes", "confirmed": True}}])
        await post_result(r1)
        await post_result(r2)
        detail = (await call("GET", f"/v1/bots/jobs/{job['id']}", headers=H)).json()
        c = {x["id"]: x for x in detail["contacts"]}
        assert c[ids[0]]["status"] == "queued" and c[ids[0]]["attempts"] == 1
        assert c[ids[0]]["outcome"] == "no_answer" and c[ids[0]]["next_attempt_at"] is not None
        assert c[ids[1]]["status"] == "done" and c[ids[1]]["collections"][0]["fields"]["reply"] == "Yes"
        assert c[ids[1]]["conversation_id"] is not None

        assert await outbound.dial_tick(monday_10) == 1          # the third contact
        assert esl.commands[-1] == f"luarun bab_originate.lua {ids[2]}"
        # the retry comes after retry_minutes
        await ex("UPDATE bot_outbound_calls SET next_attempt_at = NOW() - INTERVAL '1 minute' "
                 "WHERE id = $1", ids[0])
        assert await outbound.dial_tick(monday_10) == 1
        await post_result(result(bot, direction="outbound", outbound_call_id=ids[0], outcome="busy",
                                 called="+16175550201", collections=[]))
        await post_result(result(bot, direction="outbound", outbound_call_id=ids[2],
                                 outcome="voicemail", called="+16175550203", collections=[]))
        detail = (await call("GET", f"/v1/bots/jobs/{job['id']}", headers=H)).json()
        c = {x["id"]: x for x in detail["contacts"]}
        assert c[ids[0]]["status"] == "busy" and c[ids[0]]["attempts"] == 2     # max attempts used
        assert c[ids[2]]["status"] == "done"
        assert detail["status"] == "completed" and detail["completed_at"] is not None
        u = await q1("SELECT conversations, outbound_calls FROM bot_usage_daily WHERE customer_id = $1", cid)
        assert u["outbound_calls"] == 4 and u["conversations"] == 2   # no_answer / busy are not conversations
    bots_on.run(go())


def test_dialler_esl_refusal_switch_and_stale_calls(bots_on, esl, monkeypatch):
    async def go():
        from services.bots import outbound
        cid, H = await tenant()
        bot, caller_id = await worker_bot(H, cid)
        job = (await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                          json=job_body(caller_id, ["+16175550301"]))).json()
        cid_call = job["contacts"][0]["id"]
        esl.reply = None                                     # ESL down: nothing dialled
        assert await outbound.dial_tick() == 0
        row = await q1("SELECT status, attempts, next_attempt_at > NOW() AS later "
                       "FROM bot_outbound_calls WHERE id = $1", cid_call)
        assert (row["status"], row["attempts"], row["later"]) == ("queued", 0, True)

        esl.reply = "+OK\n"
        monkeypatch.setenv("BOTS_ENABLED", "false")
        await ex("UPDATE bot_outbound_calls SET next_attempt_at = NOW() WHERE id = $1", cid_call)
        assert await outbound.dial_tick() == 0               # switch off: never dials
        monkeypatch.setenv("BOTS_ENABLED", "true")
        await ex("UPDATE customers SET bots_enabled = false WHERE id = $1", cid)
        assert await outbound.dial_tick() == 0               # entitlement off: never dials
        await ex("UPDATE customers SET bots_enabled = true WHERE id = $1", cid)
        assert await outbound.dial_tick() == 1

        # the API "died" after claiming: the row is closed as failed, never re-dialled
        await ex("UPDATE bot_outbound_calls SET claimed_at = NOW() - INTERVAL '2 hours' WHERE id = $1",
                 cid_call)
        before = len(esl.commands)
        assert await outbound.dial_tick() == 0 and len(esl.commands) == before
        row = await q1("SELECT status FROM bot_outbound_calls WHERE id = $1", cid_call)
        assert row["status"] == "failed"
        assert (await call("GET", f"/v1/bots/jobs/{job['id']}", headers=H)).json()["status"] == "completed"
    bots_on.run(go())


def test_cancel_job(bots_on, esl):
    async def go():
        from services.bots import outbound
        cid, H = await tenant()
        bot, caller_id = await worker_bot(H, cid)
        job = (await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                          json=job_body(caller_id, ["+16175550401", "+16175550402", "+16175550403"]))).json()
        assert await outbound.dial_tick() == 2
        r = await call("POST", f"/v1/bots/jobs/{job['id']}/cancel", headers=H)
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        statuses = sorted(c["status"] for c in r.json()["contacts"])
        assert statuses == ["calling", "calling", "cancelled"]
        assert await outbound.dial_tick() == 0
        assert await q1("SELECT 1 FROM bab_fs_outbound_call WHERE job_id = $1", job["id"]) is None
        # a call already ringing still reports its result
        first = r.json()["contacts"][0]["id"]
        await post_result(result(bot, direction="outbound", outbound_call_id=first,
                                 outcome="collected", called="+16175550401", collections=[]))
        row = await q1("SELECT status FROM bot_outbound_calls WHERE id = $1", first)
        assert row["status"] == "done"
    bots_on.run(go())


def test_do_not_call_list_and_skip_at_dial_time(bots_on, esl):
    async def go():
        from services.bots import outbound
        cid, H = await tenant()
        bot, caller_id = await worker_bot(H, cid)
        job = (await call("POST", f"/v1/bots/{bot['id']}/jobs", headers=H,
                          json=job_body(caller_id, ["+16175550501", "+16175550502"]))).json()
        # the first contact asks not to be called; then the number is listed
        await ex("INSERT INTO bot_do_not_call (customer_id, number) VALUES ($1, '+16175550502')", cid)
        assert await outbound.dial_tick() == 1
        detail = (await call("GET", f"/v1/bots/jobs/{job['id']}", headers=H)).json()
        assert [c["status"] for c in detail["contacts"]] == ["calling", "skipped_do_not_call"]
        await post_result(result(bot, direction="outbound", outbound_call_id=detail["contacts"][0]["id"],
                                 outcome="do_not_call", called="+16175550501", collections=[]))
        dnc = (await call("GET", "/v1/bots/do-not-call", headers=H)).json()
        assert dnc["total"] == 2
        assert set(dnc["items"][0]) == {"id", "customer_id", "number", "bot_id", "bot_name",
                                        "conversation_id", "created_at"}
        r = await call("DELETE", f"/v1/bots/do-not-call/{dnc['items'][0]['id']}", headers=H)
        assert r.status_code == 204
        assert (await call("GET", "/v1/bots/do-not-call", headers=H)).json()["total"] == 1
    bots_on.run(go())


def test_default_send_uses_the_esl_client_with_its_guard(bots_on, esl):
    async def go():
        from services.bots import outbound
        assert await outbound._default_send(42) is True
        assert esl.commands[-1] == "luarun bab_originate.lua 42"
        esl.reply = "-ERR no such script\n"
        assert await outbound._default_send(43) is False
        from services.validators import UnsafeValueError
        with pytest.raises(UnsafeValueError):
            await outbound._default_send("42\nbgapi originate")
    bots_on.run(go())


# ===========================================================================
# Items 7 / 8 — retention and usage
# ===========================================================================
def test_retention_purges_old_transcripts(bots_on, monkeypatch):
    async def go():
        from services.bots import retention
        cid, H = await tenant()
        bot = await mk_bot(H)
        old = (await post_result(result(bot))).json()["conversation_id"]
        new = (await post_result(result(bot))).json()["conversation_id"]
        await ex("UPDATE bot_transcripts SET created_at = NOW() - INTERVAL '91 days' "
                 "WHERE conversation_id = $1", old)
        await ex("UPDATE bot_transcripts SET created_at = NOW() - INTERVAL '89 days' "
                 "WHERE conversation_id = $1", new)
        assert await retention.purge_transcripts() >= 1
        conv = (await call("GET", f"/v1/bots/conversations/{old}", headers=H)).json()
        assert conv["transcript"] is None and conv["has_transcript"] is False
        assert conv["collections"]                                     # the details stay
        assert (await call("GET", f"/v1/bots/conversations/{new}", headers=H)).json()["transcript"]
        monkeypatch.setenv("BOTS_TRANSCRIPT_RETENTION_DAYS", "30")
        assert await retention.purge_transcripts() >= 1
        assert (await call("GET", f"/v1/bots/conversations/{new}", headers=H)).json()["transcript"] is None
    bots_on.run(go())


def test_usage_counters_and_endpoint(bots_on):
    async def go():
        cid, H = await tenant()
        bot = await mk_bot(H)
        await post_result(result(bot, started_at="2026-12-01T23:59:00Z", talk_seconds=100))
        await post_result(result(bot, started_at="2026-12-03T10:00:00Z", talk_seconds=20))
        await post_result(result(bot, started_at="2026-12-03T11:00:00Z", talk_seconds=5,
                                 direction="outbound", outcome="no_answer"))
        r = await call("GET", "/v1/bots/usage?from=2026-12-01&to=2026-12-03", headers=H)
        assert r.status_code == 200
        assert r.json() == {
            "days": [{"day": "2026-12-01", "conversations": 1, "talk_seconds": 100, "outbound_calls": 0},
                     {"day": "2026-12-02", "conversations": 0, "talk_seconds": 0, "outbound_calls": 0},
                     {"day": "2026-12-03", "conversations": 1, "talk_seconds": 25, "outbound_calls": 1}],
            "totals": {"conversations": 2, "talk_seconds": 125, "outbound_calls": 1}}
        assert len((await call("GET", "/v1/bots/usage", headers=H)).json()["days"]) == 30
        for bad in ("from=2026-12-05&to=2026-12-01", "from=nope", "from=2024-01-01&to=2026-01-01"):
            assert (await call("GET", f"/v1/bots/usage?{bad}", headers=H)).status_code == 422, bad
        admin = (await call("GET", f"/v1/bots/usage?customer_id={cid}&from=2026-12-03&to=2026-12-03",
                            headers=admin_headers())).json()
        assert admin["totals"]["talk_seconds"] == 25
        listed = (await call("GET", "/v1/bots", headers=H)).json()
        recent = await q1("SELECT COUNT(*)::int AS n, COALESCE(SUM(talk_seconds), 0)::int AS t "
                          "FROM bot_conversations WHERE bot_id = $1 "
                          "AND started_at >= NOW() - INTERVAL '7 days'", bot["id"])
        assert listed[0]["last_7_days"] == {"conversations": recent["n"], "talk_seconds": recent["t"]}
    bots_on.run(go())


def test_worker_tick_runs_every_step(bots_on, esl, monkeypatch):
    async def go():
        from services.bots import worker
        state = {}
        await worker.tick(state)          # an idle tick: nothing to do, nothing raises
        assert state["next_retention"] > 0
    bots_on.run(go())
