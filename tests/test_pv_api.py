"""The public API (``/v2``) — docs/PV_FOUNDATION_CONTRACT.md K1, K6.

API keys, the confinement of a machine credential to ``/v2``, tenant
isolation on every ``/v2`` route, the conventions (error envelope, request
ids, cursor pagination, idempotency, rate limit, failing closed), placing a
call (the checks in the contract's order), the routes, the hello document,
the curated OpenAPI document and the legacy ``/v1/calls`` wrappers.

The real application in-process against the real database
(tests/pg_harness.py); a fake FreeSWITCH and a fake Redis. No network.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_api.py -q
"""
import asyncio
import base64
import logging
import re
from datetime import datetime, timedelta, timezone

import pytest

import api_harness as h
from api_harness import admin_headers, bearer
from test_pv_core import (  # noqa: F401  (fixtures are used by name)
    INBOUND, T0, apply, call_row, callbacks, did, ev, ex, fresh, mk_customer, mk_inventory, mk_number,
    mk_user, new_sid, no_redis, q, q1, queued_call, redis, switch,
)

ENVELOPE_KEYS = {"code", "message", "request_id", "doc_url"}
CALL_KEYS = {
    "call_sid", "account_sid", "parent_call_sid", "direction", "from", "to", "status",
    "number_did", "voice_url", "voice_method", "fallback_url", "status_callback",
    "status_callback_events", "ring_timeout_seconds", "max_duration_seconds", "queued_at",
    "started_at", "answered_at", "ended_at", "duration_seconds", "hangup_cause", "sip_code",
    "failure_reason", "price", "price_unit", "billed_seconds", "rated_at", "created_at",
    "updated_at", "quality", "legs", "flow",
}
ISO_Z = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


@pytest.fixture()
def api(fresh, redis, switch, monkeypatch):
    """The database, a working limiter and a reachable FreeSWITCH."""
    from pv import dispatcher, keys
    monkeypatch.delenv("PV_RATE_LIMIT_PER_MINUTE", raising=False)
    keys._last_used_written.clear()
    dispatcher._wake = None
    return fresh


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


def err(response) -> str:
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == ENVELOPE_KEYS, body
    assert body["error"]["request_id"] == response.headers["x-request-id"]
    return body["error"]["code"]


async def tenant(account_type="api", role="user", **cols):
    """A customer with one user: (customer id, session headers)."""
    cid = await mk_customer(account_type, **cols)
    return cid, bearer(await mk_user(cid, role), role, cid)


async def mk_key(customer_id, scopes=(), expires_at=None) -> tuple[dict, str]:
    from pv import keys
    return await keys.create_key(customer_id, "test key", list(scopes), expires_at, None)


