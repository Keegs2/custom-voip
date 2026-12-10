"""Programmable Voice flows through the API (docs/PV_FLOWS_CONTRACT.md F3, F4,
F6, F7).

The flow routes (lifecycle, tenant isolation, the session-only rule, the
product gate, read-only, limits), the document route's three checks, version
pinning across an edit, numbers and calls that run a flow, what a customer may
read, the startup rebuild, the security fixes to what existed, and the
ring-all losing leg.

The real application in-process against the real database
(tests/pg_harness.py); a fake FreeSWITCH and a fake Redis. No network.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_flows.py -q
"""
import copy
import json
import xml.etree.ElementTree as ET
from decimal import Decimal as D

import pytest

import api_harness as h
import test_pv_money as money
from api_harness import INGEST_SECRET, admin_headers, bearer
from test_pv_api import (  # noqa: F401  (fixtures are used by name)
    account_sid, api, call, call_body, err, key_auth, mk_key, tenant,
)
from test_pv_core import (  # noqa: F401
    T0, apply, did, ev, ex, fresh, mk_customer, mk_inventory, mk_number, mk_user, new_sid, q, q1,
    redis, switch,
)
from test_pv_flows_unit import EVERYTHING, edge, graph, node, simple

FS = {"X-Ingest-Secret": INGEST_SECRET}
BASE = "http://127.0.0.1:8088"
SUMMARY_KEYS = {"id", "name", "status", "live_version", "has_unpublished_changes", "numbers",
                "updated_at"}
FLOW_KEYS = SUMMARY_KEYS | {"graph", "issues"}
HELLO = simple("say", text="Hello from version one.")
#: The every-block graph, presenting the call's own number (these tenants own no other).
EVERYTHING = copy.deepcopy(EVERYTHING)
next(n for n in EVERYTHING["nodes"] if n["id"] == "f")["config"]["caller_id"] = None


def run(pg, coro):
    return pg.run(coro)


async def mk_flow(H, g_=None, name="Main line", publish=True) -> dict:
    """A flow of the tenant behind ``H``, saved with ``g_`` and published."""
    r = await call("POST", "/v2/flows", headers=H, json={"name": name})
    assert r.status_code == 201, r.text
    flow = r.json()
    r = await call("PUT", f"/v2/flows/{flow['id']}", headers=H, json={"graph": g_ or HELLO})
    assert r.status_code == 200, r.text
    if publish:
        r = await call("POST", f"/v2/flows/{flow['id']}/publish", headers=H)
        assert r.status_code == 200, r.text
    return r.json()


def path_of(url: str) -> str:
    assert url.startswith(BASE + "/v2/flow-doc/"), url
    return url[len(BASE):]


async def fetch(url_or_path: str, sid: str, *, headers=FS, method="POST", **fields):
    """What the engine does: the document at a URL, with its form fields."""
    path = path_of(url_or_path) if url_or_path.startswith("http") else url_or_path
    body = {"CallSid": "CA" + "0" * 32, "AccountSid": sid, "From": "+13395550123",
            "To": "+16175550100", "CallStatus": "ringing", "Direction": "inbound",
            "ApiVersion": "v2", **fields}
    if method == "GET":
        from urllib.parse import urlencode
        return await call("GET", path + ("&" if "?" in path else "?") + urlencode(body), headers=headers)
    return await call("POST", path, headers=headers, data=body)


def instructions(response) -> list:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/xml")
    root = ET.fromstring(response.text.split("\n", 1)[1])
    return [(e.tag, dict(e.attrib), (e.text or "").strip()) for e in root]


def is_safe_failure(response) -> bool:
    return instructions(response) == [
        ("Say", {}, "We're sorry, this call can't be completed right now."), ("Hangup", {}, "")]


async def audit(flow_id) -> list:
    return [(r["action"], json.loads(r["detail"])) for r in await q(
        "SELECT action, detail::text AS detail FROM admin_audit_log "
        "WHERE target_type = 'pv_flow' AND target_id = $1 ORDER BY id", flow_id)]


# ---------------------------------------------------------------------------
# F7 — the schema
# ---------------------------------------------------------------------------

