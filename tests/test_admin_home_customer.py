"""Administrators with a home customer — docs/ADMIN_HOME_CUSTOMER_CONTRACT.md.

The rule: a platform administrator MAY have a home customer
(``role = 'admin'`` with ``users.customer_id`` set). Power comes from the role
only; the home customer is where their own softphone, chat, presence,
meetings, documents and voicemail live.

What is proven here, against the API's real routers and a throwaway
PostgreSQL built from docker/postgres/init/*.sql (tests/pg_harness.py):

* H1 — the user rules (create / change / sign in);
* an administrator with a home customer keeps every power (every GET route
  answers as it does for an administrator without one, lists are identical
  and cover every customer, writes on another customer succeed);
* softphone credentials, chat, presence, meetings, calendar, documents and
  voicemail work for them inside the home customer;
* no tenant gains anything (cross-customer reads and links stay refused);
* the extension-linking rule and the Build-a-Bot mail recipients.

No network: Redis is replaced by a recorder, FreeSWITCH is not connected.
They SKIP when no PostgreSQL binaries are available (set TEST_PG_BIN).

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_admin_home_customer.py -q
"""
import asyncio
import itertools
import json
import re
import types
from pathlib import Path

import pytest

import api_harness as h
from api_harness import bearer

_seq = itertools.count(1)

DOMAIN = "ahc.example"
_numbers: list[str] = []
PASSWORD = "Zq7-home-customer"
MISSING = 2_000_000_001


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


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


async def sweep(method, url, headers) -> int:
    """The status of one request; a handler that raises counts as 500. A
    mutating method is sent with an empty JSON object."""
    import httpx
    transport = httpx.ASGITransport(app=h.app(), raise_app_exceptions=False)
    body = {} if method == "GET" else {"json": {}}
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        return (await c.request(method, url, headers=headers, **body)).status_code


@pytest.fixture()
def offline(monkeypatch):
    """Any attempt to leave the machine fails at once (the database is local)."""
    import socket
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def local(host) -> bool:
        return host in ("127.0.0.1", "::1", "localhost") or str(host).startswith("/")

    def connect(sock, address):
        if isinstance(address, tuple) and not local(address[0]):
            raise OSError(f"no network in tests: {address!r}")
        return real_connect(sock, address)

    def lookup(host, *args, **kwargs):
        if not local(host):
            raise socket.gaierror(f"no network in tests: {host!r}")
        return real_lookup(host, *args, **kwargs)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)


async def mk_customer(account_type="ucaas", **cols) -> int:
    base = {"name": f"AHC {account_type} {next(_seq)}", "account_type": account_type,
            "status": "active"}
    base.update(cols)
    keys = list(base)
    row = await q1(
        f"INSERT INTO customers ({', '.join(keys)}) "
        f"VALUES ({', '.join(f'${i + 1}' for i in range(len(keys)))}) RETURNING id",
        *[base[k] for k in keys],
    )
    return row["id"]


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    row = await q1(
        "INSERT INTO users (email, password_hash, customer_id, role, name) "
        "VALUES ($1, 'not-a-hash', $2, $3, $4) RETURNING id",
        f"u{n}@{DOMAIN}", customer_id, role, f"Person {n}",
    )
    return row["id"]


async def mk_extension(customer_id, user_id=None, number=None) -> int:
    row = await q1(
        "INSERT INTO extensions (extension, customer_id, user_id, display_name, "
        "sip_password, voicemail_pin) VALUES ($1, $2, $3, 'Desk', $4, '246810') RETURNING id",
        number or str(2000 + next(_seq)), customer_id, user_id, "S" * 43,
    )
    return row["id"]


class FakeRedis:
    """Records what the API publishes; nothing leaves the process."""

    def __init__(self):
        self.published = []

    async def publish(self, channel, payload):
        self.published.append((channel, json.loads(payload)))

    async def set(self, *args, **kwargs):
        return True

    def events(self, channel, kind=None):
        return [p for c, p in self.published
                if c == channel and (kind is None or p.get("type") == kind)]


@pytest.fixture()
def world(pg, monkeypatch):
    """Two UCaaS customers (``home``, ``other``), one administrator without a
    home customer (``plain``), one whose home customer is ``home``
    (``homed``), and a tenant user in each customer. Everything this module
    creates is removed afterwards."""
    from db import redis_client
    from routers import chat

    redis = FakeRedis()

    async def get_client():
        return redis
    monkeypatch.setattr(redis_client, "get_client", get_client)
    monkeypatch.setattr(chat, "get_client", get_client)

    async def setup():
        w = types.SimpleNamespace(redis=redis, run=pg.run)
        w.home, w.other = await mk_customer(), await mk_customer()
        w.plain = await mk_user(None, "admin")
        w.homed = await mk_user(w.home, "admin")
        w.tenant = await mk_user(w.home)
        w.outsider = await mk_user(w.other)
        w.h_plain = bearer(w.plain, "admin", None)
        w.h_homed = bearer(w.homed, "admin", w.home)
        w.h_tenant = bearer(w.tenant, "user", w.home)
        w.h_outsider = bearer(w.outsider, "user", w.other)
        return w

    async def teardown():
        await ex("DELETE FROM did_inventory WHERE did = ANY($1::text[])", _numbers)
        await ex("DELETE FROM customers WHERE name LIKE 'AHC %'")
        await ex("DELETE FROM users WHERE email LIKE $1", f"%@{DOMAIN}")

    yield pg.run(setup())
    pg.run(teardown())


# ---------------------------------------------------------------------------
# H1 — the user rules
# ---------------------------------------------------------------------------