def key_auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def basic_auth(user: str, password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


async def account_sid(customer_id) -> str:
    return (await q1("SELECT account_sid FROM customers WHERE id = $1", customer_id))["account_sid"]


def call_body(number, **over):
    return {"from": number, "to": "+16175550199", "url": "https://app.example.com/voice", **over}


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------

def test_create_key_returns_it_once_and_stores_only_its_hash(api):
    async def go():
        from pv import ids
        cid, H = await tenant()
        r = await call("POST", "/v2/keys", headers=H,
                       json={"name": "  CI server ", "scopes": ["calls:write", "calls:read"]})
        assert r.status_code == 201, r.text
        body = r.json()
        assert set(body) == {"id", "name", "prefix", "scopes", "created_at", "last_used_at",
                             "expires_at", "revoked_at", "key"}
        parsed = ids.parse_api_key(body["key"])
        assert parsed and parsed.prefix == body["prefix"]
        assert body["name"] == "CI server" and body["scopes"] == ["calls:read", "calls:write"]
        assert ISO_Z.match(body["created_at"]) and body["last_used_at"] is None

        row = await q1("SELECT * FROM pv_api_keys WHERE id = $1", body["id"])
        assert row["customer_id"] == cid and row["prefix"] == parsed.prefix
        assert row["secret_hash"] == ids.hash_secret(parsed.secret)
        stored = " ".join(str(v) for v in row.values())
        assert parsed.secret not in stored and body["key"] not in stored

        listed = (await call("GET", "/v2/keys", headers=H)).json()
        assert [k["id"] for k in listed["data"]] == [body["id"]] and listed["next_cursor"] is None
        assert "key" not in listed["data"][0] and "secret_hash" not in listed["data"][0]
        assert parsed.secret not in str(listed)

        for bad in ({"name": ""}, {"name": "x" * 81}, {"name": "k", "scopes": ["calls:admin"]},
                    {"name": "k", "scopes": "calls:read"}, {"name": "k", "extra": 1}, {},
                    {"name": "k", "expires_at": "2020-01-01T00:00:00Z"},
                    {"name": "k", "expires_at": "2099-01-01T00:00:00"},
                    {"name": "a\nb"}):
            r = await call("POST", "/v2/keys", headers=H, json=bad)
            assert r.status_code == 422 and err(r) == "invalid_request", bad
        assert len(await q("SELECT 1 FROM pv_api_keys WHERE customer_id = $1", cid)) == 1
    pg_run(api, go())


def pg_run(pg, coro):
    return pg.run(coro)


def test_a_key_authenticates_by_bearer_and_by_basic(api):
    async def go():
        cid, _ = await tenant()
        other, _ = await tenant()
        _, key = await mk_key(cid)
        sid = await account_sid(cid)
        for headers in (key_auth(key), basic_auth(sid, key),
                        {"Authorization": f"bearer {key}"}, {"Authorization": f"BEARER   {key}"}):
            r = await call("GET", "/v2/account", headers=headers)
            assert r.status_code == 200 and r.json()["account_sid"] == sid, headers

        unauthorized = None
        wrong_secret = key[:-1] + ("A" if key[-1] != "A" else "B")
        for headers in (
            {}, {"Authorization": ""}, {"Authorization": "Bearer "}, {"Authorization": key},
            key_auth(wrong_secret), key_auth(key + "x"), key_auth(key.lower()),
            key_auth("crag_live_" + "a" * 12 + "_" + "b" * 40),                # unknown prefix
            key_auth(key.replace("crag_live_", "crag_test_")),
            basic_auth(await account_sid(other), key),                         # not this key's account
            basic_auth("AC" + "0" * 32, key), basic_auth(str(cid), key), basic_auth("", key),
            basic_auth(sid, wrong_secret), basic_auth(sid, ""), basic_auth(key, sid),
            {"Authorization": "Basic not-base64!"}, {"Authorization": "Basic " + "QQ=="},
            {"Authorization": f"Token {key}"},
            {"Authorization": "Bearer not.a.jwt"},
        ):
            r = await call("GET", "/v2/account", headers=headers)
            assert r.status_code == 401 and err(r) == "unauthorized", headers
            assert "WWW-Authenticate" in r.headers
            # every failure looks the same: nothing says which part was wrong
            body = r.json()["error"]
            shape = (body["code"], body["message"], body["doc_url"])
            unauthorized = unauthorized or shape
            assert shape == unauthorized
    pg_run(api, go())


def test_the_portal_session_uses_the_same_routes_and_other_token_families_do_not(api):
    async def go():
        from auth.security import create_typed_token
        cid, H = await tenant()
        assert (await call("GET", "/v2/account", headers=H)).status_code == 200
        for typ in ("ws", "rec_play", "vm_play", "cal_state"):
            token = create_typed_token(typ, {"sub": "1", "role": "admin", "customer_id": cid}, 60)
            r = await call("GET", "/v2/account", headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 401, typ
        # "machine" is what a key resolves to, never a role a session may claim;
        # a role the API does not know is nobody
        for role in ("machine", "superuser", ""):
            r = await call("GET", "/v2/account", headers=bearer(1, role, cid))
            assert r.status_code == 401, role
    pg_run(api, go())


def test_scopes(api):
    async def go():
        cid, _ = await tenant()
        number = await mk_number(cid)
        sid = await queued_call(cid)
        _, reader = await mk_key(cid, ["calls:read"])
        _, everything = await mk_key(cid, [])
        _, numbers_only = await mk_key(cid, ["numbers:read", "numbers:write"])

        allowed = {
            reader: [("GET", "/v2/calls"), ("GET", f"/v2/calls/{sid}"),
                     ("GET", f"/v2/calls/{sid}/events"), ("GET", "/v2/account")],
            numbers_only: [("GET", "/v2/numbers"), ("GET", f"/v2/numbers/{number}"),
                           ("PATCH", f"/v2/numbers/{number}"), ("GET", "/v2/account")],
        }
        refused = {
            reader: [("POST", "/v2/calls"), ("POST", f"/v2/calls/{sid}/actions"),
                     ("GET", "/v2/numbers"), ("POST", "/v2/numbers"),
                     ("PATCH", f"/v2/numbers/{number}"), ("DELETE", f"/v2/numbers/{number}"),
                     ("GET", "/v2/usage"), ("GET", "/v2/recordings"),
                     ("GET", "/v2/webhooks/deliveries")],
            numbers_only: [("GET", "/v2/calls"), ("GET", f"/v2/calls/{sid}"),
                           ("POST", "/v2/calls")],
        }
        for key, routes in allowed.items():
            for method, path in routes:
                r = await call(method, path, headers=key_auth(key), json={"enabled": True})
                assert r.status_code == 200, (method, path, r.text)
        for key, routes in refused.items():
            for method, path in routes:
                r = await call(method, path, headers=key_auth(key), json={})
                assert r.status_code == 403 and err(r) == "insufficient_scope", (method, path, r.text)
        # a key with no scopes listed has all of them
        for method, path in refused[reader][2:3] + allowed[reader] + [("GET", "/v2/usage")]:
            r = await call(method, path, headers=key_auth(everything))
            assert r.status_code == 200, (method, path, r.text)
    pg_run(api, go())


def test_a_key_cannot_manage_keys_or_other_session_only_things(api):
    async def go():
        cid, H = await tenant()
        row, key = await mk_key(cid, [])
        for method, path in (("GET", "/v2/keys"), ("POST", "/v2/keys"),
                             ("DELETE", f"/v2/keys/{row['id']}"),
                             ("GET", "/v2/signing-secrets"), ("POST", "/v2/signing-secrets")):
            r = await call(method, path, headers=key_auth(key), json={"name": "more"})
            assert r.status_code == 403 and err(r) == "session_required", (method, path)
        assert len(await q("SELECT 1 FROM pv_api_keys WHERE customer_id = $1", cid)) == 1
        assert (await q1("SELECT revoked_at FROM pv_api_keys WHERE id = $1", row["id"]))["revoked_at"] is None
    pg_run(api, go())


def test_revocation_and_expiry_take_effect_on_the_next_request(api):
    async def go():
        cid, H = await tenant()
        other, HO = await tenant()
        row, key = await mk_key(cid)
        assert (await call("GET", "/v2/account", headers=key_auth(key))).status_code == 200

        # another customer cannot revoke it (and cannot learn it exists)
        r = await call("DELETE", f"/v2/keys/{row['id']}", headers=HO)
        assert r.status_code == 404 and err(r) == "key_not_found"
        assert (await call("GET", "/v2/account", headers=key_auth(key))).status_code == 200

        r = await call("DELETE", f"/v2/keys/{row['id']}", headers=H)
        assert r.status_code == 200 and ISO_Z.match(r.json()["revoked_at"])
        revoked_at = r.json()["revoked_at"]
        for headers in (key_auth(key), basic_auth(await account_sid(cid), key)):
            r = await call("GET", "/v2/account", headers=headers)
            assert r.status_code == 401 and err(r) == "unauthorized"
        again = await call("DELETE", f"/v2/keys/{row['id']}", headers=H)      # same answer
        assert again.status_code == 200 and again.json()["revoked_at"] == revoked_at
        assert (await call("DELETE", "/v2/keys/999999999", headers=H)).status_code == 404

        soon = datetime.now(timezone.utc) + timedelta(hours=1)
        r = await call("POST", "/v2/keys", headers=H,
                       json={"name": "short", "expires_at": soon.isoformat().replace("+00:00", "Z")})
        assert r.status_code == 201 and ISO_Z.match(r.json()["expires_at"])
        short = r.json()
        assert (await call("GET", "/v2/account", headers=key_auth(short["key"]))).status_code == 200
        await ex("UPDATE pv_api_keys SET expires_at = NOW() - INTERVAL '1 second' WHERE id = $1",
                 short["id"])
        assert (await call("GET", "/v2/account", headers=key_auth(short["key"]))).status_code == 401
    pg_run(api, go())


def test_last_used_is_written_at_most_once_a_minute(api):
    async def go():
        from pv import keys
        cid, _ = await tenant()
        row, key = await mk_key(cid)

        async def last_used():
            return (await q1("SELECT last_used_at FROM pv_api_keys WHERE id = $1", row["id"]))["last_used_at"]

        assert await last_used() is None
        await call("GET", "/v2/account", headers=key_auth(key))
        first = await last_used()
        assert first is not None
        for _ in range(3):
            await call("GET", "/v2/account", headers=key_auth(key))
        assert await last_used() == first
        # another worker (no memory of the write) within the minute: still no write
        keys._last_used_written.clear()
        await call("GET", "/v2/account", headers=key_auth(key))
        assert await last_used() == first
        # a minute later
        await ex("UPDATE pv_api_keys SET last_used_at = NOW() - INTERVAL '61 seconds' WHERE id = $1",
                 row["id"])
        keys._last_used_written.clear()
        await call("GET", "/v2/account", headers=key_auth(key))
        assert await last_used() > first - timedelta(seconds=1)
        assert (datetime.now(timezone.utc) - await last_used()).total_seconds() < 30
        # a failed authentication is not a use
        await ex("UPDATE pv_api_keys SET last_used_at = NULL WHERE id = $1", row["id"])
        keys._last_used_written.clear()
        await call("GET", "/v2/account", headers=key_auth(key[:-1] + ("A" if key[-1] != "A" else "B")))
        assert await last_used() is None
    pg_run(api, go())


def test_a_key_is_never_logged_and_never_stored_for_replay(api, caplog):
    async def go():
        from pv import ids
        cid, H = await tenant()
        number = await mk_number(cid)
        with caplog.at_level(logging.DEBUG):
            r = await call("POST", "/v2/keys", headers={**H, "Idempotency-Key": "make-key-1"},
                           json={"name": "logged?"})
            key = r.json()["key"]
            secret = ids.parse_api_key(key).secret
            # the same request again runs nothing and does NOT answer the key
            again = await call("POST", "/v2/keys", headers={**H, "Idempotency-Key": "make-key-1"},
                               json={"name": "logged?"})
            assert again.status_code == 409 and err(again) == "response_not_stored"
            assert secret not in again.text
            await call("GET", "/v2/account", headers=key_auth(key))
            await call("GET", "/v2/account", headers=basic_auth(await account_sid(cid), key))
            await call("GET", "/v2/account", headers=key_auth(key + "x"))
            await call("GET", "/v2/nope", headers=key_auth(key))
            await call("POST", "/v2/calls", headers=key_auth(key), json={"from": number})
            await call("GET", "/v1/customers", headers=key_auth(key))
            await call("DELETE", f"/v2/keys/{r.json()['id']}", headers=H)
            await call("GET", "/v2/account", headers=key_auth(key))
        assert len(caplog.records) > 0
        for record in caplog.records:
            text = record.getMessage() + " " + str(record.args) + " " + str(record.exc_info)
            assert secret not in text and key not in text, text[:200]
        assert len(await q("SELECT 1 FROM pv_api_keys WHERE customer_id = $1", cid)) == 1
        stored = await q("SELECT status_code, response::text AS response FROM pv_idempotency "
                         "WHERE customer_id = $1", cid)
        assert [(s["status_code"], s["response"]) for s in stored] == [(201, "null")]
    pg_run(api, go())


def test_key_limit_and_who_may_create(api, monkeypatch):
    async def go():
        from pv import keys
        monkeypatch.setattr(keys, "MAX_ACTIVE_KEYS", 2)
        cid, H = await tenant()
        made = [await call("POST", "/v2/keys", headers=H, json={"name": f"k{i}"}) for i in range(3)]
        assert [r.status_code for r in made] == [201, 201, 409] and err(made[2]) == "too_many_keys"
        await call("DELETE", f"/v2/keys/{made[0].json()['id']}", headers=H)
        assert (await call("POST", "/v2/keys", headers=H, json={"name": "k3"})).status_code == 201

        uid = await mk_user(cid, "readonly")
        RO = bearer(uid, "readonly", cid)
        assert (await call("GET", "/v2/keys", headers=RO)).status_code == 200
        r = await call("POST", "/v2/keys", headers=RO, json={"name": "nope"})
        assert r.status_code == 403 and err(r) == "read_only"
        r = await call("DELETE", f"/v2/keys/{made[1].json()['id']}", headers=RO)
        assert r.status_code == 403 and err(r) == "read_only"
    pg_run(api, go())


# ---------------------------------------------------------------------------
# A machine credential never leaves /v2
# ---------------------------------------------------------------------------

def test_a_key_gets_nothing_on_any_route_outside_v2(api):
    """Walk the portal application's whole route table. With an API key (as
    Bearer and as Basic) every route answers 401/403, or exactly what it
    answers to a caller with no credential at all (the few public and
    FreeSWITCH-secret routes): the key buys nothing anywhere."""
    from test_remediation_unit import _fill

    async def go():
        cid, _ = await tenant("hybrid")
        _, key = await mk_key(cid, [])
        sid = await account_sid(cid)
        spec = h.app().openapi()
        assert not any(p.startswith("/v2") for p in spec["paths"])
        refused, public, leaks = 0, set(), []
        async with h.client() as c:
            for path, ops in sorted(spec["paths"].items()):
                for method in ("get", "post", "put", "patch", "delete"):
                    if method not in ops:
                        continue
                    url = _fill(path)
                    anonymous = await c.request(method.upper(), url)
                    for headers in (key_auth(key), basic_auth(sid, key)):
                        r = await c.request(method.upper(), url, headers=headers)
                        if r.status_code in (401, 403):
                            refused += 1
                        elif r.status_code == anonymous.status_code:
                            public.add(path)
                        else:
                            leaks.append(f"{method.upper()} {path} -> {r.status_code}")
        assert not leaks, "routes that treat an API key as a credential:\n  " + "\n  ".join(leaks)
        assert refused > 800, f"only {refused} refusals: the sweep is not seeing the application"
        # what answered without a credential is the known short list, nothing else
        bare = {p[3:] if p.startswith("/v1/") else p for p in public}
        allowed_public = re.compile(
            r"^/(health(/detailed)?|auth/login|onboarding|cdrs/ingest(/bulk)?|freeswitch/.*|"
            r"voicemail/(ingest|resolve|pin/verify|greetings/ingest|messages/\{[a-z_]+\}/stream|"
            r"greetings/\{[a-z_]+\}/stream)|recordings/ingest|recordings/\{[a-z_]+\}/stream|"
            r"ivr/webhook/.*|bots/fs/conversations|calendar/callback/.*)?$")
        assert all(allowed_public.match(p) for p in bare), sorted(
            p for p in bare if not allowed_public.match(p))
    pg_run(api, go())


def test_the_machine_role_is_refused_by_the_portals_gates():
    """Defence in depth: were a machine principal ever attached to a portal
    request, the portal's own dependencies still refuse it."""
    from fastapi import HTTPException
    from starlette.requests import Request
    from auth import dependencies as d

    def request(method="POST"):
        r = Request({"type": "http", "method": method, "path": "/v1/customers", "headers": [],
                     "query_string": b""})
        r.state.user = {"sub": "key:5", "role": "machine", "customer_id": 42, "scopes": [],
                        "key_id": 5}
        return r

    run = asyncio.run
    with pytest.raises(HTTPException) as e:
        run(d.require_admin(request()))
    assert e.value.status_code == 403
    for gate in (d.require_writer, d.mutations_require_writer):
        with pytest.raises(HTTPException) as e:
            run(gate(request()))
        assert e.value.status_code == 403
    assert run(d.get_customer_filter(request())) == 42          # never the "no filter" None
    assert d.customer_scope_of({"role": "machine", "customer_id": 42}) == 42
    with pytest.raises(HTTPException):
        d.customer_scope_of({"role": "machine"})


# ---------------------------------------------------------------------------
# Tenant isolation on every /v2 route
# ---------------------------------------------------------------------------

def test_no_v2_route_shows_or_changes_another_customers_data(api, callbacks):
    async def go():
        from main import pv_app
        a, HA = await tenant()
        b, HB = await tenant()
        _, key_b = await mk_key(b, [])
        number_a = await mk_number(a, status_callback="https://a.example.com/status")
        call_a = await queued_call(a)
        inbound_a = new_sid()
        await apply(ev(inbound_a, a, "call.initiated", {**INBOUND, "number_did": number_a}))
        await apply(ev(inbound_a, a, "call.answered"))
        key_a_row, key_a = await mk_key(a, [])
        sid_a = await account_sid(a)
        mine_before = {
            "calls": await q("SELECT call_sid, status FROM pv_calls WHERE customer_id = $1 ORDER BY 1", a),
            "numbers": await q("SELECT * FROM api_dids WHERE customer_id = $1", a),
            "keys": await q("SELECT id, revoked_at FROM pv_api_keys WHERE customer_id = $1", a),
            "commands": await q("SELECT 1 FROM pv_call_commands WHERE customer_id = $1", a),
        }
        secrets_of_a = {call_a, inbound_a, number_a, sid_a, key_a_row["prefix"], "a.example.com"}
        ids_of_a = {"call_sid": inbound_a, "did": number_a, "key_id": str(key_a_row["id"])}
        bodies = {
            "/v2/calls": call_body(number_a),
            "/v2/calls/{call_sid}/actions": {"action": "hangup"},
            "/v2/numbers": {"did": number_a, "voice_url": "https://b.example.com/v"},
            "/v2/numbers/{did}": {"enabled": False},
            "/v2/keys": {"name": "b's own"},
        }

        spec = pv_app.openapi()
        checked = 0
        for path, ops in sorted(spec["paths"].items()):
            for method in ("get", "post", "patch", "put", "delete"):
                if method not in ops:
                    continue
                url = re.sub(r"\{([^}]+)\}", lambda m: ids_of_a.get(m.group(1), "1"), path)
                for headers, extra in ((HB, ""), (key_auth(key_b), ""), (HB, f"?customer_id={a}"),
                                       (key_auth(key_b), f"?customer_id={a}")):
                    r = await call(method.upper(), url + extra, headers=headers, json=bodies.get(path, {}))
                    checked += 1
                    where = f"{method.upper()} {url}{extra} -> {r.status_code} {r.text[:120]}"
                    assert r.status_code < 500, where
                    for secret in secrets_of_a:
                        assert secret not in r.text, where
                    if "{" in path and set(re.findall(r"\{([^}]+)\}", path)) & set(ids_of_a):
                        # a's resource addressed by id: not found (or not this credential's to ask)
                        assert r.status_code in (403, 404), where
                        if r.status_code == 404:
                            assert err(r) in ("call_not_found", "number_not_found", "key_not_found")
        assert checked >= 4 * 20

        # the attempts changed nothing of a's
        assert mine_before == {
            "calls": await q("SELECT call_sid, status FROM pv_calls WHERE customer_id = $1 ORDER BY 1", a),
            "numbers": await q("SELECT * FROM api_dids WHERE customer_id = $1", a),
            "keys": await q("SELECT id, revoked_at FROM pv_api_keys WHERE customer_id = $1", a),
            "commands": await q("SELECT 1 FROM pv_call_commands WHERE customer_id = $1", a),
        }
        # b could not place a call from a's number, nor attach it
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", b) == []
        assert await q("SELECT 1 FROM api_dids WHERE customer_id = $1", b) == []
        r = await call("POST", "/v2/calls", headers=HB, json=call_body(number_a))
        assert r.status_code == 422 and err(r) == "invalid_from_number"
        r = await call("POST", "/v2/numbers", headers=HB,
                       json={"did": number_a, "voice_url": "https://b.example.com/v"})
        assert r.status_code == 403 and err(r) == "number_not_assigned"

        # a sees its own (the positive control)
        assert (await call("GET", f"/v2/calls/{inbound_a}", headers=HA)).status_code == 200
        assert (await call("GET", f"/v2/calls/{inbound_a}", headers=key_auth(key_a))).status_code == 200
        listed = (await call("GET", "/v2/calls", headers=HA)).json()["data"]
        assert {c["call_sid"] for c in listed} == {call_a, inbound_a}
        assert all(c["account_sid"] == sid_a for c in listed)
    pg_run(api, go())


def test_an_administrator_names_the_customer_and_a_tenant_cannot(api):
    async def go():
        a, HA = await tenant()
        rcf, _ = await tenant("rcf")
        admin = admin_headers(await mk_user(None, "admin"))
        home_admin = bearer(await mk_user(a, "admin"), "admin", a)     # a home customer is not a scope
        for headers in (admin, home_admin):
            r = await call("GET", "/v2/account", headers=headers)
            assert r.status_code == 400 and err(r) == "customer_required"
            r = await call("GET", f"/v2/account?customer_id={a}", headers=headers)
            assert r.status_code == 200 and r.json()["account_sid"] == await account_sid(a)
            r = await call("GET", "/v2/account?customer_id=99999999", headers=headers)
            assert r.status_code == 404 and err(r) == "customer_not_found"
            # an administrator is exempt from the product gate
            assert (await call("GET", f"/v2/calls?customer_id={rcf}", headers=headers)).status_code == 200
        r = await call("POST", f"/v2/keys?customer_id={a}", headers=admin, json={"name": "by admin"})
        assert r.status_code == 201
        assert (await q1("SELECT customer_id FROM pv_api_keys WHERE id = $1", r.json()["id"]))["customer_id"] == a
    pg_run(api, go())


def test_product_gate_and_read_only_logins(api):
    async def go():
        for account_type in ("rcf", "trunk", "ucaas"):
            cid, H = await tenant(account_type)
            _, key = await mk_key(cid, [])
            for headers in (H, key_auth(key)):
                for method, path in (("GET", "/v2/account"), ("GET", "/v2/calls"),
                                     ("POST", "/v2/calls"), ("GET", "/v2/usage")):
                    r = await call(method, path, headers=headers, json={})
                    assert r.status_code == 403 and err(r) == "product_not_enabled", (account_type, path)
        hybrid, H = await tenant("hybrid")
        assert (await call("GET", "/v2/account", headers=H)).status_code == 200

        cid, RO = await tenant("api", "readonly")
        number = await mk_number(cid)
        assert (await call("GET", "/v2/calls", headers=RO)).status_code == 200
        for method, path in (("POST", "/v2/calls"), ("POST", "/v2/numbers"),
                             ("PATCH", f"/v2/numbers/{number}"), ("DELETE", f"/v2/numbers/{number}"),
                             ("POST", "/v2/signing-secrets"),
                             ("POST", "/v2/webhooks/deliveries/1/replay")):
            r = await call(method, path, headers=RO, json={})
            assert r.status_code == 403 and err(r) == "read_only", (method, path)
        # the one read that is a POST
        r = await call("POST", "/v2/recordings/none/media-link", headers=RO)
        assert r.status_code != 403, r.text
    pg_run(api, go())


# ---------------------------------------------------------------------------
# Conventions
# ---------------------------------------------------------------------------

def test_every_answer_has_a_request_id_and_every_error_the_envelope(api):
    async def go():
        cid, H = await tenant()
        seen = set()
        cases = [
            ("GET", "/v2/account", {}, None, 401, "unauthorized"),
            ("GET", "/v2/nothing-here", H, None, 404, "not_found"),
            ("PUT", "/v2/account", H, {}, 405, "method_not_allowed"),
            ("POST", "/v2/calls", H, {"from": 5}, 422, "invalid_request"),
            ("POST", "/v2/calls", H, None, 422, "invalid_request"),
            ("GET", "/v2/calls?limit=0", H, None, 422, "invalid_request"),
            ("GET", "/v2/calls?limit=201", H, None, 422, "invalid_request"),
            ("GET", "/v2/calls?status=exploded", H, None, 422, "invalid_request"),
            ("GET", "/v2/calls?cursor=%%%", H, None, 400, "invalid_cursor"),
            ("GET", "/v2/calls?cursor=e30", H, None, 400, "invalid_cursor"),
            ("GET", "/v2/calls/CAnope", H, None, 404, "call_not_found"),
            ("GET", "/v2/numbers/+16175550000", H, None, 404, "number_not_found"),
            ("DELETE", "/v2/keys/abc", H, None, 422, "invalid_request"),
        ]
        for method, path, headers, body, status, code in cases:
            r = await call(method, path, headers=headers, json=body)
            assert r.status_code == status and err(r) == code, (method, path, r.text)
            assert r.headers["content-type"].startswith("application/json")
            assert r.json()["error"]["doc_url"].endswith("#" + code)
            assert r.json()["error"]["message"]
            seen.add(r.headers["x-request-id"])
        ok = await call("GET", "/v2/account", headers=H)
        assert ok.status_code == 200 and re.match(r"^req_[0-9a-f]{32}$", ok.headers["x-request-id"])
        seen.add(ok.headers["x-request-id"])
        assert len(seen) == len(cases) + 1                     # a new id for every request
        # the message of a validation error names the field
        r = await call("POST", "/v2/calls", headers=H, json={"from": "+16175550100", "to": "+1617555"})
        assert "url" in r.json()["error"]["message"]
    pg_run(api, go())


def test_an_unexpected_failure_is_a_500_envelope_and_never_a_trace(api):
    async def go():
        from pv import calls
        cid, H = await tenant()
        number = await mk_number(cid)

        async def explode(*a, **k):
            raise RuntimeError("secret internal detail")
        real = calls.create_call
        calls.create_call = explode
        headers = {**H, "Idempotency-Key": "boom-1"}
        r = await call("POST", "/v2/calls", headers=headers, json=call_body(number))
        assert r.status_code == 500 and err(r) == "internal_error"
        assert "secret internal detail" not in r.text and "Traceback" not in r.text
        calls.create_call = real
        # it may have had an effect: the same key is never run a second time
        r = await call("POST", "/v2/calls", headers=headers, json=call_body(number))
        assert r.status_code == 409 and err(r) == "request_in_progress"
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
    pg_run(api, go())


def test_cursor_pagination(api, callbacks):
    async def go():
        cid, H = await tenant()
        sids = []
        for i in range(7):
            sid = await queued_call(cid)
            await ex("UPDATE pv_calls SET created_at = $2 WHERE call_sid = $1", sid,
                     T0 + timedelta(seconds=i // 2))                  # ties on created_at
            sids.append(sid)
        seen, cursor, pages = [], None, 0
        while True:
            url = "/v2/calls?limit=3" + (f"&cursor={cursor}" if cursor else "")
            body = (await call("GET", url, headers=H)).json()
            assert set(body) == {"data", "next_cursor"} and len(body["data"]) <= 3
            seen += [c["call_sid"] for c in body["data"]]
            pages += 1
            cursor = body["next_cursor"]
            if cursor is None:
                break
            assert re.match(r"^[A-Za-z0-9_-]+$", cursor)
        assert pages == 3 and sorted(seen) == sorted(sids) and len(set(seen)) == 7
        rows = await q("SELECT call_sid FROM pv_calls WHERE customer_id = $1 "
                       "ORDER BY created_at DESC, call_sid DESC", cid)
        assert seen == [r["call_sid"] for r in rows]                   # newest first, stable
        default = (await call("GET", "/v2/calls", headers=H)).json()
        assert len(default["data"]) == 7 and default["next_cursor"] is None

        # the timeline pages the same way, oldest first
        sid = sids[0]
        for i in range(5):
            await apply(ev(sid, cid, "verb", {"index": i, "name": "Say"}))
        first = (await call("GET", f"/v2/calls/{sid}/events?limit=2", headers=H)).json()
        rest = (await call("GET", f"/v2/calls/{sid}/events?limit=200&cursor={first['next_cursor']}",
                           headers=H)).json()
        events = first["data"] + rest["data"]
        assert [e["detail"]["index"] for e in events] == [0, 1, 2, 3, 4] and rest["next_cursor"] is None
        assert set(events[0]) == {"event_id", "type", "at", "seq", "detail"} and ISO_Z.match(events[0]["at"])
        # a cursor of another list is refused, not misread
        r = await call("GET", f"/v2/calls?cursor={first['next_cursor']}", headers=H)
        assert r.status_code == 400 and err(r) == "invalid_cursor"
    pg_run(api, go())


def test_idempotency_key_replays_the_stored_response(api):
    async def go():
        cid, H = await tenant()
        other, HO = await tenant()
        number, other_number = await mk_number(cid), await mk_number(other)
        headers = {**H, "Idempotency-Key": "order-1001"}
        first = await call("POST", "/v2/calls", headers=headers, json=call_body(number))
        assert first.status_code == 201 and "idempotent-replayed" not in first.headers
        again = await call("POST", "/v2/calls", headers=headers, json=call_body(number))
        assert again.status_code == 201 and again.json() == first.json()
        assert again.headers["idempotent-replayed"] == "true"
        assert again.headers["x-request-id"] != first.headers["x-request-id"]
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 1

        # the same key with another request
        r = await call("POST", "/v2/calls", headers=headers, json=call_body(number, to="+16175550198"))
        assert r.status_code == 409 and err(r) == "idempotency_key_reused"
        r = await call("POST", "/v2/keys", headers=headers, json={"name": "x"})
        assert r.status_code == 409 and err(r) == "idempotency_key_reused"
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 1

        # keys are per customer; a key works through an API key too
        r = await call("POST", "/v2/calls", headers={**HO, "Idempotency-Key": "order-1001"},
                       json=call_body(other_number))
        assert r.status_code == 201 and r.json()["call_sid"] != first.json()["call_sid"]
        _, key = await mk_key(cid, [])
        r = await call("POST", "/v2/calls", headers={**key_auth(key), "Idempotency-Key": "order-1001"},
                       json=call_body(number))
        assert r.json() == first.json()

        # without the header every request is a new call
        await call("POST", "/v2/calls", headers=H, json=call_body(number))
        await call("POST", "/v2/calls", headers=H, json=call_body(number))
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 3

        # a refused request is not stored: fixed, it runs
        headers = {**H, "Idempotency-Key": "order-1002"}
        r = await call("POST", "/v2/calls", headers=headers, json=call_body(number, to="+19005550100"))
        assert r.status_code == 422
        r = await call("POST", "/v2/calls", headers=headers, json=call_body(number, to="+19005550100"))
        assert r.status_code == 422 and "idempotent-replayed" not in r.headers
        assert await q("SELECT 1 FROM pv_idempotency WHERE customer_id = $1 AND key = 'order-1002'",
                       cid) == []

        for bad in ("", "x" * 256, "has space"):
            r = await call("POST", "/v2/calls", headers={**H, "Idempotency-Key": bad},
                           json=call_body(number))
            assert r.status_code == 400 and err(r) == "idempotency_key_invalid", bad

        # stored for 24 hours, then the key is free again
        await ex("UPDATE pv_idempotency SET created_at = NOW() - INTERVAL '25 hours' "
                 "WHERE customer_id = $1 AND key = 'order-1001'", cid)
        r = await call("POST", "/v2/calls", headers={**H, "Idempotency-Key": "order-1001"},
                       json=call_body(number))
        assert r.status_code == 201 and r.json()["call_sid"] != first.json()["call_sid"]
        from pv import idempotency
        await ex("UPDATE pv_idempotency SET created_at = NOW() - INTERVAL '25 hours' "
                 "WHERE customer_id = $1", other)
        await idempotency.purge()
        assert await q("SELECT 1 FROM pv_idempotency WHERE customer_id = $1", other) == []
    pg_run(api, go())


def test_concurrent_retries_with_one_idempotency_key_place_one_call(api):
    async def go():
        cid, H = await tenant(max_concurrent=30)
        number = await mk_number(cid)
        headers = {**H, "Idempotency-Key": "retry-storm"}
        responses = await asyncio.gather(*[
            call("POST", "/v2/calls", headers=headers, json=call_body(number)) for _ in range(8)])
        created = [r for r in responses if r.status_code == 201]
        assert len(created) >= 1
        assert len({r.json()["call_sid"] for r in created}) == 1
        for r in responses:
            if r.status_code != 201:
                assert r.status_code == 409 and err(r) == "request_in_progress", r.text
        assert len([r for r in created if "idempotent-replayed" not in r.headers]) == 1
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 1
        # once it has finished, everyone gets the same answer
        later = await call("POST", "/v2/calls", headers=headers, json=call_body(number))
        assert later.status_code == 201 and later.json() == created[0].json()
    pg_run(api, go())


def test_rate_limit_per_key_and_per_session(api, monkeypatch):
    async def go():
        monkeypatch.setenv("PV_RATE_LIMIT_PER_MINUTE", "3")
        cid, H = await tenant()
        _, key_one = await mk_key(cid, [])
        _, key_two = await mk_key(cid, [])
        statuses = []
        for i in range(5):
            r = await call("GET", "/v2/account", headers=key_auth(key_one))
            statuses.append(r.status_code)
            if r.status_code == 200:
                assert r.headers["x-ratelimit-limit"] == "3"
                assert r.headers["x-ratelimit-remaining"] == str(2 - i)
        assert statuses == [200, 200, 200, 429, 429]
        assert err(r) == "rate_limited" and 1 <= int(r.headers["retry-after"]) <= 61
        assert r.headers["x-ratelimit-remaining"] == "0"
        # the limit is per key and per session, not per customer
        assert (await call("GET", "/v2/account", headers=key_auth(key_two))).status_code == 200
        assert (await call("GET", "/v2/account", headers=H)).status_code == 200
        # an unauthenticated request is refused before it is counted
        for _ in range(5):
            assert (await call("GET", "/v2/account", headers=key_auth(key_two + "x"))).status_code == 401
        assert (await call("GET", "/v2/account", headers=key_auth(key_two))).status_code == 200
        monkeypatch.delenv("PV_RATE_LIMIT_PER_MINUTE")
        from pv import limits
        assert limits.rate_limit_per_minute() == 600
    pg_run(api, go())


def test_limits_fail_closed_without_redis(pg, no_redis, switch):
    async def go():
        cid, H = await tenant()
        number = await mk_number(cid)
        _, key = await mk_key(cid, [])
        for headers in (H, key_auth(key)):
            for method, path, body in (("GET", "/v2/account", None), ("GET", "/v2/calls", None),
                                       ("POST", "/v2/calls", call_body(number))):
                r = await call(method, path, headers=headers, json=body)
                assert r.status_code == 503 and err(r) == "limits_unavailable", (method, path)
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
        # authentication still comes first, and the public document needs no limiter
        assert (await call("GET", "/v2/account")).status_code == 401
        assert (await call("GET", "/v2/openapi.json")).status_code == 200
    pg.run(go())


def test_limits_fail_closed_when_redis_errors(api, redis):
    async def go():
        cid, H = await tenant()
        number = await mk_number(cid)
        redis.fail = True
        r = await call("POST", "/v2/calls", headers={**H, "Idempotency-Key": "while-down"},
                       json=call_body(number))
        assert r.status_code == 503 and err(r) == "limits_unavailable"
        redis.fail = False
        # nothing was done, so the same key may be sent again
        r = await call("POST", "/v2/calls", headers={**H, "Idempotency-Key": "while-down"},
                       json=call_body(number))
        assert r.status_code == 201

        # the call-rate counters fail closed on their own as well
        from pv import limits
        from pv.errors import PVError
        redis.fail = True
        with pytest.raises(PVError) as e:
            await limits.check_call_rate(cid, 5, 60)
        assert e.value.code == "limits_unavailable" and e.value.status_code == 503
    pg_run(api, go())


def test_a_body_that_is_too_large_is_refused(api):
    async def go():
        cid, H = await tenant()
        r = await call("POST", "/v2/calls", headers={**H, "Content-Type": "application/json"},
                       content=b'{"from": "' + b"1" * (300 * 1024) + b'"}')
        assert r.status_code == 413 and err(r) == "body_too_large"
    pg_run(api, go())


# ---------------------------------------------------------------------------
# POST /v2/calls
# ---------------------------------------------------------------------------

def test_create_call_queues_and_answers_at_once(api, callbacks):
    async def go():
        from pv import dispatcher, ids
        cid, H = await tenant()
        number = await mk_number(cid)
        r = await call("POST", "/v2/calls", headers=H, json={
            "from": number, "to": "6175550199", "url": "https://app.example.com/voice?x=1&y=2",
            "method": "GET", "fallback_url": "https://app.example.com/fallback",
            "status_callback": "https://app.example.com/status",
            "status_callback_events": ["completed", "answered", "answered"],
            "timeout": 25, "time_limit": 90})
        assert r.status_code == 201, r.text
        body = r.json()
        assert set(body) == CALL_KEYS
        assert ids.is_call_sid(body["call_sid"]) and body["account_sid"] == await account_sid(cid)
        assert (body["status"], body["direction"]) == ("queued", "outbound-api")
        assert (body["from"], body["to"], body["number_did"]) == (number, "+16175550199", number)
        assert body["voice_url"] == "https://app.example.com/voice?x=1&y=2" and body["voice_method"] == "GET"
        assert body["status_callback_events"] == ["answered", "completed"]
        assert (body["ring_timeout_seconds"], body["max_duration_seconds"]) == (25, 90)
        assert ISO_Z.match(body["queued_at"]) and ISO_Z.match(body["created_at"])
        assert body["started_at"] is None and body["price"] is None and body["legs"] == []
        assert "node" not in body and "customer_id" not in body
        # answered before anything was sent to FreeSWITCH; the dispatcher was woken
        assert switch_commands(api) == [] and dispatcher.wake_event().is_set()
        assert await dispatcher.run_once() == 1
        await dispatcher.drain_watchers()

        # defaults, and the balance caps the duration
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
        body = r.json()
        assert (body["voice_method"], body["status_callback_events"], body["ring_timeout_seconds"],
                body["max_duration_seconds"]) == ("POST", ["completed"], 60, 14400)
        await ex("UPDATE customers SET balance = 0.02 WHERE id = $1", cid)
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number, time_limit=3600))
        assert r.status_code == 201 and 0 < r.json()["max_duration_seconds"] < 3600
        timeline = (await call("GET", f"/v2/calls/{body['call_sid']}/events", headers=H)).json()
        assert [e["type"] for e in timeline["data"]] == ["call.queued"]
    pg_run(api, go())


def switch_commands(_api):
    from services import esl_client
    return esl_client.get_esl_client().commands


@pytest.mark.parametrize("change", [
    {"from": None}, {"to": None}, {"url": None}, {"url": ""}, {"url": 5}, {"from": "+1 617 555 0100"},
    {"to": "tel:+16175550199"}, {"to": "+1617555019912345678901"}, {"method": "PUT"},
    {"timeout": 4}, {"timeout": 121}, {"timeout": "soon"}, {"time_limit": 0},
    {"time_limit": 14401}, {"status_callback_events": ["hung-up"]},
    {"status_callback_events": "completed"}, {"caller_id": "+19005550100"}, {"webhook_url": "x"},
])
def test_create_call_refuses_a_malformed_body(api, change):
    async def go():
        cid, H = await tenant()
        body = {k: v for k, v in {**call_body(await mk_number(cid)), **change}.items() if v is not None}
        r = await call("POST", "/v2/calls", headers=H, json=body)
        assert r.status_code == 422 and err(r) == "invalid_request", r.text
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
    pg_run(api, go())


def test_from_must_be_an_enabled_number_of_the_customer(api):
    async def go():
        cid, H = await tenant()
        other, _ = await tenant()
        mine = await mk_number(cid)
        disabled = await mk_number(cid, enabled=False)
        assigned_only = await mk_inventory(cid)                 # assigned, not attached
        theirs = await mk_number(other)
        for number in (disabled, assigned_only, theirs, "+16175559999"):
            r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
            assert r.status_code == 422 and err(r) == "invalid_from_number", number
        # the same answer for someone else's number and a number nobody has
        a = (await call("POST", "/v2/calls", headers=H, json=call_body(theirs))).json()["error"]["message"]
        b = (await call("POST", "/v2/calls", headers=H, json=call_body("+16175559999"))).json()["error"]["message"]
        assert a == b
        # any usual spelling of the customer's own number is that number
        for spelling in (mine, mine[1:], mine[2:]):
            r = await call("POST", "/v2/calls", headers=H, json=call_body(spelling))
            assert r.status_code == 201 and r.json()["from"] == mine, spelling
        await ex("UPDATE customers SET status = 'suspended' WHERE id = $1", cid)
        r = await call("POST", "/v2/calls", headers=H, json=call_body(mine))
        assert r.status_code == 403 and err(r) == "account_not_active"
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 3
    pg_run(api, go())


EMERGENCY = ["911", "+911", "1911", "+1911", "933", "+1933", "988", "411", "611", "+1211"]
NOT_ALLOWED = ["+19005550100", "9005550100", "+16179765550", "+18095550100", "+18765550100",
               "+12425550100", "+19115550100", "+442071234567", "+4915112345678", "+11234567890",
               "5550100", "+10005550100"]


def test_emergency_and_premium_destinations_are_refused_before_anything_leaves(api):
    async def go():
        cid, H = await tenant()
        _, key = await mk_key(cid, [])
        number = await mk_number(cid)
        for to in EMERGENCY:
            for headers in (H, key_auth(key)):
                r = await call("POST", "/v2/calls", headers=headers, json=call_body(number, to=to))
                assert r.status_code == 422 and err(r) == "emergency_not_supported", to
        for to in NOT_ALLOWED:
            r = await call("POST", "/v2/calls", headers=H, json=call_body(number, to=to))
            assert r.status_code == 422 and err(r) == "destination_not_allowed", (to, r.text)
        # nothing was queued, so nothing can ever be dialled
        from pv import dispatcher
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
        assert await dispatcher.run_once() == 0 and switch_commands(api) == []

        # international calling on: still never emergency or premium
        await ex("UPDATE customers SET international_calling_enabled = true WHERE id = $1", cid)
        for to in EMERGENCY:
            r = await call("POST", "/v2/calls", headers=H, json=call_body(number, to=to))
            assert err(r) == "emergency_not_supported", to
        for to in ("+19005550100", "+16179765550", "+19115550100", "+11234567890", "5550100"):
            r = await call("POST", "/v2/calls", headers=H, json=call_body(number, to=to))
            assert err(r) == "destination_not_allowed", to
        # a non-US NANP number is now a destination; with no rate for it there is
        # no balance for it either (pv_max_call_seconds is 0)
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number, to="+442071234567"))
        assert (r.status_code, err(r)) == (402, "insufficient_balance") if r.status_code != 201 else True
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number, to="+18095550100"))
        assert r.status_code == 201 and r.json()["to"] == "+18095550100"
    pg_run(api, go())