def test_schema_versions_are_immutable_and_freeswitch_gets_nothing(api):
    async def go():
        from db import database as db
        cid, H = await tenant()
        flow = await mk_flow(H)
        pk = (await q1("SELECT id FROM pv_flows WHERE flow_id = $1", flow["id"]))["id"]
        for change in ("plan = '{}'::jsonb", "graph = '{}'::jsonb", "content_hash = repeat('0', 64)",
                       "version = 9", "compiler_version = 99", "published_at = NOW()",
                       "published_by = NULL"):
            with pytest.raises(Exception) as exc:
                await ex(f"UPDATE pv_flow_versions SET {change} WHERE flow_pk = $1", pk)
            assert "immutable" in str(exc.value), change
        # the user who published is deleted: the version stays as it was
        uid = (await q1("SELECT published_by FROM pv_flow_versions WHERE flow_pk = $1", pk))["published_by"]
        await ex("DELETE FROM users WHERE id = $1", uid)
        assert (await q1("SELECT published_by FROM pv_flow_versions WHERE flow_pk = $1", pk))["published_by"] == uid
        assert (await call("GET", f"/v2/flows/{flow['id']}/versions", headers=H)).json()["data"][0]["published_by"] is None

        pool = await db.get_pool()
        async with pool.acquire() as conn:
            for table in ("pv_flows", "pv_flow_versions"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    assert not await conn.fetchval(
                        "SELECT has_table_privilege('freeswitch', $1, $2)", table, privilege)
                    assert await conn.fetchval(
                        "SELECT has_table_privilege('api', $1, $2)", table, privilege)
            # ... and nothing through the views it already had: they carry no flow column
            columns = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name IN ('pv_fs_number', 'pv_fs_call')")}
            assert not {c for c in columns if "flow" in c}
        # customer_id is required; the public id has one shape
        for bad in ("INSERT INTO pv_flows (flow_id, name, draft_graph) VALUES ('FL' || repeat('a', 32), 'x', '{}')",
                    f"INSERT INTO pv_flows (flow_id, customer_id, name, draft_graph) VALUES ('nope', {cid}, 'x', '{{}}')",
                    f"INSERT INTO pv_flows (flow_id, customer_id, name, draft_graph) VALUES ('{flow['id']}', {cid}, 'x', '{{}}')"):
            with pytest.raises(Exception):
                await ex(bad)
    run(api, go())


def test_a_number_stops_naming_its_flow_when_any_writer_changes_its_voice_url(api):
    async def go():
        cid, H = await tenant()
        flow = await mk_flow(H)
        number = await mk_inventory(cid)
        r = await call("POST", "/v2/numbers", headers=H, json={"did": number, "flow_id": flow["id"]})
        assert r.status_code == 201, r.text
        # a writer that knows nothing about flows (the legacy tools write the column directly)
        await ex("UPDATE api_dids SET enabled = false WHERE did = $1", number)
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", number))["flow_id"] == flow["id"]
        await ex("UPDATE api_dids SET voice_url = 'https://app.example.com/v' WHERE did = $1", number)
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", number))["flow_id"] is None
        assert (await call("DELETE", f"/v2/flows/{flow['id']}", headers=H)).status_code == 204
    run(api, go())


# ---------------------------------------------------------------------------
# F3 — the flow routes
# ---------------------------------------------------------------------------

def test_flow_lifecycle(api):
    async def go():
        cid, H = await tenant()
        uid = (await q1("SELECT id, name FROM users WHERE customer_id = $1", cid))

        r = await call("GET", "/v2/flows/templates", headers=H)
        assert r.status_code == 200 and [t["key"] for t in r.json()["data"]] == [
            "blank", "greeting_menu", "forward", "take_message"]
        assert all(set(t) == {"key", "name", "description"} for t in r.json()["data"])
        assert (await call("GET", "/v2/flows", headers=H)).json() == {"data": [], "next_cursor": None}

        # a new flow is a draft made from a template (blank when none is named)
        r = await call("POST", "/v2/flows", headers=H, json={"name": "  Main line  "})
        assert r.status_code == 201, r.text
        flow = r.json()
        fid = flow["id"]
        assert set(flow) == FLOW_KEYS and fid.startswith("FL") and len(fid) == 34
        assert (flow["name"], flow["status"], flow["live_version"], flow["numbers"]) == (
            "Main line", "draft", None, [])
        assert flow["has_unpublished_changes"] is True
        assert [n["id"] for n in flow["graph"]["nodes"]] == ["start"] and flow["graph"]["schema"] == 1
        assert [(i["node_id"], i["code"]) for i in flow["issues"]] == [("start", "nothing_after_start")]
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json() == flow

        # it cannot be published yet: 422 with the issues beside the error
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 422, r.text
        body = r.json()
        assert set(body) == {"error", "issues"} and body["error"]["code"] == "flow_invalid"
        assert set(body["error"]) == {"code", "message", "request_id", "doc_url"}
        assert body["error"]["request_id"] == r.headers["x-request-id"]
        assert [i["code"] for i in body["issues"]] == ["nothing_after_start"]
        assert not await q("SELECT 1 FROM pv_flow_versions v JOIN pv_flows f ON f.id = v.flow_pk "
                           "WHERE f.flow_id = $1", fid)

        # saving keeps the graph exactly, positions and names included, and recompiles the draft
        g1 = copy.deepcopy(HELLO)
        g1["nodes"][1].update(x=412.5, y=-30, label="Greeting")
        g1["viewport"] = {"x": 12, "y": -4.5, "zoom": 0.75}
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": g1, "name": "Front desk"})
        assert r.status_code == 200, r.text
        saved = r.json()
        assert saved["graph"] == g1 and saved["issues"] == [] and saved["name"] == "Front desk"
        assert saved["status"] == "draft" and saved["has_unpublished_changes"] is True
        row = await q1("SELECT draft_ok, draft_plan::text AS plan, draft_hash, updated_by FROM pv_flows "
                       "WHERE flow_id = $1", fid)
        assert row["draft_ok"] and json.loads(row["plan"])["entry"] == "n1" and row["updated_by"] == uid["id"]

        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 200, r.text
        live = r.json()
        assert set(live) == FLOW_KEYS
        assert (live["status"], live["live_version"], live["has_unpublished_changes"]) == ("live", 1, False)
        version = await q1("SELECT v.* , v.plan::text AS plan_text, v.graph::text AS graph_text "
                           "FROM pv_flow_versions v JOIN pv_flows f ON f.id = v.flow_pk "
                           "WHERE f.flow_id = $1", fid)
        assert version["version"] == 1 and version["content_hash"] == row["draft_hash"]
        assert version["compiler_version"] == 1 and version["published_by"] == uid["id"]
        assert json.loads(version["graph_text"]) == g1 and json.loads(version["plan_text"]) == json.loads(row["plan"])

        # publishing what is already live publishes nothing new
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 200 and r.json()["live_version"] == 1
        # moving a block is not a change to what a call does; a new sentence is
        g1["nodes"][1]["x"] = 1
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": g1})
        assert r.json()["has_unpublished_changes"] is False
        g2 = copy.deepcopy(g1)
        g2["nodes"][1]["config"]["text"] = "Hello from version two."
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": g2})
        assert r.json()["has_unpublished_changes"] is True and r.json()["live_version"] == 1
        listed = (await call("GET", "/v2/flows", headers=H)).json()
        assert listed["next_cursor"] is None and len(listed["data"]) == 1
        assert set(listed["data"][0]) == SUMMARY_KEYS and listed["data"][0]["has_unpublished_changes"] is True
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.json()["live_version"] == 2 and r.json()["has_unpublished_changes"] is False

        r = await call("GET", f"/v2/flows/{fid}/versions", headers=H)
        assert r.status_code == 200
        versions = r.json()["data"]
        assert [(v["version"], v["is_live"], v["published_by"]) for v in versions] == [
            (2, True, uid["name"]), (1, False, uid["name"])]
        assert all(set(v) == {"version", "published_at", "published_by", "is_live"} for v in versions)
        assert versions[0]["published_at"].endswith("Z")

        # restore copies the graph into the draft and publishes nothing
        r = await call("POST", f"/v2/flows/{fid}/versions/1/restore", headers=H)
        assert r.status_code == 200, r.text
        restored = r.json()
        assert restored["graph"] == json.loads(version["graph_text"])
        assert (restored["live_version"], restored["has_unpublished_changes"]) == (2, True)
        assert len(await q("SELECT 1 FROM pv_flow_versions v JOIN pv_flows f ON f.id = v.flow_pk "
                           "WHERE f.flow_id = $1", fid)) == 2
        for missing in ("3", "0", "-1", "x", "1e1", "99999999999"):
            r = await call("POST", f"/v2/flows/{fid}/versions/{missing}/restore", headers=H)
            assert r.status_code == 404 and err(r) == "flow_version_not_found", missing

        # a copy is a draft of its own with the same graph
        r = await call("POST", f"/v2/flows/{fid}/duplicate", headers=H)
        assert r.status_code == 201, r.text
        twin = r.json()
        assert twin["id"] != fid and twin["name"] == "Front desk (copy)" and twin["graph"] == restored["graph"]
        assert (twin["status"], twin["live_version"], twin["numbers"]) == ("draft", None, [])
        assert [f["id"] for f in (await call("GET", "/v2/flows", headers=H)).json()["data"]] == [twin["id"], fid]

        # delete is soft; the flow is gone from every route
        r = await call("DELETE", f"/v2/flows/{fid}", headers=H)
        assert r.status_code == 204 and r.content == b""
        assert (await q1("SELECT deleted_at FROM pv_flows WHERE flow_id = $1", fid))["deleted_at"] is not None
        for method, path in (("GET", f"/v2/flows/{fid}"), ("DELETE", f"/v2/flows/{fid}"),
                             ("POST", f"/v2/flows/{fid}/publish"), ("GET", f"/v2/flows/{fid}/versions")):
            r = await call(method, path, headers=H)
            assert r.status_code == 404 and err(r) == "flow_not_found", (method, path)
        assert [f["id"] for f in (await call("GET", "/v2/flows", headers=H)).json()["data"]] == [twin["id"]]

        assert [(a, d.get("version")) for a, d in await audit(fid)] == [
            ("pv_flow_publish", 1), ("pv_flow_publish", 2), ("pv_flow_delete", None)]
        assert all(d["customer_id"] == cid for _, d in await audit(fid))
    run(api, go())


def test_every_template_makes_a_flow(api):
    async def go():
        cid, H = await tenant()
        expected = {"blank": [("start", None, "nothing_after_start")],
                    "greeting_menu": [("forward", "numbers", "required")],
                    "forward": [("forward", "numbers", "required")], "take_message": []}
        for key, issues in expected.items():
            r = await call("POST", "/v2/flows", headers=H, json={"name": key, "template": key})
            assert r.status_code == 201, r.text
            flow = r.json()
            assert [(i["node_id"], i["field"], i["code"]) for i in flow["issues"]] == issues, key
            r = await call("POST", f"/v2/flows/{flow['id']}/publish", headers=H)
            assert r.status_code == (422 if issues else 200), key
        for bad in ("nope", "", 5, ["blank"]):
            r = await call("POST", "/v2/flows", headers=H, json={"name": "x", "template": bad})
            assert r.status_code == 422 and err(r) == "unknown_template", bad
        # the customer value a template needs, given: it publishes
        forward = (await call("GET", "/v2/flows", headers=H)).json()["data"][1]
        g_ = (await call("GET", f"/v2/flows/{forward['id']}", headers=H)).json()["graph"]
        next(n for n in g_["nodes"] if n["id"] == "forward")["config"]["numbers"] = ["+16175550111"]
        assert (await call("PUT", f"/v2/flows/{forward['id']}", headers=H, json={"graph": g_})).json()["issues"] == []
        assert (await call("POST", f"/v2/flows/{forward['id']}/publish", headers=H)).status_code == 200
    run(api, go())


def test_a_save_refuses_only_what_cannot_be_stored(api):
    async def go():
        cid, H = await tenant()
        flow = await mk_flow(H, publish=False)
        fid = flow["id"]
        before = (await q1("SELECT draft_graph::text AS g FROM pv_flows WHERE flow_id = $1", fid))["g"]
        for bad, code in (
            (simple("say", text="hi ${caller_id_number}"), "forbidden_characters"),
            (simple("say", text="line one\nline two"), "forbidden_characters"),
            (simple("say", text="<speak>hi</speak>"), "forbidden_characters"),
            (graph([{"id": "a", "type": "conference", "config": {}}], []), "unknown_type"),
            (graph([node(f"n{i}", "hangup") for i in range(100)], []), "too_large"),
            ({"schema": 1, "nodes": "x", "edges": []}, "bad_shape"),
            ({"nodes": [], "edges": []}, "bad_shape"),
            ([], "bad_shape"), ("graph", "bad_shape"), (7, "bad_shape"),
            (simple("pause", seconds="3"), "bad_shape"),
        ):
            r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": bad})
            assert r.status_code == 422, (code, r.text)
            body = r.json()
            assert set(body) == {"error", "issues"} and body["error"]["code"] == "flow_invalid"
            assert {i["code"] for i in body["issues"]} == {code}, body["issues"]
        assert (await q1("SELECT draft_graph::text AS g FROM pv_flows WHERE flow_id = $1", fid))["g"] == before

        # everything else is kept as a draft, with its problems, and blocks only the publish
        draft = graph(
            [node("f", "forward", numbers=["911", "+19005550111"], caller_id="+16175550999"),
             node("p", "play", url="http://cdn.example.com/a.mp3"), node("s", "say"),
             node("lost", "pause", seconds=99)],
            [edge("start", "next", "f"), edge("f", "unanswered", "p"), edge("p", "next", "s"),
             edge("s", "next", "ghost")])
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": draft})
        assert r.status_code == 200, r.text
        assert r.json()["graph"] == draft
        found = {(i["node_id"], i["field"], i["code"], i["level"]) for i in r.json()["issues"]}
        assert found == {
            ("f", "numbers", "emergency_not_supported", "error"),
            ("f", "numbers", "destination_not_allowed", "error"),
            ("f", "caller_id", "number_not_owned", "error"),
            ("p", "url", "invalid_url", "error"), ("s", "text", "required", "error"),
            ("lost", "seconds", "out_of_range", "error"), ("lost", None, "unreachable", "warning"),
            ("s", "next", "bad_edge", "error")}
        row = await q1("SELECT draft_ok, draft_plan, draft_hash FROM pv_flows WHERE flow_id = $1", fid)
        assert (row["draft_ok"], row["draft_plan"], row["draft_hash"]) == (False, None, None)
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 422 and len(r.json()["issues"]) == 8
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json()["issues"] == r.json()["issues"]

        # request shape
        for body in ({}, {"graph": None}, {"name": ""}, {"name": "x" * 101}, {"name": "a{b}"},
                     {"name": 5}, {"extra": 1}, {"graph": HELLO, "plan": {}}, [], "x"):
            r = await call("PUT", f"/v2/flows/{fid}", headers=H, json=body)
            assert r.status_code == 422 and err(r) == "invalid_request", body
        for body in ({}, {"name": ""}, {"name": " "}, {"name": "x" * 101}, {"name": "a\nb"},
                     {"name": "ok", "graph": HELLO}, {"name": "ok", "compiled": {}}):
            r = await call("POST", "/v2/flows", headers=H, json=body)
            assert r.status_code == 422 and err(r) == "invalid_request", body
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"name": "x" * 100})
        assert r.status_code == 200 and r.json()["name"] == "x" * 100
        # the copy of a flow with the longest name still has a name that fits
        r = await call("POST", f"/v2/flows/{fid}/duplicate", headers=H)
        assert r.status_code == 201 and len(r.json()["name"]) == 100 and r.json()["name"].endswith(" (copy)")
    run(api, go())


def test_what_validation_knows_about_the_customer_is_read_when_it_is_used(api):
    async def go():
        cid, H = await tenant()
        mine = await mk_inventory(cid)
        other, _ = await tenant()
        theirs = await mk_inventory(other)
        reserved = await mk_inventory(cid, "reserved")

        def forward(**config):
            return simple("forward", numbers=["+442071234567"], **config)
        flow = await mk_flow(H, forward(caller_id=mine), publish=False)
        fid = flow["id"]
        assert [i["code"] for i in flow["issues"]] == ["destination_not_allowed"]
        for not_mine in (theirs, reserved, "+16175550199"):
            r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": forward(caller_id=not_mine)})
            assert {i["code"] for i in r.json()["issues"]} == {"destination_not_allowed", "number_not_owned"}
        await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": forward(caller_id=mine)})
        assert (await call("POST", f"/v2/flows/{fid}/publish", headers=H)).status_code == 422

        # international calling is switched on for the account: the same draft is now fine
        await ex("UPDATE customers SET international_calling_enabled = true WHERE id = $1", cid)
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json()["issues"] == []
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 200 and r.json()["live_version"] == 1

        # the number is taken away: a later publish is refused (the live version stays as it was)
        await ex("UPDATE did_inventory SET customer_id = NULL, status = 'available' WHERE did = $1", mine)
        g_ = forward(caller_id=mine, timeout=30)
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": g_})
        assert [i["code"] for i in r.json()["issues"]] == ["number_not_owned"]
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H)
        assert r.status_code == 422 and r.json()["issues"][0]["code"] == "number_not_owned"
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json()["live_version"] == 1
    run(api, go())