def test_an_administrator_may_have_a_home_customer(world):
    async def go():
        async def post(**body):
            body.setdefault("email", f"new{next(_seq)}@{DOMAIN}")
            body.setdefault("name", "New Person")
            body.setdefault("password", PASSWORD)
            return await call("POST", "/v1/auth/register", headers=world.h_plain, json=body)

        async def put(user_id, **body):
            return await call("PUT", f"/v1/auth/users/{user_id}", headers=world.h_plain, json=body)

        # create: no customer, or an existing one; never customer_not_allowed
        r = await post(role="admin")
        assert r.status_code == 201 and r.json()["customer_id"] is None
        r = await post(role="admin", customer_id=world.home)
        assert r.status_code == 201, r.text
        made = r.json()
        assert (made["role"], made["customer_id"], made["account_type"]) == (
            "admin", world.home, "ucaas")
        assert made["customer_name"].startswith("AHC ucaas")
        r = await post(role="admin", customer_id=MISSING)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "customer_not_found"

        # the session carries the home customer and the role; the payloads
        # describe the home customer
        login = await call("POST", "/v1/auth/login",
                           json={"email": made["email"], "password": PASSWORD})
        assert login.status_code == 200, login.text
        user = login.json()["user"]
        assert (user["role"], user["customer_id"], user["account_type"], user["has_ucaas"]) == (
            "admin", world.home, "ucaas", True)
        session = {"Authorization": f"Bearer {login.json()['access_token']}"}
        me = (await call("GET", "/v1/auth/me", headers=session)).json()
        assert (me["role"], me["customer_id"], me["customer_name"], me["has_ucaas"]) == (
            "admin", world.home, made["customer_name"], True)
        # ... and that session is an administrator's: an admin-only route answers
        assert (await call("GET", "/v1/auth/users", headers=session)).status_code == 200

        # user -> admin keeps the customer as the home customer
        member = await mk_user(world.other)
        r = await put(member, role="admin")
        assert r.status_code == 200 and (r.json()["role"], r.json()["customer_id"]) == (
            "admin", world.other)
        # ... unless customer_id: null is sent
        member2 = await mk_user(world.other)
        r = await put(member2, role="admin", customer_id=None)
        assert r.status_code == 200 and (r.json()["role"], r.json()["customer_id"]) == (
            "admin", None)
        # the home customer can be set, changed and removed later
        assert (await put(member2, customer_id=world.home)).json()["customer_id"] == world.home
        assert (await put(member2, customer_id=world.other)).json()["customer_id"] == world.other
        assert (await put(member2, customer_id=None)).json()["customer_id"] is None
        r = await put(member2, customer_id=MISSING)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "customer_not_found"

        # user / readonly still need a customer
        r = await post(role="user")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "customer_required"
        r = await put(world.homed, role="readonly", customer_id=None)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "customer_required"

        # a customer's user list includes the administrators whose home it is
        listed = (await call("GET", f"/v1/auth/users?customer_id={world.home}",
                             headers=world.h_plain)).json()
        by_id = {u["id"]: u["role"] for u in listed}
        assert by_id[world.homed] == "admin" and by_id[world.tenant] == "user"
        assert world.plain not in by_id and world.outsider not in by_id
    world.run(go())


def test_the_retired_code_is_gone_from_the_api():
    src = h.API_SRC
    hits = [str(p.relative_to(src)) for p in src.rglob("*.py")
            if "customer_not_allowed" in p.read_text()]
    assert hits == []


# ---------------------------------------------------------------------------
# Power comes from the role
# ---------------------------------------------------------------------------

def _request(claims, method="GET", path="/v1/x"):
    return types.SimpleNamespace(
        state=types.SimpleNamespace(user=claims), method=method,
        url=types.SimpleNamespace(path=path),
    )


def test_role_decides_every_dependency(world):
    """Every gate and scope helper, called directly: an administrator whose
    home customer has NO product at all is unfiltered and exempt, exactly like
    one without a home customer."""
    from fastapi import HTTPException
    from auth import dependencies as d

    async def go():
        bare = await mk_customer("rcf")                  # no UCaaS, no trunk, no bots
        homed = {"sub": "1", "role": "admin", "customer_id": bare}
        plain = {"sub": "2", "role": "admin", "customer_id": None}
        for claims in (homed, plain):
            req = _request(claims, "POST", "/v1/customers")
            assert await d.require_admin(req) is claims
            assert await d.get_customer_filter(req) is None
            assert await d.require_writer(req) is claims
            assert await d.mutations_require_writer(req) is None
            for gate in (d.require_ucaas, d.require_api_product, d.require_trunk_product,
                         d.require_rcf_product, d.require_voicemail, d.require_bots):
                assert await gate(req) is None
        assert await d.get_comms_customer(_request(homed)) == bare
        assert await d.get_comms_customer(_request(plain)) is None

        # a tenant is scoped to its customer by both helpers, gated by its
        # customer's products, and never an administrator
        tenant = {"sub": "3", "role": "user", "customer_id": bare}
        req = _request(tenant)
        assert await d.get_customer_filter(req) == bare
        assert await d.get_comms_customer(req) == bare
        for refused in (d.require_admin, d.require_ucaas, d.require_trunk_product):
            with pytest.raises(HTTPException) as exc:
                await refused(req)
            assert exc.value.status_code == 403
        # a non-administrator without a customer has no scope at all
        for role in ("user", "readonly", "", None):
            req = _request({"sub": "4", "role": role, "customer_id": None})
            for helper in (d.get_customer_filter, d.get_comms_customer):
                with pytest.raises(HTTPException) as exc:
                    await helper(req)
                assert exc.value.status_code == 403
    world.run(go())


#: Routes of the caller's own per-customer library: an administrator without a
#: home customer has none (400), one with a home customer uses the home's.
PERSONAL_LIBRARY = re.compile(r"^/v1/documents(/|$)")


#: Mutating routes left out of the sweep: with an empty body they would still
#: rewrite data that other tests in this database session rely on.
NOT_SWEPT = {
    ("POST", "/v1/numbers/reconcile"),      # rewrites the whole number inventory
    ("POST", "/v1/numbers/sync"),           # the same, after reading the carrier
}


def _routes(*methods):
    spec = h.app().openapi()
    return sorted((m.upper(), p) for p, ops in spec["paths"].items() if p.startswith("/v1/")
                  for m in ops if m.upper() in methods and (m.upper(), p) not in NOT_SWEPT)


def _get_paths():
    return [p for _m, p in _routes("GET")]