def test_destination_policy_matches_the_engines():
    """``pv.policy`` is the twin of lib/outbound_policy.lua: the same tables."""
    from pv import policy
    lua = (h.REPO / "docker/freeswitch/scripts/lib/outbound_policy.lua").read_text()
    block = lua[lua.index("M.NON_US_CA_NPAS = {"):lua.index("-- to_nanp(value)")]
    assert set(re.findall(r'\["(\d{3})"\]', block)) == policy.NON_US_CA_NPAS
    assert 'M.PREMIUM_NPAS = { ["900"] = true }' in lua and policy.PREMIUM_NPAS == {"900"}
    assert 'M.PREMIUM_NXXS = { ["976"] = true }' in lua and policy.PREMIUM_NXXS == {"976"}
    for value, expected in (("911", True), ("+1911", True), ("1933", True), ("988", True),
                            ("211", True), ("9110", False), ("+16175550100", False),
                            ("19115550100", False), ("9-1-1", False), (None, False), (911, False)):
        assert policy.is_emergency(value) is expected, value
    ok = policy.check_destination("16175550199", international_enabled=False)
    assert ok == ("+16175550199", "6175550199", True)
    assert policy.check_destination("+442071234567", international_enabled=True) == (
        "+442071234567", "442071234567", False)


def test_create_call_urls(api):
    async def go():
        cid, H = await tenant()
        other, _ = await tenant()
        number = await mk_number(cid)
        flow = (await q1("INSERT INTO ivr_flows (customer_id, name, flow_config) VALUES ($1, 'mine', '{}') RETURNING id", cid))["id"]
        theirs = (await q1("INSERT INTO ivr_flows (customer_id, name, flow_config) VALUES ($1, 'theirs', '{}') RETURNING id",
                           other))["id"]
        bad = ["http://127.0.0.1:8088/voicemail/pin/verify", f"http://127.0.0.1:8088/ivr/webhook/{theirs}",
               "http://127.0.0.1:8088/v2/hello", "http://10.0.0.8/x", "https://192.168.1.4/x",
               "https://localhost/x", "http://169.254.169.254/latest/meta-data", "ftp://app.example.com/x",
               "https://user:pw@app.example.com/x", "https://app.example.com/x,y=1",
               "https://app.example.com/${x}", "https://app.example.com/a b", "not a url"]
        for field in ("url", "fallback_url", "status_callback"):
            for url in bad:
                r = await call("POST", "/v2/calls", headers=H, json=call_body(number, **{field: url}))
                assert r.status_code == 422 and err(r) == "invalid_url", (field, url, r.text)
                assert field in r.json()["error"]["message"]
        assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
        # the customer's own hosted flow is the one internal URL they may name
        r = await call("POST", "/v2/calls", headers=H,
                       json=call_body(number, url=f"http://127.0.0.1:8088/ivr/webhook/{flow}"))
        assert r.status_code == 201, r.text
    pg_run(api, go())