def flow_routes(fid):
    return [
        ("GET", "/v2/flows", None), ("GET", "/v2/flows/templates", None),
        ("POST", "/v2/flows", {"name": "x"}),
        ("GET", f"/v2/flows/{fid}", None), ("PUT", f"/v2/flows/{fid}", {"name": "y"}),
        ("POST", f"/v2/flows/{fid}/publish", None), ("POST", f"/v2/flows/{fid}/duplicate", None),
        ("GET", f"/v2/flows/{fid}/versions", None),
        ("POST", f"/v2/flows/{fid}/versions/1/restore", None), ("DELETE", f"/v2/flows/{fid}", None),
    ]


def test_tenant_isolation_on_every_flow_route(api):
    async def go():
        a, HA = await tenant()
        b, HB = await tenant()
        flow = await mk_flow(HA, name="A's flow")
        fid = flow["id"]
        before = await q1("SELECT name, draft_graph::text AS g, live_version, deleted_at, updated_at "
                          "FROM pv_flows WHERE flow_id = $1", fid)
        # another customer: the same 404 as a flow that does not exist, on every route
        for method, path, body in flow_routes(fid):
            if "{" in path or fid not in path:
                continue
            theirs = await call(method, path, headers=HB, json=body)
            missing = await call(method, path.replace(fid, "FL" + "0" * 32), headers=HB, json=body)
            assert theirs.status_code == 404 and err(theirs) == "flow_not_found", (method, path)
            assert missing.status_code == 404 and theirs.json()["error"]["message"] == missing.json()["error"]["message"]
            # naming the customer does not help a tenant: it is ignored
            r = await call(method, path + f"?customer_id={a}", headers=HB, json=body)
            assert r.status_code == 404, (method, path)
        assert await q1("SELECT name, draft_graph::text AS g, live_version, deleted_at, updated_at "
                        "FROM pv_flows WHERE flow_id = $1", fid) == before
        assert (await call("GET", "/v2/flows", headers=HB)).json()["data"] == []
        assert not await q("SELECT 1 FROM pv_flows WHERE customer_id = $1", b)
        for bad in ("FL123", "1", "FL" + "G" * 32, "fl" + "0" * 32, "FL" + "0" * 33):
            r = await call("GET", f"/v2/flows/{bad}", headers=HA)
            assert r.status_code == 404 and err(r) == "flow_not_found", bad

        # a platform administrator names the customer, as on every /v2 route
        ADMIN = admin_headers()
        for method, path, body in flow_routes(fid):
            r = await call(method, path, headers=ADMIN, json=body)
            assert r.status_code == 400 and err(r) == "customer_required", (method, path)
        r = await call("GET", f"/v2/flows/{fid}?customer_id={a}", headers=ADMIN)
        assert r.status_code == 200 and r.json()["name"] == "A's flow"
        r = await call("GET", f"/v2/flows/{fid}?customer_id={b}", headers=ADMIN)
        assert r.status_code == 404 and err(r) == "flow_not_found"
        r = await call("GET", f"/v2/flows?customer_id={b}", headers=ADMIN)
        assert r.json()["data"] == []
        r = await call("POST", f"/v2/flows?customer_id={b}", headers=ADMIN, json={"name": "made by support"})
        assert r.status_code == 201
        assert (await q1("SELECT customer_id FROM pv_flows WHERE flow_id = $1", r.json()["id"]))["customer_id"] == b
        r = await call("GET", "/v2/flows?customer_id=999999", headers=ADMIN)
        assert r.status_code == 404 and err(r) == "customer_not_found"
        # a version published by platform staff does not show their name to the customer
        await call("PUT", f"/v2/flows/{fid}?customer_id={a}", headers=ADMIN, json={"graph": simple("pause", seconds=1)})
        r = await call("POST", f"/v2/flows/{fid}/publish?customer_id={a}", headers=ADMIN)
        assert r.status_code == 200 and r.json()["live_version"] == 2
        versions = (await call("GET", f"/v2/flows/{fid}/versions", headers=HA)).json()["data"]
        assert versions[0]["version"] == 2 and versions[0]["published_by"] is None
        assert versions[1]["published_by"] is not None
    run(api, go())


def test_flow_routes_are_session_only_gated_and_not_in_the_reference(api):
    async def go():
        from pv.app import app as pv_app
        cid, H = await tenant()
        flow = await mk_flow(H)
        fid = flow["id"]
        _, key = await mk_key(cid)                       # a key with every scope
        for method, path, body in flow_routes(fid):
            r = await call(method, path, headers=key_auth(key), json=body)
            assert r.status_code == 403 and err(r) == "session_required", (method, path)
            r = await call(method, path, json=body)
            assert r.status_code == 401 and err(r) == "unauthorized", (method, path)
        assert (await q1("SELECT deleted_at, name FROM pv_flows WHERE flow_id = $1", fid)) == {
            "deleted_at": None, "name": "Main line"}

        # the product gate
        rcf, HR = await tenant("rcf")
        for method, path, body in flow_routes(fid):
            r = await call(method, path, headers=HR, json=body)
            assert r.status_code == 403 and err(r) == "product_not_enabled", (method, path)

        # a read-only login reads and changes nothing
        RO = bearer(await mk_user(cid, "readonly"), "readonly", cid)
        for method, path, body in flow_routes(fid):
            r = await call(method, path, headers=RO, json=body)
            if method == "GET":
                assert r.status_code == 200, (method, path)
            else:
                assert r.status_code == 403 and err(r) == "read_only", (method, path)
        assert len(await q("SELECT 1 FROM pv_flows WHERE customer_id = $1", cid)) == 1

        # portal-only: nothing of it is in the public reference
        spec = json.dumps(pv_app.openapi())
        for word in ("flow", "Flow"):
            assert word not in spec, word
        assert "/v2/calls" in spec and "/v2/numbers" in spec
    run(api, go())