def test_every_get_route_answers_an_administrator_the_same_with_or_without_a_home(
        world, monkeypatch):
    """The whole GET surface (admin-only and tenant-scoped routes alike), with
    ids of the OTHER customer: the same status for both administrators, and
    never a refusal (401 / 403) for the one with a home customer."""
    monkeypatch.setenv("BOTS_ENABLED", "true")

    async def go():
        ext = await mk_extension(world.other, world.outsider)
        conf = (await q1(
            "INSERT INTO conferences (customer_id, name, room_number, created_by) "
            "VALUES ($1, 'Other room', '100', $2) RETURNING id", world.other, world.outsider))["id"]
        values = {
            "customer_id": world.other, "user_id": world.outsider,
            "extension_id": ext, "conference_id": conf,
            "provider": "google", "did": "+16175550100", "tfn": "+18005550100",
            "name": f"fifo_{world.other}_support", "room_name": f"room_{world.other}_100",
            "address": "0x" + "0" * 40, "cdr_uuid": "00000000-0000-0000-0000-000000000000",
            "call_id": "00000000-0000-0000-0000-000000000000",
        }

        def fill(path):
            return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), MISSING)), path)

        paths = _get_paths()
        assert len(paths) > 150
        differing, statuses = [], {}
        for path in paths:
            url = fill(path)
            plain = await sweep("GET", url, world.h_plain)
            homed = await sweep("GET", url, world.h_homed)
            statuses[path] = (plain, homed)
            if PERSONAL_LIBRARY.match(path):
                assert plain == 400 and homed in (200, 404), (path, plain, homed)
            elif plain != homed:
                differing.append((path, plain, homed))
        assert differing == []
        # the sweep reached the handlers: most routes answer, and the only
        # refusal is the FreeSWITCH webhook, which takes the ingest secret
        # and no session at all
        answered = [p for p, (_plain, homed) in statuses.items() if homed == 200]
        assert len(answered) > 70, len(answered)
        assert [p for p, (_plain, homed) in statuses.items() if homed in (401, 403)] == [
            "/v1/ivr/webhook/{flow_id}"]

        # resources of the OTHER customer are readable by both administrators
        # and by nobody in the home customer
        for url in (f"/v1/customers/{world.other}", f"/v1/extensions/{ext}",
                    f"/v1/conferences/{conf}", f"/v1/presence/{world.outsider}",
                    f"/v1/customers/{world.other}/balance",
                    f"/v1/search/user/by-customer/{world.other}"):
            assert (await call("GET", url, headers=world.h_plain)).status_code == 200, url
            assert (await call("GET", url, headers=world.h_homed)).status_code == 200, url
            assert (await call("GET", url, headers=world.h_tenant)).status_code in (403, 404), url
    world.run(go())


def test_every_mutating_route_admits_an_administrator_the_same_with_or_without_a_home(
        world, monkeypatch, offline):
    """Every POST / PUT / PATCH / DELETE route, aimed at ids that do not exist
    and sent an empty body, so that what answers is the route's gates and
    validation: the same status for both administrators, and wherever a tenant
    of the home customer is refused (403) the administrator with that home
    customer is not."""
    monkeypatch.setenv("BOTS_ENABLED", "true")

    async def go():
        values = {"provider": "google", "did": "+16175550199", "tfn": "+18005550199",
                  "name": "fifo_0_none", "room_name": "room_0_none",
                  "address": "0x" + "0" * 40, "scenario": "none",
                  "cdr_uuid": "00000000-0000-0000-0000-000000000000",
                  "call_id": "00000000-0000-0000-0000-000000000000",
                  "uuid": "00000000-0000-0000-0000-000000000000"}

        def fill(path):
            return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), MISSING)), path)

        routes = _routes("POST", "PUT", "PATCH", "DELETE")
        assert len(routes) > 150
        differing, admin_only = [], 0
        for method, path in routes:
            url = fill(path)
            plain = await sweep(method, url, world.h_plain)
            homed = await sweep(method, url, world.h_homed)
            if PERSONAL_LIBRARY.match(path):
                assert plain in (400, 422) and homed != 403, (method, path, plain, homed)
            elif plain != homed:
                differing.append((method, path, plain, homed))
            if await sweep(method, url, world.h_tenant) == 403 and homed != 403:
                admin_only += 1
        assert differing == []
        assert admin_only > 80, admin_only
    world.run(go())


def test_lists_cover_every_customer_for_both_administrators(world):
    """The customer filter is "all customers" in both cases: the lists are
    identical for the two administrators and hold rows of both customers,
    while each tenant sees only its own."""
    async def go():
        for customer, user in ((world.home, world.tenant), (world.other, world.outsider)):
            await mk_extension(customer, user)
            await ex("INSERT INTO conferences (customer_id, name, room_number, created_by) "
                     "VALUES ($1, 'Room', '100', $2)", customer, user)

        def customers_of(rows, key):
            return {r[key] for r in rows}

        for url, key in (("/v1/extensions?limit=500", "customer_id"),
                         ("/v1/conferences?limit=500", "customer_id"),
                         ("/v1/customers?limit=500", "id")):
            plain = (await call("GET", url, headers=world.h_plain)).json()
            homed = (await call("GET", url, headers=world.h_homed)).json()
            plain = plain["items"] if isinstance(plain, dict) else plain
            homed = homed["items"] if isinstance(homed, dict) else homed
            assert homed == plain, url
            assert {world.home, world.other} <= customers_of(homed, key), url
        for url in ("/v1/extensions?limit=500", "/v1/conferences?limit=500"):
            assert customers_of((await call("GET", url, headers=world.h_tenant)).json(),
                                "customer_id") == {world.home}
            assert customers_of((await call("GET", url, headers=world.h_outsider)).json(),
                                "customer_id") == {world.other}

        everyone = {world.plain, world.homed, world.tenant, world.outsider}
        for url, key in (("/v1/presence", "user_id"), ("/v1/auth/users", "id"),
                         ("/v1/extensions/directory", "user_id")):
            plain = (await call("GET", url, headers=world.h_plain)).json()
            homed = (await call("GET", url, headers=world.h_homed)).json()
            assert homed == plain, url
        assert everyone <= {r["user_id"] for r in
                            (await call("GET", "/v1/presence", headers=world.h_homed)).json()}
        # naming a customer keeps working for both
        for headers in (world.h_plain, world.h_homed):
            rows = (await call("GET", f"/v1/extensions?customer_id={world.other}",
                               headers=headers)).json()
            assert rows and customers_of(rows, "customer_id") == {world.other}
    world.run(go())