def test_create_call_checks_run_in_the_contracts_order(pg, no_redis, switch):
    """body -> from -> destination -> URLs -> rate/concurrency -> balance.
    Each request below is wrong in several ways; the answer names the first."""
    async def go():
        cid, H0 = await tenant(balance=0)
        number = await mk_number(cid)

        async def post(headers, **over):
            return await call("POST", "/v2/calls", headers=headers, json=call_body(number, **over))

        return cid, number, post
    cid, number, post = pg.run(go())

    async def go2():
        from db import redis_client as cache
        from test_pv_core import FakeRedis
        uid = await mk_user(cid)
        H = bearer(uid, "user", cid)
        cache.client = FakeRedis()                       # the request limiter works ...
        hit_keys = cache.client.counts
        try:
            wrong = dict(to="911", url="http://10.0.0.8/x")
            r = await call("POST", "/v2/calls", headers=H, json={**call_body("+16175559999", **wrong), "timeout": 1})
            assert err(r) == "invalid_request"                                  # body first
            r = await call("POST", "/v2/calls", headers=H, json=call_body("+16175559999", **wrong))
            assert err(r) == "invalid_from_number"                              # then from
            r = await post(H, **wrong)
            assert err(r) == "emergency_not_supported"                          # then destination
            r = await post(H, url="http://10.0.0.8/x")
            assert err(r) == "invalid_url"                                      # then URLs
            # nothing so far touched the call-rate counters or the balance
            assert not any(k.startswith(("pv:cps:", "pv:cpm:")) for k in hit_keys)

            real_pipeline = cache.client.pipeline

            class CallCountersDown:
                """The request limiter answers; the call counters do not."""
                def __init__(self):
                    self.inner = real_pipeline()
                    self.is_call = False

                def incr(self, key):
                    self.is_call = key.startswith(("pv:cps:", "pv:cpm:"))
                    self.inner.incr(key)

                def expire(self, key, ttl):
                    self.inner.expire(key, ttl)

                async def execute(self):
                    if self.is_call:
                        raise ConnectionError("down")
                    return await self.inner.execute()
            cache.client.pipeline = lambda transaction=True: CallCountersDown()
            r = await post(H)
            assert (r.status_code, err(r)) == (503, "limits_unavailable")      # rate before balance
            cache.client.pipeline = real_pipeline

            await ex("UPDATE customers SET max_concurrent_calls = 0 WHERE id = $1", cid)
            r = await post(H)
            assert (r.status_code, err(r)) == (429, "concurrency_limit_reached")  # concurrency before balance
            await ex("UPDATE customers SET max_concurrent_calls = 30 WHERE id = $1", cid)
            r = await post(H)
            assert (r.status_code, err(r)) == (402, "insufficient_balance")     # balance last
            assert await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid) == []
            await ex("UPDATE customers SET balance = 5 WHERE id = $1", cid)
            assert (await post(H)).status_code == 201
        finally:
            cache.client = None
    pg.run(go2())