def test_limits(api):
    async def go():
        from pv.flows import store
        cid, H = await tenant()
        for i in range(store.MAX_FLOWS_PER_CUSTOMER):
            await ex("INSERT INTO pv_flows (flow_id, customer_id, name, draft_graph) "
                     "VALUES ('FL' || md5($1::text), $2, $3, '{}'::jsonb)", f"{cid}:{i}", cid, f"flow {i}")
        first = (await call("GET", "/v2/flows?limit=1", headers=H)).json()
        r = await call("POST", "/v2/flows", headers=H, json={"name": "one too many"})
        assert r.status_code == 409 and err(r) == "too_many_flows"
        r = await call("POST", f"/v2/flows/{first['data'][0]['id']}/duplicate", headers=H)
        assert r.status_code == 409 and err(r) == "too_many_flows"
        # a deleted flow frees its place; another customer has their own fifty
        assert (await call("DELETE", f"/v2/flows/{first['data'][0]['id']}", headers=H)).status_code == 204
        assert (await call("POST", "/v2/flows", headers=H, json={"name": "fits again"})).status_code == 201
        _, HO = await tenant()
        assert (await call("POST", "/v2/flows", headers=HO, json={"name": "theirs"})).status_code == 201

        # the list is paged like every /v2 list
        seen, cursor = [], None
        while True:
            page = (await call("GET", "/v2/flows", headers=H,
                               params={"limit": 20, **({"cursor": cursor} if cursor else {})})).json()
            seen += [f["id"] for f in page["data"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert len(seen) == len(set(seen)) == 50
        r = await call("GET", "/v2/flows?cursor=bm9wZQ", headers=H)
        assert r.status_code == 400 and err(r) == "invalid_cursor"

        # a graph larger than a flow may be, and a body larger than the API reads
        fid = seen[0]
        big = simple("say", text="x")
        big["nodes"][1]["config"]["note"] = "y" * (201 * 1024)
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": big})
        assert r.status_code == 422 and r.json()["issues"][0]["code"] == "too_large"
        big["nodes"][1]["config"]["note"] = "y" * (300 * 1024)
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": big})
        assert r.status_code == 413 and err(r) == "body_too_large"
    run(api, go())


# ---------------------------------------------------------------------------
# F4 — the document route
# ---------------------------------------------------------------------------

def test_the_document_route_makes_its_three_checks_and_fails_as_one_404(api, monkeypatch):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        other, HO = await tenant()
        sid, other_sid = await account_sid(cid), await account_sid(other)
        flow = await mk_flow(H, EVERYTHING)
        fid = flow["id"]
        theirs = await mk_flow(HO)
        start = urls.number_url(sid, fid)
        pinned = urls.call_url(sid, fid, 1)
        step = urls.action_url(sid, fid, 1, "menu", "digits", 0)

        # the engine, inside a call of this customer: a document
        r = await fetch(start, sid, From="+13395550123")
        assert [i[0] for i in instructions(r)] in (["Gather"], ["Say", "Say", "Record", "Redirect"])
        assert [i[0] for i in instructions(await fetch(pinned, sid))] in (["Gather"], ["Say", "Say", "Record", "Redirect"])
        assert [i[0] for i in instructions(await fetch(step, sid, Digits="9"))] == ["Redirect"]
        assert [i[0] for i in instructions(await fetch(step, sid, method="GET", Digits="9"))] == ["Redirect"]

        refusals = []

        async def refused(response, why):
            assert response.status_code == 404, (why, response.status_code, response.text)
            assert err(response) == "not_found", why
            body = response.json()["error"]
            refusals.append((body["code"], body["message"], body["doc_url"]))
            assert "Say" not in response.text and "flow" not in response.text.lower()

        # 1. the ingest secret
        for headers in ({}, {"X-Ingest-Secret": ""}, {"X-Ingest-Secret": INGEST_SECRET[:-1]},
                        {"X-Ingest-Secret": INGEST_SECRET + "x"}, H,
                        # the Basic form of the secret is for two FreeSWITCH modules, not this route
                        {"Authorization": "Basic " + __import__("base64").b64encode(
                            f"freeswitch:{INGEST_SECRET}".encode()).decode()},
                        {"X-Ingest-Secret": ("é" * 40).encode()}):
            for url in (start, pinned, step):
                await refused(await fetch(url, sid, headers=headers), ("secret", headers))
        # 2. the signature: tampered, missing, or one that is right for something else
        good = start.rsplit("sig=", 1)[1]
        flipped = good[:-1] + ("0" if good[-1] != "0" else "1")
        for path in (
            f"/v2/flow-doc/{fid}?sig={flipped}", f"/v2/flow-doc/{fid}?sig=", f"/v2/flow-doc/{fid}",
            f"/v2/flow-doc/{fid}?sig={good.upper()}", f"/v2/flow-doc/{fid}?sig={good}x",
            f"/v2/flow-doc/{fid}/1/start?sig={good}",                    # the number's signature on a pinned URL
            f"/v2/flow-doc/{fid}/2/start?sig={urls.signature(sid, fid, 1, 'start')}",        # another version
            f"/v2/flow-doc/{fid}/0/start?sig={urls.signature(sid, fid, 1, 'start')}",        # the draft
            f"/v2/flow-doc/{fid}/1/f?e=dial&a=0&sig={urls.signature(sid, fid, 1, 'menu')}",  # another block
            f"/v2/flow-doc/{fid}/1/menu?e=digits&a=0&sig={urls.signature(sid, theirs['id'], 1, 'menu')}",
            f"/v2/flow-doc/{fid}/1/menu?e=digits&a=0&sig={urls.signature(other_sid, fid, 1, 'menu')}",
            f"/v2/flow-doc/{theirs['id']}?sig={good}",                    # another flow
        ):
            await refused(await fetch(path, sid), ("signature", path))
        # 3. the account: the request must come from a call of the flow's own customer
        for claimed in (other_sid, "", "AC" + "0" * 32, sid.upper(), sid + "0", str(cid)):
            for url in (start, pinned, step):
                await refused(await fetch(url, claimed), ("account", claimed))
                await refused(await fetch(url, claimed, method="GET"), ("account", claimed))
        r = await call("POST", path_of(start), headers=FS, data={"From": "+13395550123"})     # none at all
        await refused(r, "no account")
        # a POST proves the account in its body: the query string is not where the engine puts it
        r = await call("POST", path_of(start) + f"&AccountSid={sid}", headers=FS, data={"AccountSid": other_sid})
        await refused(r, "account in the query of a POST")
        # another customer's flow with that customer's own, correct URL and the caller's account
        await refused(await fetch(urls.number_url(other_sid, theirs["id"]), sid), "another customer's flow")
        # no such flow, not a flow id, a block id that is not one
        for path in (f"/v2/flow-doc/{'FL' + '0' * 32}?sig={good}", f"/v2/flow-doc/nope?sig={good}",
                     f"/v2/flow-doc/{fid}/x/start?sig={good}", f"/v2/flow-doc/{fid}/-1/start?sig={good}",
                     f"/v2/flow-doc/{fid}/1/a.b?sig={good}", f"/v2/flow-doc/{fid}/1/{'n' * 33}?sig={good}"):
            await refused(await fetch(path, sid), ("shape", path))
        # an oversized body is not read
        r = await call("POST", path_of(start), headers=FS, data={"AccountSid": sid, "x": "y" * 20000})
        await refused(r, "body")
        # every refusal is the same answer: nothing says which check failed
        assert len(set(refusals)) == 1 and len(refusals) > 60

        # with no ingest secret configured nothing is served (fail closed)
        monkeypatch.delenv("INGEST_SHARED_SECRET")
        await refused(await fetch(start, sid), "unconfigured")
        await refused(await fetch(start, sid, headers={}), "unconfigured")
        monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)

        # an API key or a session is not what opens it, and is not needed
        _, key = await mk_key(cid)
        await refused(await fetch(start, sid, headers=key_auth(key)), "api key")
        assert (await fetch(start, sid, headers={**FS, "Authorization": "Bearer nonsense"})).status_code == 200
        # other methods are not routes
        assert (await call("PUT", path_of(start), headers=FS)).status_code == 405
        assert (await call("DELETE", path_of(start), headers=FS)).status_code == 405
    run(api, go())


def test_documents_drive_a_whole_call_by_following_only_the_urls_the_server_wrote(api):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        sid = await account_sid(cid)
        mine = await mk_inventory(cid)
        g_ = graph(
            [node("m", "menu", prompt="1 to talk, 2 to leave a message.", repeat=1),
             node("f", "forward", numbers=["+16175550111", "+16175550112"], caller_id=mine,
                  record=True),
             node("r", "message", prompt="After the tone."), node("bye", "say", text="Goodbye.")],
            [edge("start", "next", "m"), edge("m", "1", "f"), edge("m", "2", "r"),
             edge("f", "unanswered", "r"), edge("r", "next", "bye")])
        flow = await mk_flow(H, g_)
        doc = instructions(await fetch(urls.number_url(sid, flow["id"]), sid))
        (tag, gather, _), = doc
        assert tag == "Gather" and gather["action"].startswith(f"{BASE}/v2/flow-doc/{flow['id']}/1/m?e=digits&a=0&sig=")

        # nothing pressed: asked once more (repeat 1), then the call ends
        (tag, again, _), = instructions(await fetch(gather["action"], sid, Digits=""))
        assert tag == "Gather" and "&a=1&" in again["action"]
        assert instructions(await fetch(again["action"], sid, Digits="")) == [("Hangup", {}, "")]

        # 1: the announcement, then both numbers ring at once with the customer's own number shown
        notice, (tag, dial, _) = instructions(await fetch(gather["action"], sid, Digits="1"))
        assert notice == ("Say", {}, "This call may be recorded.")
        assert tag == "Dial" and (dial["callerId"], dial["record"], dial["ringAll"], dial["timeout"]) == (
            mine, "true", "true", "25")
        # answered and ended: the flow ends
        assert instructions(await fetch(dial["action"], sid, DialCallStatus="completed",
                                        DialCallSid="CA" + "1" * 32)) == [("Hangup", {}, "")]
        # nobody answered, every target refused (failed, no DialCallSid), cancelled, or no status at all
        for fields in ({"DialCallStatus": "no-answer"}, {"DialCallStatus": "busy"},
                       {"DialCallStatus": "failed"}, {"DialCallStatus": "canceled"}, {}):
            say, record, redirect = instructions(await fetch(dial["action"], sid, **fields))
            assert say == ("Say", {}, "After the tone.") and record[0] == "Record", fields
        # the recording was taken (the action) or nothing was recorded (the redirect): the same place
        assert redirect == ("Redirect", {"method": "POST"}, record[1]["action"])
        for url in (record[1]["action"], redirect[2]):
            assert instructions(await fetch(url, sid, RecordingSid="RE" + "1" * 32)) == [
                ("Say", {}, "Goodbye."), ("Hangup", {}, "")]
        # every URL the server wrote is absolute, on the platform base, signed, and pinned to version 1
        for url in (gather["action"], again["action"], dial["action"], record[1]["action"]):
            assert url.startswith(f"{BASE}/v2/flow-doc/{flow['id']}/1/") and "sig=" in url
    run(api, go())


def test_a_trusted_request_that_cannot_be_answered_gets_the_safe_failure_document(api):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        sid = await account_sid(cid)
        flow = await mk_flow(H, EVERYTHING)
        fid = flow["id"]

        def step(version, block, query=""):
            return f"/v2/flow-doc/{fid}/{version}/{block}?{query}sig={urls.signature(sid, fid, version, block)}"
        for path, fields in (
            (step(1, "ghost"), {}),                                   # a block the version does not have
            (step(7, "start"), {}),                                   # a version that was never published
            (step(1, "menu", "e=dial&a=0&"), {}),                     # an event the block does not report
            (step(1, "menu", "e=teleport&a=0&"), {}),
            (step(1, "f", "e=digits&a=0&"), {"Digits": "1"}),
            (step(1, "start", "e=digits&a=0&"), {}),
        ):
            assert is_safe_failure(await fetch(path, sid, **fields)), path
        # a wild attempt counter never loops: it is past every repeat
        for a in ("999", "-1", "x", "1e9", ""):
            r = await fetch(step(1, "menu", f"e=digits&a={a}&"), sid, Digits="")
            assert instructions(r) == [("Hangup", {}, "")], a
        # a plan this code cannot run (written by something else, or damaged)
        await ex("UPDATE pv_flows SET draft_plan = '{\"plan\": 1, \"entry\": \"a\", \"nodes\": {\"a\": "
                 "{\"type\": \"say\", \"text\": \"x\", \"voice\": \"default\", \"next\": \"a\"}}}'::jsonb "
                 "WHERE flow_id = $1", fid)
        assert is_safe_failure(await fetch(step(0, "start"), sid))
        await ex("UPDATE pv_flows SET draft_plan = '[]'::jsonb WHERE flow_id = $1", fid)
        assert is_safe_failure(await fetch(step(0, "start"), sid))
        # a draft with an error has no plan
        await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": simple("say")})
        assert is_safe_failure(await fetch(step(0, "start"), sid))
        # the live version is untouched by any of that
        assert not is_safe_failure(await fetch(urls.number_url(sid, fid), sid))
    run(api, go())


def test_a_call_keeps_the_version_it_started_on_across_an_edit(api):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        sid = await account_sid(cid)

        def version(words):
            return graph([node("m", "menu", prompt=f"{words} menu."), node("s", "say", text=f"{words} answer.")],
                         [edge("start", "next", "m"), edge("m", "1", "s")])
        flow = await mk_flow(H, version("First"))
        fid = flow["id"]
        number_url = urls.number_url(sid, fid)

        # a call arrives: the number's URL names no version; the server pins the live one in what it emits
        (_, first_call, _), = instructions(await fetch(number_url, sid))
        assert f"/{fid}/1/m?" in first_call["action"]

        # while that call is at the menu, the flow is edited and published again
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": version("Second")})
        assert r.status_code == 200
        # (saved but not published: the next call still starts on version 1)
        assert f"/{fid}/1/m?" in instructions(await fetch(number_url, sid))[0][1]["action"]
        assert (await call("POST", f"/v2/flows/{fid}/publish", headers=H)).json()["live_version"] == 2

        # the call in progress presses 1: it hears version 1
        assert instructions(await fetch(first_call["action"], sid, Digits="1"))[0][2] == "First answer."
        # the number's URL did not change, and a new call starts on version 2
        assert (await q1("SELECT draft_hash FROM pv_flows WHERE flow_id = $1", fid)) is not None
        (_, second_call, _), = instructions(await fetch(number_url, sid))
        assert f"/{fid}/2/m?" in second_call["action"]
        assert instructions(await fetch(second_call["action"], sid, Digits="1"))[0][2] == "Second answer."
        # and the first call, still going, keeps hearing version 1
        assert instructions(await fetch(first_call["action"], sid, Digits="1"))[0][2] == "First answer."

        # the draft is version 0: it follows every save, which is what the builder's test call is for
        draft_url = urls.call_url(sid, fid, 0)
        await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": version("Third")})
        (_, draft_call, _), = instructions(await fetch(draft_url, sid))
        assert f"/{fid}/0/m?" in draft_call["action"]
        assert instructions(await fetch(draft_call["action"], sid, Digits="1"))[0][2] == "Third answer."
        assert instructions(await fetch(second_call["action"], sid, Digits="1"))[0][2] == "Second answer."

        # the flow is deleted while calls are still on it: they finish on their version;
        # nothing new starts, and the draft is gone
        assert (await call("DELETE", f"/v2/flows/{fid}", headers=H)).status_code == 204
        assert instructions(await fetch(first_call["action"], sid, Digits="1"))[0][2] == "First answer."
        assert instructions(await fetch(second_call["action"], sid, Digits="1"))[0][2] == "Second answer."
        assert is_safe_failure(await fetch(number_url, sid))
        assert is_safe_failure(await fetch(draft_call["action"], sid, Digits="1"))
    run(api, go())


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

def test_attach_detach_and_delete_in_use(api):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        other, HO = await tenant()
        sid = await account_sid(cid)
        flow = await mk_flow(H, name="Front desk")
        fid = flow["id"]
        draft = await mk_flow(H, name="Not ready", publish=False)
        theirs = await mk_flow(HO, name="Theirs")
        number = await mk_inventory(cid)

        for body, status, code in (
            ({"did": number, "flow_id": draft["id"]}, 409, "flow_not_published"),
            ({"did": number, "flow_id": theirs["id"]}, 404, "flow_not_found"),        # cross-customer
            ({"did": number, "flow_id": "FL" + "0" * 32}, 404, "flow_not_found"),
            ({"did": number, "flow_id": "nope"}, 404, "flow_not_found"),
            ({"did": number, "flow_id": fid, "voice_url": "https://app.example.com/v"}, 422, "invalid_request"),
            ({"did": number}, 422, "invalid_request"),
            ({"did": number, "flow_id": 5}, 422, "invalid_request"),
        ):
            r = await call("POST", "/v2/numbers", headers=H, json=body)
            assert r.status_code == status and err(r) == code, (body, r.text)
        assert not await q("SELECT 1 FROM api_dids WHERE did = $1", number)

        r = await call("POST", "/v2/numbers", headers=H,
                       json={"did": number, "flow_id": fid, "voice_method": "GET"})
        assert r.status_code == 201, r.text
        attached = r.json()
        assert attached["flow"] == {"id": fid, "name": "Front desk"} and attached["voice_url"] is None
        assert attached["voice_method"] == "POST"                 # a flow's documents are always POSTed for
        # what the engine reads is the flow's document URL, with no version in it
        row = await q1("SELECT n.voice_url, n.voice_method, a.flow_id FROM pv_fs_number n JOIN api_dids a USING (did) "
                       "WHERE did = $1", number)
        assert row["voice_url"] == urls.number_url(sid, fid) == f"{BASE}/v2/flow-doc/{fid}?sig=" + row["voice_url"][-64:]
        # no answer a customer reads shows that address
        for r in (await call("GET", f"/v2/numbers/{number}", headers=H), await call("GET", "/v2/numbers", headers=H),
                  await call("GET", f"/v1/api-dids/{number}", headers=H), await call("GET", "/v1/api-dids", headers=H)):
            assert r.status_code == 200 and "flow-doc" not in r.text and "sig=" not in r.text, r.url
        assert (await call("GET", f"/v2/numbers/{number}", headers=H)).json()["flow"]["id"] == fid
        assert (await call("GET", "/v2/numbers", headers=H)).json()["data"][0]["flow"] == attached["flow"]
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json()["numbers"] == [number]
        assert (await call("GET", "/v2/flows", headers=H)).json()["data"][1]["numbers"] == [number]

        # in use: it cannot be deleted
        r = await call("DELETE", f"/v2/flows/{fid}", headers=H)
        assert r.status_code == 409 and err(r) == "flow_in_use"
        assert (await q1("SELECT deleted_at FROM pv_flows WHERE flow_id = $1", fid))["deleted_at"] is None

        # other settings change without touching the flow
        r = await call("PATCH", f"/v2/numbers/{number}", headers=H,
                       json={"enabled": False, "status_callback": "https://app.example.com/cb", "voice_method": "GET"})
        assert r.status_code == 200 and r.json()["flow"]["id"] == fid and r.json()["enabled"] is False
        assert r.json()["voice_method"] == "POST" and r.json()["voice_url"] is None
        for body, status, code in (
            ({"flow_id": fid, "voice_url": "https://app.example.com/v"}, 422, "invalid_request"),
            ({"flow_id": None}, 422, "invalid_request"),
            ({"flow_id": draft["id"]}, 409, "flow_not_published"),
            ({"flow_id": theirs["id"]}, 404, "flow_not_found"),
        ):
            r = await call("PATCH", f"/v2/numbers/{number}", headers=H, json=body)
            assert r.status_code == status and err(r) == code, body
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", number))["flow_id"] == fid

        # the customer's own server instead: the flow is let go
        r = await call("PATCH", f"/v2/numbers/{number}", headers=H, json={"voice_url": "https://app.example.com/v"})
        assert r.status_code == 200 and r.json()["flow"] is None
        assert r.json()["voice_url"] == "https://app.example.com/v"
        assert (await call("GET", f"/v2/flows/{fid}", headers=H)).json()["numbers"] == []
        # ... and back, by an API key this time (numbers:write is enough to point a number at a flow)
        _, key = await mk_key(cid, ["numbers:write"])
        key_id = (await q1("SELECT id FROM pv_api_keys WHERE customer_id = $1", cid))["id"]
        r = await call("PATCH", f"/v2/numbers/{number}", headers=key_auth(key), json={"flow_id": fid})
        assert r.status_code == 200 and r.json()["flow"] == {"id": fid, "name": "Front desk"}
        assert r.json()["voice_url"] is None
        # a second flow takes the number over
        second = await mk_flow(H, name="After hours")
        r = await call("PATCH", f"/v2/numbers/{number}", headers=H, json={"flow_id": second["id"]})
        assert r.json()["flow"] == {"id": second["id"], "name": "After hours"}
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", number))["voice_url"] == urls.number_url(sid, second["id"])
        assert (await call("DELETE", f"/v2/flows/{fid}", headers=H)).status_code == 204
        # detaching the number frees the last flow
        assert (await call("DELETE", f"/v2/flows/{second['id']}", headers=H)).status_code == 409
        assert (await call("DELETE", f"/v2/numbers/{number}", headers=H)).status_code == 200
        assert (await call("DELETE", f"/v2/flows/{second['id']}", headers=H)).status_code == 204

        user = (await q1("SELECT id FROM users WHERE customer_id = $1 AND role = 'user'", cid))["id"]
        first_log = await audit(fid)
        assert [a for a, _ in first_log] == ["pv_flow_publish", "pv_flow_attach", "pv_flow_detach",
                                             "pv_flow_attach", "pv_flow_detach", "pv_flow_delete"]
        assert all(d.get("did") == number for a, d in first_log if a in ("pv_flow_attach", "pv_flow_detach"))
        assert first_log[3][1]["key_id"] == key_id                      # the key's attach names the key
        actors = [r["actor_user_id"] for r in await q(
            "SELECT actor_user_id FROM admin_audit_log WHERE target_id = $1 ORDER BY id", fid)]
        assert actors == [user, user, user, None, user, user]
        assert [a for a, _ in await audit(second["id"])] == [
            "pv_flow_publish", "pv_flow_attach", "pv_flow_detach", "pv_flow_delete"]
        # another customer's number can never be pointed at this customer's flow, nor the reverse
        their_number = await mk_number(other)
        third = await mk_flow(H, name="Third")
        r = await call("PATCH", f"/v2/numbers/{their_number}", headers=H, json={"flow_id": third["id"]})
        assert r.status_code == 404 and err(r) == "number_not_found"
        r = await call("PATCH", f"/v2/numbers/{their_number}", headers=HO, json={"flow_id": third["id"]})
        assert r.status_code == 404 and err(r) == "flow_not_found"
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", their_number))["flow_id"] is None
    run(api, go())


def test_nobody_sets_a_flow_document_url_by_hand(api, switch):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        sid = await account_sid(cid)
        flow = await mk_flow(H)
        number = await mk_number(cid)
        free = await mk_inventory(cid)
        own = [urls.number_url(sid, flow["id"]), urls.call_url(sid, flow["id"], 1),
               urls.action_url(sid, flow["id"], 1, "n1", "digits", 0),
               f"{BASE}/v2/flow-doc/{flow['id']}", "https://app.example.com/v2/flow-doc/x"]
        ADMIN = admin_headers()
        for url in own:
            for headers, suffix in ((H, ""), (ADMIN, f"?customer_id={cid}")):
                for method, path, body in (
                    ("POST", "/v2/numbers", {"did": free, "voice_url": url}),
                    ("POST", "/v2/numbers", {"did": free, "voice_url": "https://app.example.com/v", "fallback_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"voice_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"fallback_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"status_callback": url}),
                    ("POST", "/v2/calls", call_body(number, url=url)),
                    ("POST", "/v2/calls", call_body(number, fallback_url=url)),
                    ("POST", "/v2/calls", call_body(number, status_callback=url)),
                ):
                    r = await call(method, path + suffix, headers=headers, json=body)
                    assert r.status_code == 422 and err(r) == "invalid_url", (url, method, path, r.text)
            for method, path, body in (("POST", "/v1/api-dids", {"customer_id": cid, "did": free, "voice_url": url}),
                                       ("PUT", f"/v1/api-dids/{number}", {"voice_url": url})):
                r = await call(method, path, headers=H, json=body)
                assert r.status_code == 422, (url, method, r.text)
        row = await q1("SELECT voice_url, fallback_url, status_callback, flow_id FROM api_dids WHERE did = $1", number)
        assert row == {"voice_url": "https://app.example.com/voice", "fallback_url": None,
                       "status_callback": None, "flow_id": None}
        assert not await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)
        # a live call cannot be redirected to one either
        sid_call = new_sid()
        await apply(ev(sid_call, cid, "call.initiated", {"direction": "inbound", "from": "+12125550111", "to": number}))
        await apply(ev(sid_call, cid, "call.answered"))
        r = await call("POST", f"/v2/calls/{sid_call}/actions", headers=H, json={"action": "redirect", "url": own[0]})
        assert r.status_code == 422 and err(r) == "invalid_url"
    run(api, go())


def test_the_legacy_number_routes_keep_the_flow_columns_in_step(api):
    async def go():
        cid, H = await tenant()
        flow = await mk_flow(H)
        number = await mk_inventory(cid)
        assert (await call("POST", "/v2/numbers", headers=H, json={"did": number, "flow_id": flow["id"]})).status_code == 201
        r = await call("GET", f"/v1/api-dids/{number}", headers=H)
        assert r.status_code == 200 and r.json()["voice_url"] is None
        assert all(n["voice_url"] is None for n in (await call("GET", "/v1/api-dids", headers=H)).json())
        # changing something else there leaves the flow; a new voice URL lets it go
        r = await call("PUT", f"/v1/api-dids/{number}", headers=H, json={"enabled": False})
        assert r.status_code == 200 and r.json()["voice_url"] is None
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", number))["flow_id"] == flow["id"]
        r = await call("PUT", f"/v1/api-dids/{number}", headers=H, json={"voice_url": "https://app.example.com/v"})
        assert r.status_code == 200 and r.json()["voice_url"] == "https://app.example.com/v"
        assert (await q1("SELECT flow_id FROM api_dids WHERE did = $1", number))["flow_id"] is None
        assert (await call("GET", f"/v2/numbers/{number}", headers=H)).json()["flow"] is None
    run(api, go())


def test_stored_flow_urls_are_rebuilt_from_the_flow_id_at_startup(api, switch, monkeypatch):
    async def go():
        from pv.flows import store, urls
        cid, H = await tenant()
        sid = await account_sid(cid)
        flow = await mk_flow(H)
        fid = flow["id"]
        number = await mk_inventory(cid)
        await call("POST", "/v2/numbers", headers=H, json={"did": number, "flow_id": fid})
        plain = await mk_number(cid)
        placed = (await call("POST", "/v2/calls", headers=H, json={"from": number, "to": "+16175550199", "flow_id": fid})).json()
        started = (await call("POST", "/v2/calls", headers=H, json={"from": number, "to": "+16175550198", "flow_id": fid})).json()
        await apply(ev(started["call_sid"], cid, "call.initiated", {"node": "fs-1"}))
        assert await store.rebuild_voice_urls() == 0                      # nothing to do: idempotent

        monkeypatch.setenv("FS_API_BASE_URL", "http://10.0.0.9:9000")
        assert await store.rebuild_voice_urls() >= 2      # (other tests' rows in this database move too)
        row = await q1("SELECT voice_url, flow_id FROM api_dids WHERE did = $1", number)
        assert row == {"voice_url": urls.number_url(sid, fid), "flow_id": fid}
        assert row["voice_url"].startswith("http://10.0.0.9:9000/v2/flow-doc/")
        assert (await q1("SELECT voice_url FROM pv_calls WHERE call_sid = $1", placed["call_sid"]))["voice_url"] == urls.call_url(sid, fid, 1)
        # a call that already left the queue has fetched its first document: it is left alone
        assert (await q1("SELECT voice_url FROM pv_calls WHERE call_sid = $1", started["call_sid"]))["voice_url"].startswith(BASE)
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", plain))["voice_url"] == "https://app.example.com/voice"
        assert await store.rebuild_voice_urls() == 0
        # the signature does not depend on the base: the rebuilt URL opens the same document
        path = row["voice_url"][len("http://10.0.0.9:9000"):]
        assert (await fetch(path, sid)).status_code == 200
        # and the customer still reads no address at all
        assert (await call("GET", f"/v2/numbers/{number}", headers=H)).json()["voice_url"] is None
    run(api, go())


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

def test_placing_a_call_with_a_flow(api, switch):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        other, HO = await tenant()
        sid = await account_sid(cid)
        number = await mk_number(cid)
        flow = await mk_flow(H, name="Reminder")
        fid = flow["id"]
        draft = await mk_flow(H, name="Unpublished", publish=False)            # a good draft, never published
        broken = await mk_flow(H, simple("say"), name="Broken", publish=False)
        theirs = await mk_flow(HO)

        def body(**over):
            return {"from": number, "to": "+16175550199", **over}

        r = await call("POST", "/v2/calls", headers=H, json=body(flow_id=fid, method="GET"))
        assert r.status_code == 201, r.text
        placed = r.json()
        assert placed["flow"] == {"id": fid, "name": "Reminder", "version": 1}
        assert placed["voice_url"] is None and placed["status"] == "queued" and placed["voice_method"] == "POST"
        row = await q1("SELECT c.voice_url, c.voice_method, p.flow_id, p.flow_version FROM pv_fs_call c "
                       "JOIN pv_calls p USING (call_sid) WHERE call_sid = $1", placed["call_sid"])
        assert row == {"voice_url": urls.call_url(sid, fid, 1), "voice_method": "POST", "flow_id": fid, "flow_version": 1}
        assert f"/v2/flow-doc/{fid}/1/start?sig=" in row["voice_url"]
        # the engine can fetch exactly that
        assert instructions(await fetch(row["voice_url"], sid, Direction="outbound-api"))[0][2] == "Hello from version one."

        # an API key may place a call with a published flow
        _, key = await mk_key(cid, ["calls:write", "calls:read"])
        r = await call("POST", "/v2/calls", headers=key_auth(key), json=body(flow_id=fid))
        assert r.status_code == 201 and r.json()["flow"]["version"] == 1

        # the builder's test call runs the draft: version 0, a signed-in user only
        r = await call("POST", "/v2/calls", headers=H, json=body(flow_id=draft["id"], flow_draft=True))
        assert r.status_code == 201, r.text
        assert r.json()["flow"] == {"id": draft["id"], "name": "Unpublished", "version": 0}
        assert f"/v2/flow-doc/{draft['id']}/0/start?sig=" in (await q1(
            "SELECT voice_url FROM pv_calls WHERE call_sid = $1", r.json()["call_sid"]))["voice_url"]
        r = await call("POST", "/v2/calls", headers=H, json=body(flow_id=fid, flow_draft=True))
        assert r.status_code == 201 and r.json()["flow"]["version"] == 0     # the draft of a live flow
        r = await call("POST", "/v2/calls", headers=key_auth(key), json=body(flow_id=fid, flow_draft=True))
        assert r.status_code == 403 and err(r) == "session_required"

        before = len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid))
        for over, status, code in (
            ({"flow_id": draft["id"]}, 409, "flow_not_published"),
            ({"flow_id": theirs["id"]}, 404, "flow_not_found"),                    # cross-customer
            ({"flow_id": theirs["id"], "flow_draft": True}, 404, "flow_not_found"),
            ({"flow_id": "FL" + "0" * 32}, 404, "flow_not_found"),
            ({"flow_id": "x"}, 404, "flow_not_found"),
            ({"flow_id": fid, "url": "https://app.example.com/voice"}, 422, "invalid_request"),
            ({}, 422, "invalid_request"),
            ({"url": "https://app.example.com/voice", "flow_draft": True}, 422, "invalid_request"),
            ({"flow_id": 5}, 422, "invalid_request"),
            ({"flow_id": fid, "flow_draft": "yes please"}, 422, "invalid_request"),
        ):
            r = await call("POST", "/v2/calls", headers=H, json=body(**over))
            assert r.status_code == status and err(r) == code, (over, r.text)
        # a draft with an error cannot be test-called: the issues say why
        r = await call("POST", "/v2/calls", headers=H, json=body(flow_id=broken["id"], flow_draft=True))
        assert r.status_code == 422 and r.json()["error"]["code"] == "flow_invalid"
        assert [(i["node_id"], i["code"]) for i in r.json()["issues"]] == [("n1", "required")]
        # the other checks still come first and still apply
        r = await call("POST", "/v2/calls", headers=H, json=body(flow_id=fid, to="911"))
        assert r.status_code == 422 and err(r) == "emergency_not_supported"
        r = await call("POST", "/v2/calls", headers=HO, json=body(flow_id=theirs["id"]))
        assert r.status_code == 422 and err(r) == "invalid_from_number"          # A's number is not B's
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == before

        # reads
        r = await call("GET", f"/v2/calls/{placed['call_sid']}", headers=H)
        assert r.json()["flow"] == placed["flow"] and r.json()["voice_url"] is None
        listed = (await call("GET", "/v2/calls", headers=H)).json()["data"]
        assert {c["flow"]["id"] for c in listed} == {fid, draft["id"]} and all(c["voice_url"] is None for c in listed)
        assert "flow-doc" not in json.dumps(listed) and "sig=" not in json.dumps(listed)
        # a call placed the ordinary way has no flow and shows its own URL
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
        assert r.json()["flow"] is None and r.json()["voice_url"] == "https://app.example.com/voice"
        # a deleted flow's calls still say which flow they ran
        for extra in (draft, broken):
            await call("DELETE", f"/v2/flows/{extra['id']}", headers=H)
        r = await call("GET", "/v2/calls", headers=H)
        assert {(c["flow"] or {}).get("name") for c in r.json()["data"]} == {"Reminder", "Unpublished", None}
    run(api, go())