def test_an_administrator_with_a_home_customer_changes_any_customer(world):
    async def go():
        H = world.h_homed
        r = await call("POST", "/v1/customers", headers=H,
                       json={"name": f"AHC made {next(_seq)}", "account_type": "ucaas"})
        assert r.status_code in (200, 201), r.text
        r = await call("PUT", f"/v1/customers/{world.other}", headers=H,
                       json={"ucaas_enabled": True})
        assert r.status_code == 200, r.text

        r = await call("POST", "/v1/extensions", headers=H,
                       json={"extension": "7001", "customer_id": world.other,
                             "user_id": world.outsider})
        assert r.status_code == 201, r.text
        ext = r.json()["id"]
        r = await call("PUT", f"/v1/extensions/{ext}", headers=H, json={"status": "disabled"})
        assert r.status_code == 200 and r.json()["status"] == "disabled"
        r = await call("POST", f"/v1/extensions/{ext}/rotate-sip-password", headers=H)
        assert r.status_code == 200
        r = await call("POST", "/v1/extensions/auto-provision", headers=H,
                       json={"customer_id": world.other})
        assert r.status_code == 201
        assert (await call("DELETE", f"/v1/extensions/{ext}", headers=H)).status_code == 200

        # a meeting in another customer, by naming it
        r = await call("POST", "/v1/conferences", headers=H,
                       json={"name": "Named", "customer_id": world.other})
        assert r.status_code == 201 and r.json()["customer_id"] == world.other
        conf = r.json()["id"]
        r = await call("PUT", f"/v1/conferences/{conf}", headers=H, json={"name": "Renamed"})
        assert r.status_code == 200, r.text
        assert (await call("DELETE", f"/v1/conferences/{conf}", headers=H)).status_code in (200, 204)

        # the same writes are refused to a tenant of the home customer
        T = world.h_tenant
        assert (await call("POST", "/v1/customers", headers=T,
                           json={"name": "x", "account_type": "rcf"})).status_code == 403
        assert (await call("PUT", f"/v1/customers/{world.other}", headers=T,
                           json={"ucaas_enabled": False})).status_code == 403
        assert (await call("POST", "/v1/extensions", headers=T,
                           json={"extension": "7002", "customer_id": world.home})).status_code == 403
        assert (await call("POST", "/v1/auth/register", headers=T,
                           json={"email": f"t{next(_seq)}@{DOMAIN}", "name": "T",
                                 "password": PASSWORD, "role": "admin",
                                 "customer_id": world.home})).status_code == 403
    world.run(go())


def test_a_number_request_is_a_customers_action_for_either_administrator(world):
    async def go():
        number = "+1617555" + f"{9000 + next(_seq):04d}"
        _numbers.append(number)
        await ex("INSERT INTO did_inventory (did, status) VALUES ($1, 'available')", number)
        for headers in (world.h_plain, world.h_homed):
            r = await call("POST", f"/v1/numbers/{number}/request", headers=headers,
                           json={"product_type": "rcf"})
            assert r.status_code == 400, r.text
        row = await q1("SELECT status, customer_id FROM did_inventory WHERE did = $1", number)
        assert (row["status"], row["customer_id"]) == ("available", None)
    world.run(go())


# ---------------------------------------------------------------------------
# Extensions and the softphone
# ---------------------------------------------------------------------------

def test_extension_linking_rule(world):
    """An extension of customer C is linked only to a user of C or to an
    administrator whose home customer is C."""
    async def go():
        H = world.h_plain
        home_ext = await mk_extension(world.home)
        other_ext = await mk_extension(world.other)

        async def link(ext, user_id, headers=H):
            return await call("PUT", f"/v1/extensions/{ext}", headers=headers,
                              json={"user_id": user_id})

        # refused: another customer's user, an administrator whose home is
        # elsewhere, an administrator without a home customer, nobody
        for ext, user_id in ((home_ext, world.outsider), (other_ext, world.tenant),
                             (other_ext, world.homed), (home_ext, world.plain),
                             (other_ext, world.plain), (home_ext, MISSING)):
            r = await link(ext, user_id)
            assert r.status_code == 400, (ext, user_id, r.text)
        assert (await q1("SELECT user_id FROM extensions WHERE id = $1", home_ext))["user_id"] is None

        # allowed: a user of the customer, an administrator whose home it is
        r = await link(home_ext, world.tenant)
        assert r.status_code == 200 and r.json()["user_id"] == world.tenant
        r = await link(home_ext, world.homed)
        assert r.status_code == 200 and r.json()["user_id"] == world.homed
        # ... by any administrator, and at creation too
        r = await call("POST", "/v1/extensions", headers=world.h_homed,
                       json={"extension": "7101", "customer_id": world.home,
                             "user_id": world.homed})
        assert r.status_code == 201 and r.json()["user_id"] == world.homed
        for user_id in (world.plain, world.outsider):
            r = await call("POST", "/v1/extensions", headers=H,
                           json={"extension": "7102", "customer_id": world.home,
                                 "user_id": user_id})
            assert r.status_code == 400
        # unlinking
        r = await link(home_ext, None)
        assert r.status_code == 200 and r.json()["user_id"] is None

        # a tenant cannot link anyone, not even on their own extension
        mine = await mk_extension(world.home, world.tenant)
        for user_id in (world.homed, world.tenant):
            assert (await link(mine, user_id, world.h_tenant)).status_code == 403
        assert (await link(other_ext, world.tenant, world.h_tenant)).status_code == 404

        # the customer's tenants see the administrator in their directory
        rows = (await call("GET", "/v1/extensions/directory", headers=world.h_tenant)).json()
        assert world.homed in {r["user_id"] for r in rows}
        rows = (await call("GET", "/v1/extensions/directory", headers=world.h_outsider)).json()
        assert world.homed not in {r["user_id"] for r in rows}
    world.run(go())


def test_softphone_credentials_for_an_administrator_with_a_home_customer(world):
    async def go():
        # no extension yet: the same answer a user without one gets
        r = await call("GET", "/v1/webrtc/credentials", headers=world.h_homed)
        assert r.status_code == 404

        ext = await mk_extension(world.home, number="3301")
        r = await call("PUT", f"/v1/extensions/{ext}", headers=world.h_plain,
                       json={"user_id": world.homed})
        assert r.status_code == 200, r.text

        r = await call("GET", "/v1/webrtc/credentials", headers=world.h_homed)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["login"] == f"3301@customer_{world.home}.voiceplatform.local"
        assert body["customer_domain"] == f"customer_{world.home}.voiceplatform.local"
        assert (body["extension"], body["extension_id"]) == ("3301", ext)
        assert body["password"] == "S" * 43 and body["password"] != "246810"

        # only the linked user gets them: not a colleague, not another customer
        for headers in (world.h_tenant, world.h_outsider, world.h_plain):
            assert (await call("GET", "/v1/webrtc/credentials", headers=headers)).status_code == 404

        # an extension of ANOTHER customer linked to them (a row from before
        # they had a home customer) is never their softphone
        await ex("DELETE FROM extensions WHERE id = $1", ext)
        await mk_extension(world.other, world.homed, number="3302")
        r = await call("GET", "/v1/webrtc/credentials", headers=world.h_homed)
        assert r.status_code == 404
    world.run(go())