def test_call_rate_and_concurrency_limits(api, redis, monkeypatch):
    async def go():
        from pv import limits
        monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_000.5)   # one second, one minute
        cid, H = await tenant(max_concurrent=3)
        number = await mk_number(cid)
        tier = (await q1("SELECT t.cps_limit FROM customers c JOIN cps_tiers t ON t.id = c.api_tier_id "
                         "WHERE c.id = $1", cid))["cps_limit"]
        assert (await call("GET", "/v2/account", headers=H)).json()["limits"] == {
            "calls_per_second": tier, "calls_per_minute": 60, "concurrent_calls": 3,
            "max_call_seconds": 14400}

        statuses = [(await call("POST", "/v2/calls", headers=H, json=call_body(number))).status_code
                    for _ in range(3)]
        assert statuses == [201, 201, 201]
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
        assert (r.status_code, err(r)) == (429, "concurrency_limit_reached")
        # a finished call frees its slot
        first = (await q1("SELECT call_sid FROM pv_calls WHERE customer_id = $1 LIMIT 1", cid))["call_sid"]
        await apply(ev(first, cid, "call.completed", {"status": "completed"}))
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
        assert r.status_code == 201

        # calls per second (the tier)
        await ex("UPDATE customers SET max_concurrent_calls = 1000 WHERE id = $1", cid)
        redis.counts.clear()
        statuses = [(await call("POST", "/v2/calls", headers=H, json=call_body(number)))
                    for _ in range(tier + 1)]
        assert [r.status_code for r in statuses] == [201] * tier + [429]
        assert err(statuses[-1]) == "call_rate_limited" and statuses[-1].headers["retry-after"] == "1"

        # calls per minute (customers.cpm_limit)
        await ex("UPDATE customers SET cpm_limit = 2 WHERE id = $1", cid)
        redis.counts.clear()
        monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_001.5)
        assert (await call("POST", "/v2/calls", headers=H, json=call_body(number))).status_code == 201
        monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_002.5)
        assert (await call("POST", "/v2/calls", headers=H, json=call_body(number))).status_code == 201
        monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_003.5)
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number))
        assert (r.status_code, err(r)) == (429, "call_rate_limited")
        assert 1 <= int(r.headers["retry-after"]) <= 61
    pg_run(api, go())