def test_an_inbound_call_to_a_flow_number_names_the_flow_and_shows_no_platform_address(api):
    async def go():
        from pv.flows import urls
        cid, H = await tenant()
        sid = await account_sid(cid)
        flow = await mk_flow(H, name="Front desk")
        fid = flow["id"]
        number = await mk_inventory(cid)
        await call("POST", "/v2/numbers", headers=H, json={"did": number, "flow_id": fid})
        start = urls.number_url(sid, fid)
        step = urls.action_url(sid, fid, 1, "n1", "digits", 0)

        # what the engine reports while it runs the call
        call_sid = new_sid()
        await apply(ev(call_sid, cid, "call.initiated", {
            "direction": "inbound", "from": "+12125550111", "to": number, "number_did": number,
            "voice_url": start, "node": "fs-1"}))
        await apply(ev(call_sid, cid, "fetch", {"purpose": "voice", "url": start, "method": "POST",
                                                "status_code": 200, "signed": True}))
        await apply(ev(call_sid, cid, "verb", {"index": 1, "name": "Gather",
                                               "attrs": {"action": step, "numDigits": "1"}}))
        await apply(ev(call_sid, cid, "fetch", {"purpose": "action", "url": step, "status_code": 200}))
        await apply(ev(call_sid, cid, "fetch", {"purpose": "redirect", "url": "https://app.example.com/next",
                                                "status_code": 200}))

        r = await call("GET", f"/v2/calls/{call_sid}", headers=H)
        assert r.status_code == 200
        assert r.json()["flow"] == {"id": fid, "name": "Front desk", "version": 1}
        assert r.json()["voice_url"] is None and r.json()["number_did"] == number
        r = await call("GET", f"/v2/calls/{call_sid}/events", headers=H)
        assert r.status_code == 200
        events = r.json()["data"]
        assert [e["type"] for e in events] == ["call.initiated", "fetch", "verb", "fetch", "fetch"]
        for text in (r.text, (await call("GET", "/v2/calls", headers=H)).text):
            assert "flow-doc" not in text and "sig=" not in text and "127.0.0.1" not in text
        # where a platform address would be: nothing, and the flow instead
        assert events[0]["detail"]["voice_url"] is None and events[0]["detail"]["flow"] == {"id": fid}
        assert events[1]["detail"] == {"purpose": "voice", "url": None, "method": "POST", "status_code": 200,
                                       "signed": True, "flow": {"id": fid}}
        assert events[2]["detail"]["attrs"] == {"action": None, "numDigits": "1"}
        assert events[3]["detail"]["url"] is None
        # the customer's own server, reached by a hand-off, is theirs to see
        assert events[4]["detail"] == {"purpose": "redirect", "url": "https://app.example.com/next",
                                       "status_code": 200}
        # an API key reads the same
        _, key = await mk_key(cid, ["calls:read"])
        assert (await call("GET", f"/v2/calls/{call_sid}/events", headers=key_auth(key))).json()["data"] == events
        # the timeline as it is stored is unchanged: the redaction is at the door
        stored = await q1("SELECT detail->>'url' AS url FROM pv_call_events WHERE call_sid = $1 AND type = 'fetch' "
                          "ORDER BY seq LIMIT 1", call_sid)
        assert stored["url"] == start
    run(api, go())