def test_softphone_works_when_the_home_customer_has_no_ucaas(world):
    """The product gate is exempt for the role, home customer or not."""
    async def go():
        bare = await mk_customer("rcf")
        admin = await mk_user(bare, "admin")
        await mk_extension(bare, admin, number="3401")
        r = await call("GET", "/v1/webrtc/credentials", headers=bearer(admin, "admin", bare))
        assert r.status_code == 200 and r.json()["extension"] == "3401"
        # a tenant of that customer is still refused by the gate
        tenant = await mk_user(bare)
        r = await call("GET", "/v1/webrtc/credentials", headers=bearer(tenant, "user", bare))
        assert r.status_code == 403 and r.json()["detail"] == "product_not_enabled"
    world.run(go())


def test_staff_extension_follows_the_home_customer(world):
    async def go():
        url = "/v1/extensions/staff-extension"
        # with a home customer: only there
        r = await call("POST", url, headers=world.h_homed, json={"customer_id": world.other})
        assert r.status_code == 409, r.text
        assert await q("SELECT 1 FROM extensions WHERE user_id = $1", world.homed) == []
        r = await call("POST", url, headers=world.h_homed, json={"customer_id": world.home})
        assert r.status_code == 200, r.text
        made = r.json()
        assert (made["created"], made["customer_id"], made["user_id"]) == (
            True, world.home, world.homed)
        r = await call("GET", "/v1/webrtc/credentials", headers=world.h_homed)
        assert r.status_code == 200
        assert r.json()["login"] == f"{made['extension']}@customer_{world.home}.voiceplatform.local"
        # the home customer is read from the database, not from the token
        stale = bearer(world.homed, "admin", None)
        r = await call("POST", url, headers=stale, json={"customer_id": world.other})
        assert r.status_code == 409

        # without a home customer: any UCaaS customer, as before
        r = await call("POST", url, headers=world.h_plain, json={"customer_id": world.other})
        assert r.status_code == 200 and r.json()["customer_id"] == world.other
        r = await call("GET", "/v1/webrtc/credentials", headers=world.h_plain)
        assert r.status_code == 200
        assert r.json()["customer_domain"] == f"customer_{world.other}.voiceplatform.local"
    world.run(go())


def test_changing_a_users_customer_unlinks_the_old_customers_extensions(world):
    async def go():
        async def put(user_id, **body):
            return await call("PUT", f"/v1/auth/users/{user_id}", headers=world.h_plain, json=body)

        async def linked(ext):
            return (await q1("SELECT user_id FROM extensions WHERE id = $1", ext))["user_id"]

        # an administrator's home moves: the old home's extension is released
        admin_ext = await mk_extension(world.home, world.homed)
        r = await put(world.homed, customer_id=world.other)
        assert r.status_code == 200
        assert await linked(admin_ext) is None
        audit = await q1(
            "SELECT detail FROM admin_audit_log WHERE target_type = 'user' AND target_id = $1 "
            "ORDER BY id DESC LIMIT 1", str(world.homed))
        assert json.loads(audit["detail"])["extensions_unlinked"] == 1

        # a tenant user moves: the same
        tenant_ext = await mk_extension(world.home, world.tenant)
        assert (await put(world.tenant, customer_id=world.other)).status_code == 200
        assert await linked(tenant_ext) is None

        # extensions of the customer they now belong to are kept, and a change
        # that is not a move touches nothing
        kept = await mk_extension(world.other, world.outsider)
        assert (await put(world.outsider, name="Renamed", customer_id=world.other)).status_code == 200
        assert await linked(kept) == world.outsider
        # removing an administrator's home customer keeps their extension
        # (it is then the one a home-less administrator may have)
        moved_ext = await mk_extension(world.other, world.homed)
        assert (await put(world.homed, customer_id=None)).status_code == 200
        assert await linked(moved_ext) == world.homed
    world.run(go())


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------

async def _conversation(customer_id, *user_ids) -> int:
    conv = (await q1(
        "INSERT INTO chat_conversations (customer_id, type, created_by) "
        "VALUES ($1, 'group', $2) RETURNING id", customer_id, user_ids[0]))["id"]
    for i, user_id in enumerate(user_ids):
        await ex("INSERT INTO chat_participants (conversation_id, user_id, role) "
                 "VALUES ($1, $2, $3)", conv, user_id, "owner" if i == 0 else "member")
    return conv


def test_chat_is_scoped_to_the_home_customer(world):
    async def go():
        A, T, O = world.h_homed, world.h_tenant, world.h_outsider

        # a user of the home customer starts a conversation with the administrator
        r = await call("POST", "/v1/chat/conversations", headers=T,
                       json={"type": "direct", "participant_user_ids": [world.homed]})
        assert r.status_code == 201, r.text
        conv = r.json()["id"]
        assert r.json()["customer_id"] == world.home
        # ... and the administrator finds the same one when starting it
        r = await call("POST", "/v1/chat/conversations", headers=A,
                       json={"type": "direct", "participant_user_ids": [world.tenant]})
        assert r.status_code == 201 and r.json()["id"] == conv

        r = await call("POST", f"/v1/chat/conversations/{conv}/messages", headers=T,
                       json={"content": "hello admin"})
        assert r.status_code == 201
        first = r.json()["id"]
        r = await call("POST", f"/v1/chat/conversations/{conv}/messages", headers=A,
                       json={"content": "hello back"})
        assert r.status_code == 201, r.text
        mine = r.json()["id"]

        listed = (await call("GET", "/v1/chat/conversations", headers=A)).json()
        assert [c["id"] for c in listed] == [conv]
        assert (await call("GET", "/v1/chat/unread", headers=A)).json() == {"total_unread": 1}
        got = (await call("GET", f"/v1/chat/conversations/{conv}/messages", headers=A)).json()
        assert [m["content"] for m in got] == ["hello back", "hello admin"]
        assert (await call("GET", f"/v1/chat/conversations/{conv}", headers=A)).status_code == 200
        assert (await call("PUT", f"/v1/chat/conversations/{conv}/read", headers=A)).status_code == 200
        assert (await call("POST", f"/v1/chat/conversations/{conv}/typing", headers=A)).status_code == 204
        r = await call("PUT", f"/v1/chat/messages/{mine}", headers=A, json={"content": "edited"})
        assert r.status_code == 200 and r.json()["content"] == "edited"
        # being an administrator gives no rights over a colleague's message
        r = await call("PUT", f"/v1/chat/messages/{first}", headers=A, json={"content": "pwn"})
        assert r.status_code == 403
        r = await call("DELETE", f"/v1/chat/conversations/{conv}/messages/{first}", headers=A)
        assert r.status_code == 403

        # every event carries the CONVERSATION's customer
        events = world.redis.events("chat:events") + world.redis.events("chat:typing")
        assert {e["type"] for e in events} >= {
            "conversation_created", "new_message", "read_receipt", "typing", "message_edited"}
        assert {e["customer_id"] for e in events} == {world.home}

        # nobody outside the home customer is reachable, in either direction
        r = await call("POST", "/v1/chat/conversations", headers=A,
                       json={"type": "direct", "participant_user_ids": [world.outsider]})
        assert r.status_code == 403
        r = await call("POST", "/v1/chat/conversations", headers=A,
                       json={"type": "group", "name": "Mixed",
                             "participant_user_ids": [world.tenant, world.outsider]})
        assert r.status_code == 403
        r = await call("POST", "/v1/chat/conversations", headers=O,
                       json={"type": "direct", "participant_user_ids": [world.homed]})
        assert r.status_code == 403
        r = await call("POST", "/v1/chat/conversations", headers=T,
                       json={"type": "direct", "participant_user_ids": [world.plain]})
        assert r.status_code == 403
        for method, url in (("GET", f"/v1/chat/conversations/{conv}"),
                            ("GET", f"/v1/chat/conversations/{conv}/messages"),
                            ("PUT", f"/v1/chat/conversations/{conv}/read"),
                            ("POST", f"/v1/chat/conversations/{conv}/typing")):
            assert (await call(method, url, headers=O)).status_code == 404, url
        r = await call("POST", f"/v1/chat/conversations/{conv}/messages", headers=O,
                       json={"content": "let me in"})
        assert r.status_code == 404
        # a colleague in the home customer who is not a participant
        colleague = bearer(await mk_user(world.home), "user", world.home)
        assert (await call("GET", f"/v1/chat/conversations/{conv}/messages",
                           headers=colleague)).status_code == 403
    world.run(go())