def test_two_requests_cannot_both_take_the_last_call_slot(api):
    async def go():
        cid, H = await tenant(max_concurrent=1)
        number = await mk_number(cid)
        responses = await asyncio.gather(*[
            call("POST", "/v2/calls", headers=H, json=call_body(number)) for _ in range(5)])
        assert sorted(r.status_code for r in responses) == [201, 429, 429, 429, 429]
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 1
    pg_run(api, go())


# ---------------------------------------------------------------------------
# Calls: read, list, timeline, actions
# ---------------------------------------------------------------------------

def test_a_finished_call_shows_completed_with_its_price_quality_and_legs(api, callbacks):
    async def go():
        from pv import ids
        cid, H = await tenant()
        number = await mk_number(cid)
        sid = (await call("POST", "/v2/calls", headers=H, json=call_body(number))).json()["call_sid"]
        for i, (event_type, detail) in enumerate((
                ("call.initiated", {"node": "east-fs-1"}), ("call.ringing", {}), ("call.answered", {}),
                ("call.completed", {"status": "completed", "hangup_cause": "NORMAL_CLEARING",
                                    "sip_code": 200, "duration_seconds": 61}))):
            await apply(ev(sid, cid, event_type, detail, at=T0 + timedelta(seconds=i)))
        child = new_sid()
        await apply(ev(child, cid, "call.initiated", {"direction": "outbound-dial", "from": number,
                                                      "to": "+13105550123", "parent_call_sid": sid}))
        await ex("UPDATE pv_calls SET price = 0.0204, price_unit = 'USD', billed_seconds = 66, "
                 "rated_at = NOW() WHERE call_sid = $1", sid)
        await ex(
            """INSERT INTO cdrs (uuid, customer_id, product_type, direction, caller_id, destination,
                                 start_time, end_time, mos, packet_loss_pct, jitter_avg_ms,
                                 freeswitch_node)
               VALUES ($1, $2, 'api', 'outbound', $3, '+16175550199', $4, $4, 4.21, 0.5, 3.25,
                       'east-fs-1')""",
            ids.call_uuid_from_sid(sid), cid, number, T0)

        body = (await call("GET", f"/v2/calls/{sid}", headers=H)).json()
        assert set(body) == CALL_KEYS
        assert (body["status"], body["duration_seconds"], body["hangup_cause"], body["sip_code"]) == (
            "completed", 61, "NORMAL_CLEARING", 200)
        assert (body["price"], body["price_unit"], body["billed_seconds"]) == ("0.020400", "USD", 66)
        assert ISO_Z.match(body["rated_at"]) and ISO_Z.match(body["ended_at"])
        assert body["started_at"] == "2031-03-04T15:00:00.000Z"
        assert body["answered_at"] == "2031-03-04T15:00:02.000Z"
        assert body["quality"] == {"inbound": {"mos": 4.21, "loss_percent": 0.5, "jitter_ms": 3.25},
                                   "outbound": None}
        assert body["legs"] == [child]
        # the node that carried the call is nobody's business
        assert "east-fs-1" not in str(body)
        leg = (await call("GET", f"/v2/calls/{child}", headers=H)).json()
        assert leg["parent_call_sid"] == sid and leg["quality"] is None and leg["legs"] == []
    pg_run(api, go())


def test_list_filters(api, callbacks):
    async def go():
        cid, H = await tenant()
        number, second = await mk_number(cid), await mk_number(cid)
        a = (await call("POST", "/v2/calls", headers=H, json=call_body(number))).json()["call_sid"]
        b = (await call("POST", "/v2/calls", headers=H,
                        json=call_body(second, to="+13105550123"))).json()["call_sid"]
        inbound = new_sid()
        await apply(ev(inbound, cid, "call.initiated",
                       {**INBOUND, "to": number, "number_did": number}, at=T0))
        child = new_sid()
        await apply(ev(child, cid, "call.initiated", {"direction": "outbound-dial", "from": number,
                                                      "to": "+13105550123", "parent_call_sid": inbound},
                       at=T0 + timedelta(hours=2)))
        await apply(ev(a, cid, "call.completed", {"status": "busy"}))

        async def found(query):
            r = await call("GET", f"/v2/calls?{query}", headers=H)
            assert r.status_code == 200, r.text
            return {c["call_sid"] for c in r.json()["data"]}

        assert await found("status=busy") == {a}
        assert await found("status=queued") == {b}
        assert await found("direction=inbound") == {inbound}
        assert await found("direction=outbound-api") == {a, b}
        assert await found("to=%2B13105550123") == {b, child}
        assert await found("to=3105550123") == {b, child}
        assert await found(f"from={second.replace('+', '%2B')}") == {b}
        assert await found(f"number={number.replace('+', '%2B')}") == {a, inbound}
        assert await found(f"parent_call_sid={inbound}") == {child}
        assert await found("started_after=2031-03-04T16:00:00Z&started_before=2031-03-04T18:00:00Z") == {child}
        assert await found("started_before=2031-03-04T15:00:01Z") == {inbound, a, b}
        assert await found("started_after=2031-03-04T00:00:00Z&started_before=2031-03-04T15:00:01Z") == {
            inbound}
        assert await found("status=queued&direction=inbound") == set()
        for bad in ("direction=sideways", "parent_call_sid=CA1", "to=abc", "started_after=tomorrow"):
            r = await call("GET", f"/v2/calls?{bad}", headers=H)
            assert r.status_code == 422 and err(r) == "invalid_request", bad
    pg_run(api, go())


@pytest.mark.parametrize("direction", ["inbound", "outbound-api"])
def test_actions_on_a_live_call(api, callbacks, direction):
    async def go():
        from pv import ids
        cid, H = await tenant()
        _, key = await mk_key(cid, ["calls:write", "calls:read"])
        if direction == "inbound":
            sid = new_sid()
            await apply(ev(sid, cid, "call.initiated", INBOUND))
        else:
            sid = await queued_call(cid)
            await ex("UPDATE pv_calls SET dispatched_at = NOW() WHERE call_sid = $1", sid)
            await apply(ev(sid, cid, "call.initiated"))
        uuid = ids.call_uuid_from_sid(sid)
        url = f"/v2/calls/{sid}/actions"

        r = await call("POST", url, headers=H, json={"action": "send_digits", "digits": "1"})
        assert r.status_code == 409 and err(r) == "call_not_in_progress"
        await apply(ev(sid, cid, "call.answered"))

        for body in ({"action": "transfer"}, {"action": "redirect"}, {"action": "send_digits"},
                     {"action": "send_digits", "digits": "1 2"}, {"action": "send_digits", "digits": "w1"},
                     {"action": "hangup", "cause": "x"}, {"action": "redirect", "url": "https://a.example.com/",
                                                          "method": "PUT"}, {}):
            r = await call("POST", url, headers=H, json=body)
            assert r.status_code == 422 and err(r) == "invalid_request", body
        r = await call("POST", url, headers=H, json={"action": "redirect", "url": "http://10.0.0.8/x"})
        assert r.status_code == 422 and err(r) == "invalid_url"
        assert switch_commands(api) == []

        r = await call("POST", url, headers=key_auth(key),
                       json={"action": "redirect", "url": "https://app.example.com/next", "method": "GET"})
        assert r.status_code == 200 and r.json()["call_sid"] == sid and set(r.json()) == CALL_KEYS
        r = await call("POST", url, headers=H, json={"action": "send_digits", "digits": "12#"})
        assert r.status_code == 200
        r = await call("POST", url, headers=H, json={"action": "hangup"})
        assert r.status_code == 200 and r.json()["status"] == "in-progress"
        assert switch_commands(api) == [f"uuid_transfer {uuid} pv_reenter XML pv_control",
                                        f"uuid_send_dtmf {uuid} 12#", f"uuid_kill {uuid} NORMAL_CLEARING"]
        timeline = (await call("GET", f"/v2/calls/{sid}/events", headers=H)).json()["data"]
        commands = [e["detail"] for e in timeline if e["type"] == "command"]
        assert commands == [{"action": "redirect", "url": "https://app.example.com/next", "method": "GET"},
                            {"action": "send_digits", "digits": "12#"}, {"action": "hangup"}]

        await apply(ev(sid, cid, "call.completed", {"status": "completed"}))
        for body in ({"action": "hangup"}, {"action": "send_digits", "digits": "1"},
                     {"action": "redirect", "url": "https://app.example.com/next"}):
            r = await call("POST", url, headers=H, json=body)
            assert r.status_code == 409 and err(r) == "call_not_active", body
        r = await call("POST", f"/v2/calls/{new_sid()}/actions", headers=H, json={"action": "hangup"})
        assert r.status_code == 404 and err(r) == "call_not_found"
    pg_run(api, go())