# ---------------------------------------------------------------------------
# F6 — security fixes to what existed
# ---------------------------------------------------------------------------

async def legacy_flow(H, customer_id, config=None) -> int:
    config = config or {"nodes": [{"type": "say", "config": {"text": "Legacy hello."}},
                                  {"type": "gather", "id": "g1", "config": {"numDigits": 1},
                                   "branches": {"1": [{"type": "say", "config": {"text": "One."}}]}}]}
    r = await call("POST", "/v1/ivr", headers=H, json={"customer_id": customer_id, "name": "L", "flow_config": config})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_f6_the_legacy_webhook_serves_a_flow_only_inside_its_own_customers_calls(api):
    async def go():
        a, HA = await tenant()
        b, HB = await tenant()
        sid_a, sid_b = await account_sid(a), await account_sid(b)
        fid = await legacy_flow(HA, a)

        r = await call("POST", f"/v1/ivr/webhook/{fid}", headers=FS, data={"AccountSid": sid_a, "From": "+12125550111"})
        assert r.status_code == 200 and "Legacy hello." in r.text
        # the action the server wrote for its own gather still works (it carries the account like every fetch)
        assert f'action="/ivr/webhook/{fid}?gather_id=g1"' in r.text
        r = await call("POST", f"/v1/ivr/webhook/{fid}?gather_id=g1", headers=FS, data={"AccountSid": sid_a, "Digits": "1"})
        assert r.status_code == 200 and "One." in r.text
        r = await call("GET", f"/v1/ivr/webhook/{fid}", headers=FS, params={"AccountSid": sid_a})
        assert r.status_code == 200 and "Legacy hello." in r.text
        r = await call("GET", f"/ivr/webhook/{fid}", headers=FS, params={"AccountSid": sid_a, "gather_id": "g1", "Digits": "1"})
        assert r.status_code == 200 and "One." in r.text

        # another customer's call (their number pointed at this flow's URL), or no account at all
        for claimed in (sid_b, None, "", "AC" + "0" * 32, sid_a.upper(), str(a), sid_a + " "):
            data = {} if claimed is None else {"AccountSid": claimed}
            for r in (await call("POST", f"/v1/ivr/webhook/{fid}", headers=FS, data={**data, "Digits": "1"}),
                      await call("POST", f"/ivr/webhook/{fid}?gather_id=g1", headers=FS, data=data),
                      await call("GET", f"/v1/ivr/webhook/{fid}", headers=FS, params=data),
                      await call("GET", f"/ivr/webhook/{fid}", headers=FS, params={**data, "Digits": "1"})):
                assert r.status_code == 404 and "Legacy" not in r.text and "One." not in r.text, claimed
        # the same 404 as a flow that does not exist
        r = await call("POST", "/v1/ivr/webhook/99999999", headers=FS, data={"AccountSid": sid_a})
        assert r.status_code == 404
        # the ingest secret is still required first
        r = await call("POST", f"/v1/ivr/webhook/{fid}", data={"AccountSid": sid_a})
        assert r.status_code == 401
    run(api, go())