def test_chat_outside_the_callers_customer_is_invisible_even_to_a_participant(world):
    """Participant rows left in another customer's conversation (a user who
    was moved, an administrator who got a home customer later) open nothing."""
    async def go():
        moved = await mk_user(world.home)
        H = bearer(moved, "user", world.home)
        for headers, user_id in ((H, moved), (world.h_homed, world.homed)):
            foreign = await _conversation(world.other, world.outsider, user_id)
            msg = (await q1(
                "INSERT INTO chat_messages (conversation_id, sender_id, content) "
                "VALUES ($1, $2, 'other customer') RETURNING id", foreign, world.outsider))["id"]
            att = (await q1(
                "INSERT INTO chat_attachments (message_id, filename, mime_type, file_size, "
                "storage_path) VALUES ($1, 'a.txt', 'text/plain', 1, $2) RETURNING id",
                msg, f"customer_{world.other}/chat/{foreign}/a.txt"))["id"]

            assert (await call("GET", "/v1/chat/conversations", headers=headers)).json() == []
            assert (await call("GET", "/v1/chat/unread", headers=headers)).json() == {
                "total_unread": 0}
            for method, url in (("GET", f"/v1/chat/conversations/{foreign}"),
                                ("GET", f"/v1/chat/conversations/{foreign}/messages"),
                                ("PUT", f"/v1/chat/conversations/{foreign}/read"),
                                ("DELETE", f"/v1/chat/conversations/{foreign}"),
                                ("GET", f"/v1/chat/files/{att}")):
                assert (await call(method, url, headers=headers)).status_code == 404, url
            r = await call("POST", f"/v1/chat/conversations/{foreign}/messages",
                           headers=headers, json={"content": "x"})
            assert r.status_code == 404
            r = await call("PUT", f"/v1/chat/messages/{msg}", headers=headers,
                           json={"content": "x"})
            assert r.status_code == 404
            # the conversation's real members are unaffected
            assert (await call("GET", f"/v1/chat/conversations/{foreign}/messages",
                               headers=world.h_outsider)).status_code == 200
    world.run(go())


def test_chat_for_an_administrator_without_a_home_customer_is_unchanged(world):
    async def go():
        P = world.h_plain
        r = await call("POST", "/v1/chat/conversations", headers=P,
                       json={"type": "group", "name": "Support",
                             "participant_user_ids": [world.outsider]})
        assert r.status_code == 201 and r.json()["customer_id"] == world.other
        conv = r.json()["id"]
        r = await call("POST", f"/v1/chat/conversations/{conv}/messages", headers=P,
                       json={"content": "from the platform"})
        assert r.status_code == 201
        assert world.redis.events("chat:events", "new_message")[-1]["customer_id"] == world.other
        assert [c["id"] for c in (await call("GET", "/v1/chat/conversations", headers=P)).json()] == [conv]
        r = await call("POST", f"/v1/chat/conversations/{conv}/messages", headers=world.h_outsider,
                       json={"content": "thanks"})
        assert r.status_code == 201
        assert (await call("GET", "/v1/chat/unread", headers=P)).json() == {"total_unread": 1}
        # a conversation they take no part in stays closed (participant rule)
        stranger = await _conversation(world.home, world.tenant)
        assert (await call("GET", f"/v1/chat/conversations/{stranger}/messages",
                           headers=P)).status_code == 403
    world.run(go())


class FakeSocket:
    def __init__(self):
        self.got = []

    async def send_bytes(self, data):
        self.got.append(json.loads(data))


def test_chat_fan_out_reaches_only_connections_of_the_conversations_customer():
    import main

    async def go():
        mgr = main.ChatConnectionManager()
        in_home, in_other, platform = FakeSocket(), FakeSocket(), FakeSocket()
        await mgr.connect(in_home, 5, 2)        # user 5, ticket bound to customer 2
        await mgr.connect(in_other, 5, 3)       # the same user, a ticket of customer 3
        await mgr.connect(platform, 9, None)    # an administrator without a home customer
        for customer_id in (2, 3, None):
            payload = json.dumps({"customer_id": customer_id}).encode()
            await mgr.broadcast_to_user(5, customer_id, payload)
            await mgr.broadcast_to_user(9, customer_id, payload)
        return in_home.got, in_other.got, platform.got
    in_home, in_other, platform = asyncio.run(go())
    assert in_home == [{"customer_id": 2}]
    assert in_other == [{"customer_id": 3}]
    assert platform == [{"customer_id": 2}, {"customer_id": 3}, {"customer_id": None}]


# ---------------------------------------------------------------------------
# Presence
# ---------------------------------------------------------------------------