def test_actions_when_freeswitch_cannot_be_reached(api, callbacks, switch):
    async def go():
        cid, H = await tenant()
        sid = new_sid()
        await apply(ev(sid, cid, "call.initiated", INBOUND))
        await apply(ev(sid, cid, "call.answered"))
        switch.control = None
        for body in ({"action": "hangup"}, {"action": "send_digits", "digits": "1"},
                     {"action": "redirect", "url": "https://app.example.com/next"}):
            r = await call("POST", f"/v2/calls/{sid}/actions",
                           headers={**H, "Idempotency-Key": "act-" + body["action"]}, json=body)
            assert r.status_code == 503 and err(r) == "switch_unavailable", body
        assert await q("SELECT 1 FROM pv_call_commands WHERE call_sid = $1", sid) == []
        assert await q("SELECT 1 FROM pv_idempotency WHERE customer_id = $1", cid) == []
    pg_run(api, go())


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

def test_numbers(api):
    async def go():
        cid, H = await tenant()
        other, HO = await tenant()
        assigned = await mk_inventory(cid)
        body = {"did": assigned, "voice_url": "https://app.example.com/voice"}
        # what can be attached: assigned to this customer and used by no product
        reserved = await mk_inventory(cid, "reserved")
        theirs = await mk_inventory(other)
        rcf = await mk_inventory(cid)
        await ex("INSERT INTO rcf_numbers (did, customer_id, forward_to) VALUES ($1, $2, '+16175550111')",
                 rcf, cid)
        await ex("UPDATE did_inventory SET city = 'SALEM', state = 'MA' WHERE did = $1", assigned)
        r = await call("GET", "/v2/numbers/attachable", headers=H)
        assert r.status_code == 200 and r.json() == {
            "data": [{"did": assigned, "label": "SALEM, MA"}], "next_cursor": None}
        assert (await call("GET", "/v2/numbers/attachable", headers=HO)).json()["data"] == [
            {"did": theirs, "label": theirs}]

        r = await call("POST", "/v2/numbers", headers=H, json=body)
        assert r.status_code == 201, r.text
        assert (await call("GET", "/v2/numbers/attachable", headers=H)).json()["data"] == []
        number = r.json()
        assert set(number) == {"did", "enabled", "voice_url", "voice_method", "fallback_url",
                               "status_callback", "status_callback_events", "created_at", "flow"}
        assert number["flow"] is None
        assert number == {**number, "did": assigned, "enabled": True, "voice_method": "POST",
                          "fallback_url": None, "status_callback": None,
                          "status_callback_events": ["completed"]}
        assert (await q1("SELECT customer_id FROM api_dids WHERE did = $1", assigned))["customer_id"] == cid

        r = await call("POST", "/v2/numbers", headers=H, json=body)
        assert r.status_code == 409 and err(r) == "number_in_use"

        # the existing ownership rule: only a number ASSIGNED to this customer
        available = await mk_inventory(None, "available")
        for did_, status, code in ((reserved, 409, "number_pending"),
                                   (available, 403, "number_not_assigned"),
                                   (theirs, 403, "number_not_assigned"),
                                   ("+16175558888", 403, "number_not_assigned"),
                                   (rcf, 409, "number_in_use")):
            r = await call("POST", "/v2/numbers", headers=H, json={**body, "did": did_})
            assert (r.status_code, err(r)) == (status, code), did_
        # the refusals do not say whose a number is
        a = await call("POST", "/v2/numbers", headers=H, json={**body, "did": theirs})
        b = await call("POST", "/v2/numbers", headers=H, json={**body, "did": "+16175558888"})
        assert a.json()["error"]["message"] == b.json()["error"]["message"]

        for bad in ({"did": assigned}, {**body, "voice_url": "http://10.0.0.8/x"},
                    {**body, "status_callback": "https://app.example.com/a,b"}):
            r = await call("POST", "/v2/numbers", headers=H, json=bad)
            assert r.status_code == 422, bad

        url = f"/v2/numbers/{assigned}"
        r = await call("PATCH", url, headers=H, json={
            "voice_method": "GET", "fallback_url": "https://app.example.com/fb",
            "status_callback": "https://app.example.com/status",
            "status_callback_events": ["ringing", "initiated", "completed"], "enabled": False})
        assert r.status_code == 200, r.text
        assert r.json() == {**number, "voice_method": "GET", "enabled": False,
                            "fallback_url": "https://app.example.com/fb",
                            "status_callback": "https://app.example.com/status",
                            "status_callback_events": ["initiated", "ringing", "completed"]}
        r = await call("PATCH", url, headers=H, json={"fallback_url": None})
        assert r.status_code == 200 and r.json()["fallback_url"] is None
        assert r.json()["status_callback"] == "https://app.example.com/status"
        for bad, code in (({}, "invalid_request"), ({"voice_url": None}, "invalid_request"),
                          ({"voice_url": "https://localhost/x"}, "invalid_url"),
                          ({"did": "+16175550000"}, "invalid_request"),
                          ({"enabled": None}, "invalid_request"),
                          ({"status_callback_events": ["nope"]}, "invalid_request")):
            r = await call("PATCH", url, headers=H, json=bad)
            assert r.status_code == 422 and err(r) == code, bad

        assert (await call("GET", url, headers=H)).json()["enabled"] is False
        assert (await call("GET", f"/v2/numbers/{assigned[2:]}", headers=H)).json()["did"] == assigned
        listed = (await call("GET", "/v2/numbers?limit=1", headers=H)).json()
        assert [n["did"] for n in listed["data"]] == [assigned] and listed["next_cursor"] is None
        assert (await call("GET", "/v2/numbers", headers=HO)).json()["data"] == []

        # a disabled number places no calls
        r = await call("POST", "/v2/calls", headers=H, json=call_body(assigned))
        assert err(r) == "invalid_from_number"

        r = await call("DELETE", url, headers=H)
        assert r.status_code == 200 and r.json() == {"did": assigned, "deleted": True}
        assert (await call("GET", url, headers=H)).status_code == 404
        assert (await call("DELETE", url, headers=H)).status_code == 404
        # it stays assigned to the customer and can be attached again
        assert (await q1("SELECT status FROM did_inventory WHERE did = $1", assigned))["status"] == "assigned"
        assert (await call("POST", "/v2/numbers", headers=H, json=body)).status_code == 201
    pg_run(api, go())


# ---------------------------------------------------------------------------
# Account and the hello document
# ---------------------------------------------------------------------------

def test_account(api):
    async def go():
        cid, H = await tenant(international=True)
        body = (await call("GET", "/v2/account", headers=H)).json()
        assert set(body) == {"account_sid", "name", "status", "limits", "pricing", "balance",
                             "features", "hello_url"}
        assert body["balance"] == {"available": "10.0000", "currency": "USD"}
        await ex("UPDATE customers SET balance = -2.5, credit_limit = 4 WHERE id = $1", cid)
        assert (await call("GET", "/v2/account", headers=H)).json()["balance"]["available"] == "1.5000"
        await ex("UPDATE customers SET balance = 10, credit_limit = 0 WHERE id = $1", cid)
        assert body["account_sid"] == await account_sid(cid) and body["status"] == "active"
        assert set(body["limits"]) == {"calls_per_second", "calls_per_minute", "concurrent_calls",
                                       "max_call_seconds"}
        fee = (await q1("SELECT t.per_call_fee FROM customers c JOIN cps_tiers t ON t.id = c.api_tier_id "
                        "WHERE c.id = $1", cid))["per_call_fee"]
        assert body["pricing"] == {"per_call_fee": format(fee, "f"), "currency": "USD"}
        assert body["features"] == {"international_calling": True, "emergency_calling": False}
        assert str(cid) not in (body["account_sid"], body["name"]) and "id" not in body
        # no tier: no fee, and it is said as zero, not guessed
        await ex("UPDATE customers SET api_tier_id = NULL WHERE id = $1", cid)
        body = (await call("GET", "/v2/account", headers=H)).json()
        assert body["pricing"]["per_call_fee"] == "0" and body["limits"]["calls_per_second"] == 5
    pg_run(api, go())


def test_hello_document(api):
    async def go():
        cid, H = await tenant()
        other, HO = await tenant()
        number = await mk_number(cid)
        mine = (await call("GET", "/v2/account", headers=H)).json()["hello_url"]
        theirs = (await call("GET", "/v2/account", headers=HO)).json()["hello_url"]
        assert mine.startswith("http://127.0.0.1:8088/v2/hello?account=AC") and mine != theirs
        path = mine[len("http://127.0.0.1:8088"):]

        for method in ("GET", "POST"):
            r = await call(method, path)                    # no credential: the signature is one
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/xml")
            assert r.text.startswith("<?xml") and "<Say>" in r.text and "<Hangup/>" in r.text
            assert r.headers["x-request-id"]
        sid = await account_sid(cid)
        for bad in ("/v2/hello", f"/v2/hello?account={sid}", f"/v2/hello?account={sid}&sig=" + "0" * 64,
                    path.replace(sid, await account_sid(other)), path[:-1], path + "0",
                    "/v2/hello?account=AC123&sig=x"):
            r = await call("GET", bad)
            assert r.status_code == 401 and err(r) == "unauthorized", bad

        # the first call: the account's own hello document, and only its own
        r = await call("POST", "/v2/calls", headers=H, json=call_body(number, url=mine))
        assert r.status_code == 201 and r.json()["voice_url"] == mine
        for url in (theirs, mine + "&x=1", mine.replace("/v2/hello", "/v2/account")):
            r = await call("POST", "/v2/calls", headers=H, json=call_body(number, url=url))
            assert r.status_code == 422 and err(r) == "invalid_url", url
    pg_run(api, go())