def test_f6_legacy_flows_are_checked_when_saved_and_again_when_rendered(api):
    async def go():
        cid, H = await tenant()
        sid = await account_sid(cid)
        good = await legacy_flow(H, cid)
        for config, needle in (
            ({"nodes": [{"type": "redirect", "config": {"url": "/ivr/webhook/1"}}]}, "relative"),
            ({"nodes": [{"type": "redirect", "config": {"url": f"{BASE}/voicemail/pin/verify"}}]}, "internal"),
            ({"nodes": [{"type": "redirect", "config": {"url": f"{BASE}/ivr/webhook/{good}"}}]}, "internal"),
            ({"nodes": [{"type": "dial", "config": {"number": "+16175550101", "action": "https://10.0.0.8/x"}}]}, "public"),
            ({"nodes": [{"type": "dial", "config": {"number": "911"}}]}, "emergency"),
            ({"nodes": [{"type": "dial", "config": {"number": "+19005550111"}}]}, "Premium"),
            ({"nodes": [{"type": "dial", "config": {"number": "+442071234567"}}]}, "nternational"),
            ({"nodes": [{"type": "gather", "config": {"numDigits": 99}}]}, "between"),
            ({"nodes": [{"type": "dial", "config": {"number": "+16175550101", "timeout": "soon"}}]}, "whole number"),
        ):
            for r in (await call("POST", "/v1/ivr", headers=H, json={"customer_id": cid, "name": "x", "flow_config": config}),
                      await call("PUT", f"/v1/ivr/{good}", headers=H, json={"flow_config": config})):
                assert r.status_code == 422 and needle in r.json()["detail"], (config, r.text)
        # international calling switched on for the account: that destination may now be saved
        await ex("UPDATE customers SET international_calling_enabled = true WHERE id = $1", cid)
        abroad = {"nodes": [{"type": "dial", "config": {"number": "+442071234567", "timeout": "20"}}]}
        r = await call("PUT", f"/v1/ivr/{good}", headers=H, json={"flow_config": abroad})
        assert r.status_code == 200, r.text
        r = await call("POST", f"/v1/ivr/webhook/{good}", headers=FS, data={"AccountSid": sid})
        assert r.status_code == 200 and "<Number>+442071234567</Number>" in r.text and 'timeout="20"' in r.text

        # rows written before these checks existed are not rendered
        for stored in (
            {"nodes": [{"type": "redirect", "config": {"url": "/voicemail/pin/verify"}}]},
            {"nodes": [{"type": "redirect", "config": {"url": f"{BASE}/recordings/ingest"}}]},
            {"nodes": [{"type": "play", "config": {"url": "https://169.254.169.254/latest/a.wav"}}]},
            {"nodes": [{"type": "dial", "config": {"number": "911"}}]},
            {"nodes": [{"type": "pause", "config": {"length": "9999999"}}]},
            {"nodes": [{"type": "gather", "config": {}, "branches": {"1": [
                {"type": "record", "config": {"action": "/recordings/ingest"}}]}}]},
        ):
            await ex("UPDATE ivr_flows SET flow_config = $1::jsonb WHERE id = $2", json.dumps(stored), good)
            for r in (await call("POST", f"/v1/ivr/webhook/{good}", headers=FS, data={"AccountSid": sid}),
                      await call("GET", f"/v1/ivr/webhook/{good}", headers=FS, params={"AccountSid": sid}),
                      await call("POST", f"/v1/ivr/webhook/{good}", headers=FS, data={"AccountSid": sid, "Digits": "1"})):
                assert r.status_code == 200 and "<Hangup" in r.text, stored
                for leak in ("Redirect", "Play", "Dial", "Record", "Pause", "ingest", "verify"):
                    assert leak not in r.text, (stored, leak)
    run(api, go())