def test_presence_is_published_and_listed_in_the_home_customer(world):
    async def go():
        r = await call("PUT", "/v1/presence", headers=world.h_homed, json={"status": "busy"})
        assert r.status_code == 200, r.text
        update = world.redis.events("presence:updates")[-1]
        assert (update["user_id"], update["customer_id"], update["status"]) == (
            world.homed, world.home, "busy")
        assert (await call("PUT", "/v1/presence/heartbeat", headers=world.h_homed)).status_code == 200

        # the home customer's users see them; another customer's do not
        rows = (await call("GET", "/v1/presence", headers=world.h_tenant)).json()
        assert {r["user_id"]: r["status"] for r in rows} == {
            world.homed: "busy", world.tenant: "offline"}
        r = await call("GET", f"/v1/presence/{world.homed}", headers=world.h_tenant)
        assert r.status_code == 200 and r.json()["status"] == "busy"
        rows = (await call("GET", "/v1/presence", headers=world.h_outsider)).json()
        assert [r["user_id"] for r in rows] == [world.outsider]
        assert (await call("GET", f"/v1/presence/{world.homed}",
                           headers=world.h_outsider)).status_code == 404

        # the WebSocket ticket binds the home customer and the role
        from auth.security import decode_typed_token, TOKEN_TYPE_WS
        ticket = (await call("POST", "/v1/auth/ws-ticket", headers=world.h_homed)).json()["ticket"]
        claims = decode_typed_token(ticket, TOKEN_TYPE_WS)
        assert (claims["sub"], claims["role"], claims["customer_id"]) == (
            str(world.homed), "admin", world.home)
        plain = (await call("POST", "/v1/auth/ws-ticket", headers=world.h_plain)).json()["ticket"]
        return ticket, plain
    ticket, plain = world.run(go())

    import main
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    client = TestClient(h.app())
    # the feed of the home customer, and only that one
    with client.websocket_connect(f"/ws/presence?ticket={ticket}"):
        assert list(main.presence_manager.active.values()) == [
            {"user_id": world.homed, "customer_id": world.home}]
    assert main.presence_manager.active == {}
    with client.websocket_connect(f"/ws/chat?ticket={ticket}"):
        assert {cid for _ws, cid in main.chat_manager.connections[world.homed]} == {world.home}
    # without a home customer: no presence feed (unchanged), chat connects unbound
    with client.websocket_connect(f"/ws/presence?ticket={plain}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4003
    with client.websocket_connect(f"/ws/chat?ticket={plain}"):
        assert {cid for _ws, cid in main.chat_manager.connections[world.plain]} == {None}


def test_presence_feed_delivers_home_customer_updates_only():
    import main

    async def go():
        mgr = main.PresenceConnectionManager()
        admin, tenant, outsider = FakeSocket(), FakeSocket(), FakeSocket()
        await mgr.connect(admin, {"user_id": 1, "customer_id": 2})     # home customer 2
        await mgr.connect(tenant, {"user_id": 5, "customer_id": 2})
        await mgr.connect(outsider, {"user_id": 6, "customer_id": 3})
        await mgr.broadcast({"user_id": 1, "status": "busy", "customer_id": 2})
        await mgr.broadcast({"user_id": 6, "status": "away", "customer_id": 3})
        return admin.got, tenant.got, outsider.got
    admin, tenant, outsider = asyncio.run(go())
    assert [m["user_id"] for m in admin] == [1]
    assert [m["user_id"] for m in tenant] == [1]
    assert [m["user_id"] for m in outsider] == [6]


# ---------------------------------------------------------------------------
# Meetings, calendar, documents, voicemail
# ---------------------------------------------------------------------------

def test_meetings_default_to_the_home_customer(world):
    async def go():
        A = world.h_homed
        r = await call("POST", "/v1/conferences", headers=A, json={"name": "Stand-up"})
        assert r.status_code == 201, r.text
        conf = r.json()
        assert conf["customer_id"] == world.home
        assert conf["fs_room_name"] == f"room_{world.home}_{conf['room_number']}"
        # an administrator without a home customer still has to name one
        r = await call("POST", "/v1/conferences", headers=world.h_plain, json={"name": "Nowhere"})
        assert r.status_code == 400

        # the home customer's users see it and can invite the administrator
        rows = (await call("GET", "/v1/conferences", headers=world.h_tenant)).json()
        assert [c["id"] for c in rows] == [conf["id"]]
        r = await call("POST", f"/v1/conferences/{conf['id']}/participants", headers=world.h_tenant,
                       json={"user_ids": [world.homed], "role": "participant"})
        assert r.status_code in (200, 201), r.text
        r = await call("GET", f"/v1/conferences/{conf['id']}/join", headers=A)
        assert r.status_code == 200 and r.json()["fs_room_name"] == conf["fs_room_name"]

        # another customer sees nothing of it and cannot pull the administrator in
        assert (await call("GET", "/v1/conferences", headers=world.h_outsider)).json() == []
        assert (await call("GET", f"/v1/conferences/{conf['id']}",
                           headers=world.h_outsider)).status_code == 404
        r = await call("POST", "/v1/conferences", headers=world.h_outsider,
                       json={"name": "Theirs", "customer_id": world.home})
        assert r.status_code == 201 and r.json()["customer_id"] == world.other
        r = await call("POST", f"/v1/conferences/{r.json()['id']}/participants",
                       headers=world.h_outsider,
                       json={"user_ids": [world.homed], "role": "participant"})
        assert r.status_code == 403
    world.run(go())


def test_calendar_is_per_user_for_any_administrator(world, monkeypatch):
    from cryptography.fernet import Fernet
    from services import calendar_crypto
    monkeypatch.setattr(calendar_crypto, "_RAW_KEYS", Fernet.generate_key().decode())
    monkeypatch.setattr(calendar_crypto, "_fernet", None)
    monkeypatch.setattr(calendar_crypto, "_init_attempted", False)

    async def go():
        for headers in (world.h_homed, world.h_plain):
            r = await call("GET", "/v1/calendar/connections", headers=headers)
            assert r.status_code == 200, r.text
        # a connection is the user's own, whatever the customer
        homed = (await call("GET", "/v1/calendar/connections", headers=world.h_homed)).json()
        tenant = (await call("GET", "/v1/calendar/connections", headers=world.h_tenant)).json()
        assert homed == tenant
    world.run(go())


def test_documents_live_in_the_home_customer(world):
    async def go():
        A = world.h_homed
        r = await call("POST", "/v1/documents/folders", headers=A, json={"name": "Runbooks"})
        assert r.status_code == 201, r.text
        folder = r.json()
        assert folder["customer_id"] == world.home

        names = lambda rows: [f["name"] for f in rows]                      # noqa: E731
        assert names((await call("GET", "/v1/documents/folders", headers=A)).json()) == ["Runbooks"]
        assert names((await call("GET", "/v1/documents/folders",
                                 headers=world.h_tenant)).json()) == ["Runbooks"]
        r = await call("GET", "/v1/documents", headers=A)
        assert r.status_code == 200 and r.json()["total"] == 0

        # another customer's library is separate, for its users and for the
        # administrator (documents take no customer parameter)
        r = await call("POST", "/v1/documents/folders", headers=world.h_outsider,
                       json={"name": "Private"})
        other_folder = r.json()["id"]
        assert names((await call("GET", "/v1/documents/folders",
                                 headers=world.h_outsider)).json()) == ["Private"]
        assert names((await call("GET", "/v1/documents/folders", headers=A)).json()) == ["Runbooks"]
        for headers, folder_id in ((world.h_outsider, folder["id"]), (A, other_folder)):
            r = await call("PUT", f"/v1/documents/folders/{folder_id}", headers=headers,
                           json={"name": "Taken"})
            assert r.status_code == 404
        # an administrator without a home customer has no library (unchanged)
        assert (await call("GET", "/v1/documents/folders", headers=world.h_plain)).status_code == 400
    world.run(go())


def test_a_voicemail_box_can_belong_to_an_administrator_in_their_home_customer(world, monkeypatch):
    from services import voicemail_crypto as vmc

    class FakeKms:
        name = "local"

        def configured(self):
            return True

        async def create_customer_kek(self, customer_id, mailbox_id=None):
            return f"kek-{customer_id}-{mailbox_id}"
    monkeypatch.setattr(vmc, "get_kms_provider", lambda *a, **k: FakeKms())

    async def go():
        for customer in (world.home, world.other):
            await ex("UPDATE customers SET voicemail_enabled = true WHERE id = $1", customer)

        async def create(headers, **body):
            return await call("POST", "/v1/voicemail/mailboxes", headers=headers, json=body)

        r = await create(world.h_plain, customer_id=world.home, user_id=world.homed,
                         label="Admin's own")
        assert r.status_code == 200, r.text
        box = r.json()["id"]
        # not in a customer that is not their home, and never for one without a home
        assert (await create(world.h_plain, customer_id=world.other,
                             user_id=world.homed)).status_code == 400
        assert (await create(world.h_plain, customer_id=world.home,
                             user_id=world.plain)).status_code == 400

        # a personal box is private from the customer's other users, and the
        # customer boundary holds
        url = f"/v1/voicemail/mailboxes/{box}/messages"
        assert (await call("GET", url, headers=world.h_homed)).status_code == 200
        assert (await call("GET", url, headers=world.h_tenant)).status_code == 404
        assert (await call("GET", url, headers=world.h_outsider)).status_code == 404
        # every mailbox of every customer stays listed for both administrators
        r = await create(world.h_homed, customer_id=world.other, user_id=world.outsider)
        assert r.status_code == 200, r.text
        plain = (await call("GET", "/v1/voicemail/mailboxes?limit=500", headers=world.h_plain)).json()
        homed = (await call("GET", "/v1/voicemail/mailboxes?limit=500", headers=world.h_homed)).json()
        assert homed == plain
        assert {world.home, world.other} <= {m["customer_id"] for m in homed}
    world.run(go())


# ---------------------------------------------------------------------------
# Build-a-Bot collection emails
# ---------------------------------------------------------------------------

def test_collection_emails_go_to_every_active_administrator(world, monkeypatch):
    from db import database as db
    from services.bots import mailer

    async def go():
        monkeypatch.delenv("BOTS_COLLECTIONS_EMAIL_TO", raising=False)
        others = [r["id"] for r in await q(
            "SELECT id FROM users WHERE role = 'admin' AND status = 'active' "
            "AND id <> ALL($1::int[])", [world.plain, world.homed])]
        await ex("UPDATE users SET status = 'disabled' WHERE id = ANY($1::int[])", others)
        try:
            disabled = await mk_user(world.home, "admin")
            await ex("UPDATE users SET status = 'disabled' WHERE id = $1", disabled)
            pool = await db.get_pool()
            async with pool.acquire() as conn:
                got = await mailer.recipients(conn)
            emails = {r["id"]: r["email"] for r in await q(
                "SELECT id, email FROM users WHERE id = ANY($1::int[])",
                [world.plain, world.homed])}
            # with and without a home customer; no tenant, no disabled account
            assert got == [emails[world.plain], emails[world.homed]]

            monkeypatch.setenv("BOTS_COLLECTIONS_EMAIL_TO", "ops@x.example, noc@x.example")
            async with pool.acquire() as conn:
                assert await mailer.recipients(conn) == ["ops@x.example", "noc@x.example"]
        finally:
            await ex("UPDATE users SET status = 'active' WHERE id = ANY($1::int[])", others)
    world.run(go())


# ---------------------------------------------------------------------------
# Nothing reads "has a customer" as "is a tenant"
# ---------------------------------------------------------------------------

#: Files that read the signed-in user's own customer from the token, each
#: audited for the rule (docs/ADMIN_HOME_CUSTOMER_CONTRACT.md H2). Every other
#: router and service takes its scope from ``get_customer_filter`` (role) or
#: ``get_comms_customer``. A new reader must be audited and added here.
TOKEN_CUSTOMER_READERS = {
    "auth/dependencies.py",          # the scope helpers and product gates
    "main.py",                       # WebSocket tickets: feed scope
    "routers/auth.py",               # the session and the ws ticket carry it
    "routers/conference.py",         # a new room's customer (admin: default home)
    "routers/documents.py",          # the caller's library
    "routers/number_inventory.py",   # a number request (refused to admins by role)
    "routers/payments.py",           # demo flag: role first, then the customer
    "routers/presence.py",           # the customer an own presence update is fanned out to
    "routers/recordings.py",         # the session stream: role first; playback-token claims
    "routers/voicemail.py",          # carried in the playback token, not decided on
    "services/bots/store.py",        # Caller: is_admin is the role
}
_TOKEN_CUSTOMER = re.compile(
    r"""\b(user|claims|admin|current_user)(\.get\(|\[)\s*["']customer_id["']""")


def test_only_audited_files_read_the_callers_customer_from_the_token():
    src: Path = h.API_SRC
    readers = {str(p.relative_to(src)) for p in src.rglob("*.py")
               if _TOKEN_CUSTOMER.search(p.read_text())}
    assert readers == TOKEN_CUSTOMER_READERS