# ---------------------------------------------------------------------------
# The curated OpenAPI document
# ---------------------------------------------------------------------------

API_A_ROUTES = {
    ("get", "/v2/account"), ("post", "/v2/calls"), ("get", "/v2/calls"),
    ("get", "/v2/calls/{call_sid}"), ("get", "/v2/calls/{call_sid}/events"),
    ("post", "/v2/calls/{call_sid}/actions"), ("get", "/v2/numbers"), ("post", "/v2/numbers"),
    ("get", "/v2/numbers/attachable"),
    ("get", "/v2/numbers/{did}"), ("patch", "/v2/numbers/{did}"), ("delete", "/v2/numbers/{did}"),
    ("get", "/v2/keys"), ("post", "/v2/keys"), ("delete", "/v2/keys/{key_id}"),
}
API_B_ROUTES = {
    ("get", "/v2/signing-secrets"), ("post", "/v2/signing-secrets"),
    ("delete", "/v2/signing-secrets/{secret_id}"), ("get", "/v2/webhooks/deliveries"),
    ("get", "/v2/webhooks/deliveries/{delivery_id}"),
    ("post", "/v2/webhooks/deliveries/{delivery_id}/replay"), ("get", "/v2/recordings"),
    ("get", "/v2/recordings/{recording_id}"), ("post", "/v2/recordings/{recording_id}/media-link"),
    ("delete", "/v2/recordings/{recording_id}"), ("get", "/v2/usage"),
}


def test_openapi_document_is_public_and_holds_only_the_public_api():
    async def go():
        r = await call("GET", "/v2/openapi.json")               # no credential
        assert r.status_code == 200 and r.headers["x-request-id"]
        spec = r.json()
        routes = {(m, p) for p, ops in spec["paths"].items() for m in ops}
        assert routes == API_A_ROUTES | API_B_ROUTES
        assert all(p.startswith("/v2/") for p in spec["paths"])
        text = r.text
        for private in ("/v1/", "/auth/", "/customers", "/carriers", "/rates", "/payphone",
                        "/freeswitch", "/ingest", "/hello", "customer_id", "require_admin"):
            assert private not in text, private
        assert spec["info"]["title"] == "Granite CRAG Programmable Voice API"
        assert set(spec["components"]["securitySchemes"]) == {"apiKey", "accountSidAndKey"}
        assert spec["security"] == [{"apiKey": []}, {"accountSidAndKey": []}]
        # what the portal application publishes at /openapi.json is this document too:
        # its own routes (admin routes included) are not documented publicly
        portal = await call("GET", "/openapi.json")
        assert portal.status_code == 200 and portal.json() == spec
        assert len(h.app().openapi()["paths"]) > 300           # they are still there, unpublished
        return spec
    spec = asyncio.run(go())

    schemas = spec["components"]["schemas"]

    def success(method, path):
        responses = spec["paths"][path][method]["responses"]
        code = next(c for c in responses if c.startswith("2"))
        return code, responses[code]["content"]["application/json"]["schema"]

    expected = {
        ("get", "/v2/account"): ("200", "Account"), ("post", "/v2/calls"): ("201", "Call"),
        ("get", "/v2/calls"): ("200", "CallList"), ("get", "/v2/calls/{call_sid}"): ("200", "Call"),
        ("get", "/v2/calls/{call_sid}/events"): ("200", "CallEventList"),
        ("post", "/v2/calls/{call_sid}/actions"): ("200", "Call"),
        ("get", "/v2/numbers"): ("200", "NumberList"), ("post", "/v2/numbers"): ("201", "Number"),
        ("get", "/v2/numbers/attachable"): ("200", "AttachableNumberList"),
        ("get", "/v2/numbers/{did}"): ("200", "Number"), ("patch", "/v2/numbers/{did}"): ("200", "Number"),
        ("delete", "/v2/numbers/{did}"): ("200", "NumberDeleted"),
        ("get", "/v2/keys"): ("200", "KeyList"), ("post", "/v2/keys"): ("201", "KeyCreated"),
        ("delete", "/v2/keys/{key_id}"): ("200", "Key"),
    }
    for (method, path), (code, model) in expected.items():
        got_code, schema = success(method, path)
        assert (got_code, schema) == (code, {"$ref": f"#/components/schemas/{model}"}), (method, path)
        operation = spec["paths"][path][method]
        assert operation["summary"] and operation["tags"]
        # errors are documented as the envelope, including 422 (never FastAPI's default shape)
        for status in ("401", "403", "404", "422", "429", "503"):
            assert operation["responses"][status]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorBody"}, (method, path, status)
    assert "HTTPValidationError" not in schemas
    # every route of the document answers a typed body, API-B's included
    for method, path in API_B_ROUTES:
        _, schema = success(method, path)
        assert schema and schema != {}, (method, path)

    call_schema = schemas["Call"]["properties"]
    assert set(call_schema) == CALL_KEYS - {"flow"}       # flows are not in the public reference
    assert call_schema["status"]["enum"] == ["queued", "initiated", "ringing", "in-progress",
                                             "completed", "busy", "no-answer", "failed", "canceled"]
    assert schemas["CallCreate"]["required"] == ["from", "to", "url"]
    assert set(schemas["CallCreate"]["properties"]) == {
        "from", "to", "url", "method", "fallback_url", "status_callback",
        "status_callback_events", "timeout", "time_limit"}
    assert set(schemas["ErrorDetail"]["properties"]) == ENVELOPE_KEYS
    assert "secret_hash" not in str(schemas) and "node" not in call_schema


def test_error_catalogue_is_one_module_and_every_code_is_declared():
    from pv import errors
    from pv.errors import PVError
    import main  # noqa: F401  (loads every route module, which declare their codes)
    for code, (status, message) in errors.CATALOGUE.items():
        assert re.match(r"^[a-z][a-z0-9_]+$", code) and 400 <= status <= 503 and message
    for code in ("too_many_secrets", "last_secret", "secret_not_found", "delivery_not_found",
                 "recording_not_found", "recording_unavailable", "invalid_range",
                 "idempotency_key_reused", "rate_limited", "limits_unavailable",
                 "destination_not_allowed", "emergency_not_supported", "insufficient_balance",
                 "call_not_active"):
        assert code in errors.CATALOGUE, code
    assert errors.CATALOGUE["insufficient_balance"][0] == 402
    with pytest.raises(KeyError):
        PVError("made_up_on_the_spot")
    with pytest.raises(ValueError):
        errors.declare("rate_limited", 400, "another meaning")
    # every code raised anywhere in pv/ is in the catalogue
    used = set()
    for path in (h.API_SRC / "pv").rglob("*.py"):
        used |= set(re.findall(r'PVError\(\s*"([a-z0-9_]+)"', path.read_text()))
    assert used and used <= set(errors.CATALOGUE), used - set(errors.CATALOGUE)


# ---------------------------------------------------------------------------
# The legacy /v1/calls routes are wrappers over the same code
# ---------------------------------------------------------------------------

def test_legacy_call_routes_share_the_new_state(api, callbacks):
    async def go():
        from pv import ids
        cid, H = await tenant()
        other, HO = await tenant()
        number = await mk_number(cid)
        r = await call("POST", "/v1/calls", headers=H, json={"from_did": number, "to": "+16175550199"})
        assert r.status_code == 200, r.text
        legacy = r.json()
        sid = legacy["call_sid"]
        assert legacy["status"] == "queued" and legacy["call_id"] == ids.call_uuid_from_sid(sid)
        assert switch_commands(api) == []                       # it did not wait for an answer

        # the same call through both doors
        assert (await call("GET", f"/v2/calls/{sid}", headers=H)).json()["status"] == "queued"
        await apply(ev(sid, cid, "call.answered"))
        url = f"/v1/calls/{legacy['call_id']}"
        assert (await call("GET", url, headers=H)).json()["status"] == "in-progress"
        assert (await call("GET", url[3:], headers=H)).status_code == 200      # unprefixed mount
        for headers in (HO,):
            assert (await call("GET", url, headers=headers)).status_code == 404
            r = await call("POST", url + "/update", headers=headers, json={"action": "hangup"})
            assert r.status_code == 404

        r = await call("POST", url + "/update", headers=H, json={"action": "dtmf", "digits": "5"})
        assert r.status_code == 200 and r.json()["status"] == "success"
        r = await call("POST", url + "/update", headers=H,
                       json={"action": "redirect", "target": "http://10.0.0.8/x"})
        assert r.status_code == 422
        r = await call("POST", url + "/update", headers=H, json={"action": "hangup"})
        assert r.status_code == 200
        uuid = legacy["call_id"]
        assert switch_commands(api) == [f"uuid_send_dtmf {uuid} 5", f"uuid_kill {uuid} NORMAL_CLEARING"]

        # a finished call shows completed (the old active_calls row never did)
        await apply(ev(sid, cid, "call.completed", {"status": "completed", "duration_seconds": 8,
                                                     "hangup_cause": "NORMAL_CLEARING"}))
        done = (await call("GET", url, headers=H)).json()
        assert (done["status"], done["duration_seconds"], done["hangup_cause"]) == (
            "completed", 8, "NORMAL_CLEARING")
        r = await call("POST", url + "/update", headers=H, json={"action": "hangup"})
        assert r.status_code == 409 and "detail" in r.json()   # the portal's error shape

        # the same refusals as /v2: emergency numbers never get in by the old door
        for to in ("+1911", "+19005550100"):
            r = await call("POST", "/v1/calls", headers=H, json={"from_did": number, "to": to})
            assert r.status_code == 422, to
        assert len(await q("SELECT 1 FROM pv_calls WHERE customer_id = $1", cid)) == 1
        # and no API key by the old door
        _, key = await mk_key(cid, [])
        r = await call("POST", "/v1/calls", headers=key_auth(key),
                       json={"from_did": number, "to": "+16175550199"})
        assert r.status_code == 401
    pg_run(api, go())