def test_f6_only_the_exact_own_hosted_flow_url_is_accepted_as_a_platform_address(api, switch):
    """The write-time URL check used to find `/ivr/webhook/<id>` anywhere at
    the end of the URL, so `…/<any path>?x=/ivr/webhook/<own id>` passed and
    the engine would have fetched any path of this API with the ingest secret
    attached."""
    async def go():
        a, HA = await tenant()
        b, HB = await tenant()
        mine = await legacy_flow(HA, a)
        theirs = await legacy_flow(HB, b)
        number = await mk_number(a)
        free = await mk_inventory(a)
        live = new_sid()
        await apply(ev(live, a, "call.initiated", {"direction": "inbound", "from": "+12125550111", "to": number}))
        await apply(ev(live, a, "call.answered"))
        ADMIN = admin_headers()

        bad = [
            f"{BASE}/voicemail/pin/verify?x=/ivr/webhook/{mine}",            # smuggled in the query
            f"{BASE}/recordings/ingest?next=/ivr/webhook/{mine}",
            f"{BASE}/v2/hello?account=x&sig=/ivr/webhook/{mine}",
            f"{BASE}/x/ivr/webhook/{mine}",                                  # a path prefix
            f"{BASE}/freeswitch/directory/ivr/webhook/{mine}",
            f"{BASE}/ivr/webhook/{mine}?gather_id=g1",
            f"{BASE}/ivr/webhook/{mine}/",
            f"{BASE}/ivr/webhook/{mine}#x",
            f"{BASE}/ivr/webhook/{theirs}",                                  # another customer's flow
            f"{BASE}/ivr/webhook/99999999",
            f"http://api:8000/ivr/webhook/{mine}",                           # the legacy literal
            f"http://api:8000/voicemail/pin/verify?x=/ivr/webhook/{mine}",
            f"HTTP://127.0.0.1:8088/voicemail/pin/verify",
            f"{BASE}",
        ]
        for url in bad:
            for headers, suffix in ((HA, ""), (ADMIN, f"?customer_id={a}")):
                for method, path, body in (
                    ("POST", "/v2/numbers", {"did": free, "voice_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"voice_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"fallback_url": url}),
                    ("PATCH", f"/v2/numbers/{number}", {"status_callback": url}),
                    ("POST", "/v2/calls", call_body(number, url=url)),
                    ("POST", "/v2/calls", call_body(number, fallback_url=url)),
                    ("POST", f"/v2/calls/{live}/actions", {"action": "redirect", "url": url}),
                ):
                    r = await call(method, path + suffix, headers=headers, json=body)
                    assert r.status_code == 422 and err(r) == "invalid_url", (url, method, path, r.text)
            for method, path, body in (("POST", "/v1/api-dids", {"customer_id": a, "did": free, "voice_url": url}),
                                       ("PUT", f"/v1/api-dids/{number}", {"voice_url": url}),
                                       ("PUT", f"/v1/api-dids/{number}", {"status_callback": url})):
                r = await call(method, path, headers=HA, json=body)
                assert r.status_code == 422, (url, method, r.text)
        row = await q1("SELECT voice_url, fallback_url, status_callback FROM api_dids WHERE did = $1", number)
        assert row == {"voice_url": "https://app.example.com/voice", "fallback_url": None, "status_callback": None}
        assert not await q("SELECT 1 FROM pv_calls WHERE customer_id = $1 AND direction = 'outbound-api'", a)
        assert not await q("SELECT 1 FROM pv_call_commands WHERE call_sid = $1", live)

        # the one platform address a customer holds: exactly their own hosted flow
        own = f"{BASE}/ivr/webhook/{mine}"
        r = await call("PATCH", f"/v2/numbers/{number}", headers=HA, json={"voice_url": own})
        assert r.status_code == 200 and r.json()["voice_url"] == own
        r = await call("POST", "/v2/calls", headers=HA, json=call_body(number, url=own))
        assert r.status_code == 201
    run(api, go())


# ---------------------------------------------------------------------------
# Ring-all: the legs that lost
# ---------------------------------------------------------------------------

def test_a_leg_that_lost_a_ring_all_race_is_canceled_and_costs_nothing(pg):
    async def go():
        from pv import dispatcher, rating
        assert dispatcher.status_for_cause("LOSE_RACE", False) == "canceled"
        assert dispatcher.status_for_cause("LOSE_RACE", True) == "completed"
        assert rating.status_from_cdr({"billsec": 0, "hangup_cause": "LOSE_RACE"}) == "canceled"
        assert rating.status_from_cdr({"billsec": 0, "hangup_cause": "lose_race"}) == "canceled"

        table = await money.mk_rate_table(("1", "0.012", "0.004", "0.05", 30, 6))
        customer = await money.mk_customer(balance="5", inbound=table, outbound=table)
        # a ring-all dial: one leg answers, one loses the race; and, to compare, a leg nobody answered
        won = money.cdr_body(customer, billsec=60, direction="outbound")
        lost = money.cdr_body(customer, billsec=0, duration=12, direction="outbound", hangup="LOSE_RACE")
        missed = money.cdr_body(customer, billsec=0, duration=20, direction="outbound", hangup="NO_ANSWER")
        for body in (won, lost, missed):
            await money.ingest(body)
        won_leg, lost_leg, missed_leg = [await money.pv_call(b) for b in (won, lost, missed)]
        assert (lost_leg["status"], lost_leg["direction"]) == ("canceled", "outbound-dial")
        assert (missed_leg["status"], won_leg["status"]) == ("no-answer", "completed")
        # never answered: zero billed seconds, no usage, no connection fee, no per-call fee:
        # exactly what an unanswered dial leg costs
        for leg in (lost_leg, missed_leg):
            assert (leg["price"], leg["billed_seconds"], leg["duration_seconds"]) == (D("0"), 0, 0)
            assert leg["rated_at"] is not None
        entries = await money.ledger(customer)
        assert [e["external_ref"] for e in entries] == [won["variables"]["uuid"]]      # only the answered leg
        assert entries[0]["amount"] == -(D("0.05") + D("0.012"))
        assert await money.balance(customer) == D("5") + entries[0]["amount"]

        # the same leg seen first as a channel event (the API's own listener) ends the same way
        from test_pv_core import _channel
        from pv import events
        sid = new_sid()
        derived = events.derived_event(_channel(sid, "CHANNEL_HANGUP_COMPLETE", **{
            "Hangup-Cause": "LOSE_RACE", "variable_billsec": "0", "variable_answer_epoch": "0"}))
        assert derived["detail"]["status"] == "canceled" and derived["detail"]["duration_seconds"] == 0
    run(pg, go())


# ---------------------------------------------------------------------------
# The shapes the portal sends
# ---------------------------------------------------------------------------

def test_the_requests_the_portal_makes(api, switch):
    async def go():
        cid, H = await tenant()
        number = await mk_inventory(cid)
        r = await call("POST", "/v2/flows", headers=H, json={"name": "Built in the portal", "template": "blank"})
        assert r.status_code == 201
        fid = r.json()["id"]
        # every setting present with its type, the customer's values still empty: a draft, never a refusal
        blocks = [
            {"id": "V1StGXR8_Z", "type": "say", "x": 320, "y": 80, "config": {"text": "", "voice": "default"}},
            {"id": "a-b_c-d_e1", "type": "play", "x": 1, "y": 2, "config": {"url": ""}},
            {"id": "0123456789", "type": "menu", "x": 1, "y": 2, "label": "Menu",
             "config": {"prompt": "", "voice": "default", "timeout": 5, "repeat": 2}},
            {"id": "hhhhhhhhhh", "type": "hours", "x": 1, "y": 2, "config": {"tz": "", "windows": []}},
            {"id": "cccccccccc", "type": "caller", "x": 1, "y": 2, "config": {"numbers": []}},
            {"id": "ffffffffff", "type": "forward", "x": 1, "y": 2,
             "config": {"numbers": [], "ring": "all", "timeout": 25, "caller_id": None, "record": False,
                        "announce_recording": True}},
            {"id": "mmmmmmmmmm", "type": "message", "x": 1, "y": 2,
             "config": {"prompt": "", "voice": "default", "max_seconds": 120}},
            {"id": "xxxxxxxxxx", "type": "handoff", "x": 1, "y": 2, "config": {"url": "", "method": "POST"}},
            {"id": "pppppppppp", "type": "pause", "x": 1, "y": 2, "config": {"seconds": 1}},
            {"id": "eeeeeeeeee", "type": "hangup", "x": 1, "y": 2, "config": {}},
        ]
        order = [b["id"] for b in blocks]
        handles = {"menu": "1", "hours": "open", "caller": "match", "forward": "unanswered"}
        edges = [{"source": "start", "handle": "next", "target": order[0]}] + [
            {"source": a["id"], "handle": handles.get(a["type"], "next"), "target": b["id"]}
            for a, b in zip(blocks, blocks[1:]) if a["type"] != "handoff"] + [
            {"source": "0123456789", "handle": "9", "target": "pppppppppp"}]
        g_ = {"schema": 1, "nodes": [{"id": "start", "type": "start", "x": 80, "y": 200, "config": {}}] + blocks,
              "edges": edges, "viewport": {"x": 0, "y": 0, "zoom": 0.8500000000000001}}
        r = await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": g_})
        assert r.status_code == 200, r.text
        assert r.json()["graph"] == g_
        assert sorted((i["node_id"], i["field"], i["code"]) for i in r.json()["issues"]) == sorted([
            ("V1StGXR8_Z", "text", "required"), ("a-b_c-d_e1", "url", "required"),
            ("0123456789", "prompt", "required"), ("hhhhhhhhhh", "tz", "required"),
            ("hhhhhhhhhh", "windows", "required"), ("cccccccccc", "numbers", "required"),
            ("ffffffffff", "numbers", "required"), ("xxxxxxxxxx", "url", "required")])
        assert (await call("PUT", f"/v2/flows/{fid}", headers=H, json={"name": "Renamed"})).json()["graph"] == g_

        # publish, duplicate and restore are sent with an empty object
        await call("PUT", f"/v2/flows/{fid}", headers=H, json={"graph": HELLO})
        r = await call("POST", f"/v2/flows/{fid}/publish", headers=H, json={})
        assert r.status_code == 200 and r.json()["live_version"] == 1
        assert (await call("POST", f"/v2/flows/{fid}/duplicate", headers=H, json={})).status_code == 201
        assert (await call("POST", f"/v2/flows/{fid}/versions/1/restore", headers=H, json={})).status_code == 200
        r = await call("GET", "/v2/flows?limit=200", headers=H)
        assert r.status_code == 200 and len(r.json()["data"]) == 2

        # a number in "a flow I built" mode: no voice_url, no voice_method
        events = ["completed"]
        r = await call("POST", "/v2/numbers", headers=H, json={
            "did": number, "enabled": True, "flow_id": fid, "fallback_url": None,
            "status_callback": None, "status_callback_events": events})
        assert r.status_code == 201 and r.json()["flow"] == {"id": fid, "name": "Renamed"}
        r = await call("PATCH", f"/v2/numbers/{number}", headers=H, json={
            "enabled": True, "flow_id": fid, "fallback_url": None,
            "status_callback": "https://app.example.com/cb", "status_callback_events": events})
        assert r.status_code == 200 and r.json()["flow"]["id"] == fid
        assert r.json()["status_callback"] == "https://app.example.com/cb" and r.json()["voice_url"] is None
        # the same PATCH again changes nothing about the flow: one attach in the audit log
        assert [a for a, _ in await audit(fid)] == ["pv_flow_publish", "pv_flow_attach"]

        r = await call("POST", "/v2/calls", headers=H, json={"from": number, "to": "+16175550199", "flow_id": fid})
        assert r.status_code == 201 and r.json()["flow"] == {"id": fid, "name": "Renamed", "version": 1}
        r = await call("POST", "/v2/calls", headers=H,
                       json={"from": number, "to": "+16175550199", "flow_id": fid, "flow_draft": True})
        assert r.status_code == 201 and r.json()["flow"]["version"] == 0
    run(api, go())
