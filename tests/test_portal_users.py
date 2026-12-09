"""Portal user management — docs/PORTAL_USERS_CONTRACT.md U1, U2.

The API's real auth router and ``services/user_admin.py`` against a throwaway
PostgreSQL built from docker/postgres/init/*.sql (tests/pg_harness.py). No
network. They SKIP when no PostgreSQL binaries are available (set TEST_PG_BIN).

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_portal_users.py -q
"""
import asyncio
import datetime as dt
import itertools
import json
import logging

import pytest

import api_harness as h
from api_harness import bearer

_seq = itertools.count(1)

DOMAIN = "pu.example"
PASSWORD = "Zq7-portal-users-secret"
USER_KEYS = {"id", "email", "name", "role", "customer_id", "customer_name",
             "account_type", "status", "created_at", "last_login"}
LISTED_KEYS = USER_KEYS | {"ucaas_enabled", "has_ucaas"}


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


def email() -> str:
    return f"user{next(_seq)}@{DOMAIN}"


async def mk_customer(account_type="rcf") -> int:
    row = await q1(
        "INSERT INTO customers (name, account_type) VALUES ($1, $2) RETURNING id",
        f"PU customer {next(_seq)}", account_type,
    )
    return row["id"]


async def mk_user(role="user", customer_id=None, status="active", address=None) -> int:
    """A row written directly, the way accounts created before these rules
    (or by the bootstrap) exist. The stored hash is not a usable password."""
    row = await q1(
        "INSERT INTO users (email, password_hash, name, role, customer_id, status) "
        "VALUES ($1, 'not-a-hash', 'Existing Person', $2, $3, $4) RETURNING id",
        address or email(), role, customer_id, status,
    )
    return row["id"]


def as_admin(user_id: int) -> dict:
    return bearer(user_id, "admin", None)


def code(response) -> tuple:
    detail = response.json()["detail"]
    return response.status_code, detail["code"], detail.get("field")


async def audit_rows(user_id: int) -> list:
    rows = await q(
        "SELECT actor_user_id, actor_email, action, target_type, target_id, detail, ip_address "
        "FROM admin_audit_log WHERE target_type = 'user' AND target_id = $1 ORDER BY id",
        str(user_id),
    )
    for row in rows:
        row["detail"] = json.loads(row["detail"])
    return rows


@pytest.fixture()
def users(pg):
    """The database with ONE active platform administrator (``users.admin``):
    administrators left by other test modules are disabled for the test and
    restored afterwards, and everything this module creates is removed."""
    async def setup():
        others = await q("SELECT id FROM users WHERE role = 'admin' AND status = 'active'")
        ids = [r["id"] for r in others]
        await ex("UPDATE users SET status = 'disabled' WHERE id = ANY($1::int[])", ids)
        return ids, await mk_user("admin")

    async def teardown(ids):
        await ex("DELETE FROM did_inventory WHERE did LIKE '+1999555%'")
        await ex("DELETE FROM users WHERE email ILIKE $1", f"%@{DOMAIN}")
        await ex("DELETE FROM customers WHERE name LIKE 'PU customer %'")
        await ex("UPDATE users SET status = 'active' WHERE id = ANY($1::int[])", ids)

    ids, admin_id = pg.run(setup())
    pg.admin = admin_id
    pg.headers = as_admin(admin_id)
    yield pg
    pg.run(teardown(ids))


async def create(headers, **body):
    body.setdefault("email", email())
    body.setdefault("name", "New Person")
    body.setdefault("password", PASSWORD)
    return await call("POST", "/v1/auth/register", headers=headers, json=body)


# ---------------------------------------------------------------------------
# Who may call
# ---------------------------------------------------------------------------

ROUTES = [
    ("POST", "/auth/register"),
    ("GET", "/auth/users"),
    ("GET", "/auth/users/{id}"),
    ("PUT", "/auth/users/{id}"),
    ("DELETE", "/auth/users/{id}"),
]


def test_only_a_platform_administrator_may_call_any_route(users):
    async def go():
        customer = await mk_customer()
        target = await mk_user("user", customer)
        before = await q("SELECT id, email, name, role, customer_id, status FROM users ORDER BY id")
        body = {"email": email(), "name": "X Person", "password": PASSWORD,
                "role": "admin", "status": "disabled"}
        callers = {
            "tenant user": (bearer(target, "user", customer), 403),
            "readonly": (bearer(target, "readonly", customer), 403),
            "anonymous": ({}, 401),
            "bad token": ({"Authorization": "Bearer not-a-token"}, 401),
        }
        for who, (headers, expected) in callers.items():
            for prefix in ("/v1", ""):
                for method, path in ROUTES:
                    url = prefix + path.replace("{id}", str(target))
                    kw = {"json": body} if method in ("POST", "PUT") else {}
                    r = await call(method, url, headers=headers, **kw)
                    assert r.status_code == expected, (who, method, url, r.status_code)
        after = await q("SELECT id, email, name, role, customer_id, status FROM users ORDER BY id")
        assert after == before
    users.run(go())


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

def test_create_each_kind_of_user_and_sign_in(users):
    async def go():
        customer = await mk_customer("trunk")
        made = {}
        for role, cid in (("admin", None), ("user", customer), ("readonly", customer)):
            address = email()
            r = await create(users.headers, email=address.upper(), name="  Ada Lovelace  ",
                             role=role, customer_id=cid)
            assert r.status_code == 201, r.text
            user = r.json()
            assert set(user) == USER_KEYS
            assert (user["email"], user["name"], user["role"], user["customer_id"],
                    user["status"], user["last_login"]) == (
                address, "Ada Lovelace", role, cid, "active", None)
            assert user["created_at"]
            if cid is None:
                assert (user["customer_name"], user["account_type"]) == (None, None)
            else:
                assert user["customer_name"].startswith("PU customer")
                assert user["account_type"] == "trunk"
            made[role] = user
        # the account works: sign in with the password, in any letter case of the email
        login = await call("POST", "/v1/auth/login",
                           json={"email": made["user"]["email"].upper(), "password": PASSWORD})
        assert login.status_code == 200
        assert login.json()["user"]["id"] == made["user"]["id"]
        # the legacy mount answers the same
        legacy = await call("POST", "/auth/register", headers=users.headers,
                            json={"email": email(), "name": "Legacy Mount",
                                  "password": PASSWORD, "role": "admin"})
        assert legacy.status_code == 201
    users.run(go())


def test_create_without_a_role_is_a_customer_user(users):
    async def go():
        customer = await mk_customer()
        r = await create(users.headers, customer_id=customer)
        assert r.status_code == 201 and r.json()["role"] == "user"
        assert code(await create(users.headers)) == (422, "customer_required", "customer_id")
    users.run(go())


@pytest.mark.parametrize("value", [
    None, "", "no-at-sign", "a@b", "a b@example.com", "a@exa mple.com",
    "a@example.com\nbcc: x@example.com", 5, ["a@example.com"],
    "a" * 243 + "@example.com",  # 255 characters
])
def test_invalid_email(users, value):
    async def go():
        assert code(await create(users.headers, email=value, role="admin")) == (
            422, "invalid_email", "email")
        target = await mk_user("admin")
        if value is not None:
            r = await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                           json={"email": value})
            assert code(r) == (422, "invalid_email", "email")
    users.run(go())


def test_email_of_254_characters_is_accepted_and_stored_lower_case(users):
    async def go():
        address = ("A" * 240) + f"{next(_seq):03d}@{DOMAIN}"
        assert len(address) == 254
        r = await create(users.headers, email=f"  {address} ", role="admin")
        assert r.status_code == 201 and r.json()["email"] == address.lower()
    users.run(go())


@pytest.mark.parametrize("value", [
    None, "", "   ", "x" * 101, "Line\nbreak", "Tab\there", "Nul\x00", "Esc\x1b[0m",
    "C1\x85char", 7, {"first": "A"},
])
def test_invalid_name(users, value):
    async def go():
        assert code(await create(users.headers, name=value, role="admin")) == (
            422, "invalid_name", "name")
        target = await mk_user("admin")
        if value is not None:
            r = await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                           json={"name": value})
            assert code(r) == (422, "invalid_name", "name")
    users.run(go())


def test_name_limits(users):
    async def go():
        r = await create(users.headers, name=" " + "é" * 100 + " ", role="admin")
        assert r.status_code == 201 and r.json()["name"] == "é" * 100
        r = await create(users.headers, name="X", role="admin")
        assert r.status_code == 201
    users.run(go())


@pytest.mark.parametrize("value", [
    None, "", "12345", "x" * 129, 123456, ["abcdef"], "x" * 73, "é" * 37,
])
def test_weak_password(users, value):
    """Shorter than 6, longer than 128, not text — and more than 72 bytes,
    which the password hasher cannot store."""
    async def go():
        assert code(await create(users.headers, password=value, role="admin")) == (
            422, "weak_password", "password")
        target = await mk_user("admin")
        if value is not None:
            r = await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                           json={"password": value})
            assert code(r) == (422, "weak_password", "password")
            assert (await q1("SELECT password_hash FROM users WHERE id = $1", target)
                    )["password_hash"] == "not-a-hash"
    users.run(go())


@pytest.mark.parametrize("value", ["123456", "aaaaaa", "x" * 72, "é" * 36])
def test_password_length_is_the_only_rule(users, value):
    """6 characters is enough, and the password may be anything: all one
    character, or the user's own email or name."""
    async def go():
        from auth.security import verify_password
        r = await create(users.headers, password=value, role="admin")
        assert r.status_code == 201, r.text
        stored = await q1("SELECT password_hash FROM users WHERE id = $1", r.json()["id"])
        assert verify_password(value, stored["password_hash"])

        address = email()
        r = await create(users.headers, email=address, password=address, name="Same Asname",
                         role="admin")
        assert r.status_code == 201
        r = await call("PUT", f"/v1/auth/users/{r.json()['id']}", headers=users.headers,
                       json={"password": "Same Asname"})
        assert r.status_code == 200
    users.run(go())


@pytest.mark.parametrize("value", [None, "", "Admin", "owner", "superuser", 1, ["admin"]])
def test_invalid_role(users, value):
    async def go():
        assert code(await create(users.headers, role=value)) == (422, "invalid_role", "role")
        target = await mk_user("admin")
        if value is not None:
            r = await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                           json={"role": value})
            assert code(r) == (422, "invalid_role", "role")
    users.run(go())


def test_role_and_customer_on_create(users):
    async def go():
        customer = await mk_customer()
        # an administrator may have no customer, or an existing one as home
        home = await create(users.headers, role="admin", customer_id=customer)
        assert home.status_code == 201, home.text
        assert (home.json()["role"], home.json()["customer_id"]) == ("admin", customer)
        assert home.json()["customer_name"].startswith("PU customer")
        for role in ("user", "readonly"):
            assert code(await create(users.headers, role=role)) == (
                422, "customer_required", "customer_id")
            for junk in ("7", "abc", 1.5, True, [customer], {"id": customer}):
                assert code(await create(users.headers, role=role, customer_id=junk)) == (
                    422, "customer_required", "customer_id")
            for missing in (0, -1, 2_000_000_000, 2**31, 2**63):
                assert code(await create(users.headers, role=role, customer_id=missing)) == (
                    404, "customer_not_found", "customer_id")
        # for an administrator anything but null must be an existing customer
        for junk in ("abc", "7", 1.5, True, [customer], 0, -1, 2_000_000_000, 2**63):
            assert code(await create(users.headers, role="admin", customer_id=junk)) == (
                404, "customer_not_found", "customer_id")
    users.run(go())


def test_email_is_unique_whatever_the_letter_case(users):
    async def go():
        customer = await mk_customer()
        address = email()
        assert (await create(users.headers, email=address, role="admin")).status_code == 201
        for same in (address, address.upper(), f" {address.title()} "):
            r = await create(users.headers, email=same, role="user", customer_id=customer)
            assert code(r) == (409, "email_taken", "email")
        # an account stored with capitals (written before emails were lower-cased)
        legacy = f"Mixed.Case{next(_seq)}@{DOMAIN}"
        legacy_id = await mk_user("admin", address=legacy)
        assert code(await create(users.headers, email=legacy.lower(), role="admin")) == (
            409, "email_taken", "email")
        other = (await create(users.headers, role="admin")).json()["id"]
        for same in (address.upper(), legacy.lower()):
            r = await call("PUT", f"/v1/auth/users/{other}", headers=users.headers,
                           json={"email": same})
            assert code(r) == (409, "email_taken", "email")
        # a user may be given their own email again, in lower case
        r = await call("PUT", f"/v1/auth/users/{legacy_id}", headers=users.headers,
                       json={"email": legacy.upper()})
        assert r.status_code == 200 and r.json()["email"] == legacy.lower()
        count = await q1("SELECT count(*) AS n FROM users WHERE lower(email) = $1", address)
        assert count["n"] == 1
    users.run(go())


def test_two_creates_of_one_email_at_once_make_one_user(users):
    async def go():
        address = email()
        answers = await asyncio.gather(*[
            create(users.headers, email=variant, role="admin")
            for variant in (address, address.upper(), address.title(), address)
        ])
        assert sorted(r.status_code for r in answers) == [201, 409, 409, 409]
        assert all(code(r) == (409, "email_taken", "email")
                   for r in answers if r.status_code == 409)
        count = await q1("SELECT count(*) AS n FROM users WHERE lower(email) = $1", address)
        assert count["n"] == 1
    users.run(go())


def test_a_body_that_is_not_an_object_is_refused(users):
    async def go():
        target = await mk_user("admin")
        for body in ([], "text", 5):
            assert (await call("POST", "/v1/auth/register", headers=users.headers,
                               json=body)).status_code == 422
            assert (await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                               json=body)).status_code == 422
    users.run(go())


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

def test_list_newest_first_with_customer_filter(users):
    async def go():
        first, second = await mk_customer("ucaas"), await mk_customer("trunk")
        ids = []
        for role, cid in (("user", first), ("readonly", second), ("admin", None), ("user", first)):
            ids.append((await create(users.headers, role=role, customer_id=cid)).json()["id"])
        await ex("UPDATE users SET created_at = NOW() + INTERVAL '5 seconds' WHERE id = $1",
                 ids[0])
        for prefix in ("/v1", ""):
            r = await call("GET", f"{prefix}/auth/users", headers=users.headers)
            assert r.status_code == 200
            listed = r.json()
            assert all(set(u) == LISTED_KEYS for u in listed)
            mine = [u["id"] for u in listed if u["id"] in ids]
            assert mine == [ids[0], ids[3], ids[2], ids[1]]
            stamps = [dt.datetime.fromisoformat(u["created_at"]) for u in listed]
            assert stamps == sorted(stamps, reverse=True)
        by_id = {u["id"]: u for u in listed}
        assert by_id[ids[0]]["has_ucaas"] is True and by_id[ids[0]]["account_type"] == "ucaas"
        assert by_id[ids[1]]["has_ucaas"] is False
        assert by_id[ids[2]]["has_ucaas"] is False and by_id[ids[2]]["customer_name"] is None

        r = await call("GET", f"/v1/auth/users?customer_id={first}", headers=users.headers)
        assert [u["id"] for u in r.json()] == [ids[0], ids[3]]
        r = await call("GET", "/v1/auth/users?customer_id=2000000000", headers=users.headers)
        assert r.status_code == 200 and r.json() == []
        for bad in ("abc", "0", "-3", str(2**40)):
            r = await call("GET", f"/v1/auth/users?customer_id={bad}", headers=users.headers)
            assert r.status_code == 422
    users.run(go())


def test_get_one_user(users):
    async def go():
        customer = await mk_customer()
        made = (await create(users.headers, role="readonly", customer_id=customer)).json()
        for prefix in ("/v1", ""):
            r = await call("GET", f"{prefix}/auth/users/{made['id']}", headers=users.headers)
            assert r.status_code == 200 and r.json() == made
        for missing in (2_000_000_000, 0, 2**40):
            r = await call("GET", f"/v1/auth/users/{missing}", headers=users.headers)
            assert code(r) == (404, "user_not_found", None)
    users.run(go())


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------

def test_update_each_field(users):
    async def go():
        from auth.security import verify_password
        first, second = await mk_customer(), await mk_customer()
        made = (await create(users.headers, role="user", customer_id=first)).json()
        url = f"/v1/auth/users/{made['id']}"
        new_email = email()

        r = await call("PUT", url, headers=users.headers, json={
            "email": new_email.upper(), "name": " Grace Hopper ", "role": "readonly",
            "customer_id": second, "status": "disabled", "password": "another-secret-1"})
        assert r.status_code == 200, r.text
        user = r.json()
        assert set(user) == USER_KEYS
        assert (user["email"], user["name"], user["role"], user["customer_id"], user["status"]) == (
            new_email, "Grace Hopper", "readonly", second, "disabled")
        stored = await q1("SELECT password_hash FROM users WHERE id = $1", made["id"])
        assert verify_password("another-secret-1", stored["password_hash"])

        # a disabled account cannot sign in; re-enabled, it can
        credentials = {"email": new_email, "password": "another-secret-1"}
        assert (await call("POST", "/v1/auth/login", json=credentials)).status_code == 401
        r = await call("PUT", url.replace("/v1", ""), headers=users.headers,
                       json={"status": "active"})
        assert r.status_code == 200 and r.json()["status"] == "active"
        assert (await call("POST", "/v1/auth/login", json=credentials)).status_code == 200
        assert (await call("GET", url, headers=users.headers)).json()["last_login"]
    users.run(go())


def test_update_errors(users):
    async def go():
        target = await mk_user("admin")
        url = f"/v1/auth/users/{target}"
        for body in ({}, {"password": None, "name": None}, {"unknown": 1}):
            assert code(await call("PUT", url, headers=users.headers, json=body)) == (
                422, "nothing_to_change", None)
        for value in ("suspended", "", "Active", 1, ["active"]):
            r = await call("PUT", url, headers=users.headers, json={"status": value})
            assert code(r) == (422, "invalid_status", "status")
        for missing in (2_000_000_000, 0, 2**40):
            r = await call("PUT", f"/v1/auth/users/{missing}", headers=users.headers,
                           json={"name": "Nobody"})
            assert code(r) == (404, "user_not_found", None)
    users.run(go())


def test_null_means_not_sent_except_for_customer_id(users):
    """The existing edit form sends only what changed; a client that sends
    ``null`` for the rest changes nothing by it."""
    async def go():
        customer = await mk_customer()
        made = (await create(users.headers, role="user", customer_id=customer)).json()
        r = await call("PUT", f"/v1/auth/users/{made['id']}", headers=users.headers, json={
            "name": "Renamed Person", "email": None, "password": None, "role": None,
            "status": None})
        assert r.status_code == 200
        assert r.json() == {**made, "name": "Renamed Person"}
        r = await call("PUT", f"/v1/auth/users/{made['id']}", headers=users.headers,
                       json={"customer_id": None})
        assert code(r) == (422, "customer_required", "customer_id")
    users.run(go())


def test_role_and_customer_are_checked_on_the_resulting_record(users):
    async def go():
        customer = await mk_customer()
        member = (await create(users.headers, role="user", customer_id=customer)).json()["id"]
        other_admin = (await create(users.headers, role="admin")).json()["id"]

        async def put(user_id, **body):
            return await call("PUT", f"/v1/auth/users/{user_id}", headers=users.headers, json=body)

        # user -> admin keeps the customer as the home customer unless
        # customer_id: null is sent
        r = await put(member, role="admin")
        assert r.status_code == 200, r.text
        assert (r.json()["role"], r.json()["customer_id"]) == ("admin", customer)
        assert r.json()["customer_name"].startswith("PU customer")
        r = await put(member, customer_id=None)
        assert r.status_code == 200
        assert (r.json()["role"], r.json()["customer_id"], r.json()["customer_name"]) == (
            "admin", None, None)
        # an administrator's home customer can be set, and must exist
        assert code(await put(member, customer_id=2_000_000_000)) == (
            404, "customer_not_found", "customer_id")
        assert code(await put(member, customer_id="abc")) == (
            404, "customer_not_found", "customer_id")
        r = await put(member, customer_id=customer)
        assert r.status_code == 200 and r.json()["customer_id"] == customer

        # admin -> user needs a customer, and a real one
        assert code(await put(other_admin, role="user")) == (422, "customer_required", "customer_id")
        assert code(await put(other_admin, role="readonly", customer_id=2_000_000_000)) == (
            404, "customer_not_found", "customer_id")
        r = await put(other_admin, role="readonly", customer_id=customer)
        assert r.status_code == 200 and r.json()["customer_id"] == customer

        # a customer change alone is checked too
        assert code(await put(other_admin, customer_id=None)) == (
            422, "customer_required", "customer_id")
        assert code(await put(other_admin, customer_id=2_000_000_000)) == (
            404, "customer_not_found", "customer_id")
        assert code(await put(other_admin, customer_id="abc")) == (
            422, "customer_required", "customer_id")

        # nothing was half-applied by the refused requests
        row = await q1("SELECT role, customer_id FROM users WHERE id = $1", other_admin)
        assert (row["role"], row["customer_id"]) == ("readonly", customer)
    users.run(go())


def test_records_that_already_break_the_rule_must_be_put_right_in_the_same_request(users):
    async def go():
        customer = await mk_customer()
        orphan = await mk_user("user", None)

        async def put(user_id, **body):
            return await call("PUT", f"/v1/auth/users/{user_id}", headers=users.headers, json=body)

        assert code(await put(orphan, status="disabled")) == (
            422, "customer_required", "customer_id")
        r = await put(orphan, status="disabled", customer_id=customer)
        assert r.status_code == 200 and r.json()["status"] == "disabled"
        # and such a record can always be deleted
        assert (await call("DELETE", f"/v1/auth/users/{await mk_user('user', None)}",
                           headers=users.headers)).status_code == 200
    users.run(go())


def test_a_request_that_changes_nothing_is_answered_without_a_write(users):
    async def go():
        customer = await mk_customer()
        made = (await create(users.headers, role="user", customer_id=customer)).json()
        r = await call("PUT", f"/v1/auth/users/{made['id']}", headers=users.headers, json={
            "email": made["email"].upper(), "name": made["name"], "role": "user",
            "customer_id": customer, "status": "active"})
        assert r.status_code == 200 and r.json() == made
        assert [a["action"] for a in await audit_rows(made["id"])] == ["user_create"]
    users.run(go())


# ---------------------------------------------------------------------------
# Guards: own account, last administrator
# ---------------------------------------------------------------------------

def test_an_administrator_cannot_delete_disable_or_change_the_role_of_their_own_account(users):
    async def go():
        customer = await mk_customer()
        second = await mk_user("admin")  # so the last-administrator guard is not what refuses
        me = f"/v1/auth/users/{users.admin}"
        assert code(await call("DELETE", me, headers=users.headers)) == (
            409, "cannot_change_self", None)
        for body in ({"status": "disabled"}, {"role": "user", "customer_id": customer},
                     {"role": "readonly"}, {"role": "user", "name": "Sneaky Rename"}):
            assert code(await call("PUT", me, headers=users.headers, json=body)) == (
                409, "cannot_change_self", None)
        row = await q1("SELECT role, status, name FROM users WHERE id = $1", users.admin)
        assert (row["role"], row["status"], row["name"]) == ("admin", "active", "Existing Person")

        # a disabled administrator whose session is still open cannot re-enable themself
        await ex("UPDATE users SET status = 'disabled' WHERE id = $1", second)
        r = await call("PUT", f"/v1/auth/users/{second}", headers=as_admin(second),
                       json={"status": "active"})
        assert code(r) == (409, "cannot_change_self", None)

        # what is not role or status is allowed, also when sent with the unchanged values
        r = await call("PUT", me, headers=users.headers, json={
            "name": "Renamed Admin", "role": "admin", "status": "active", "customer_id": None,
            "password": "my-own-new-password"})
        assert r.status_code == 200 and r.json()["name"] == "Renamed Admin"
    users.run(go())


def test_the_last_active_administrator_cannot_be_deleted_disabled_or_demoted(users):
    """Reached with a session that is still open after its account stopped
    being an active administrator (the guard on one's own account covers the
    rest)."""
    async def go():
        customer = await mk_customer()
        gone = await mk_user("admin", status="disabled")
        stale = as_admin(gone)
        last = f"/v1/auth/users/{users.admin}"

        assert code(await call("DELETE", last, headers=stale)) == (409, "last_admin", None)
        for body in ({"status": "disabled"}, {"role": "user", "customer_id": customer},
                     {"role": "readonly", "customer_id": customer}):
            assert code(await call("PUT", last, headers=stale, json=body)) == (
                409, "last_admin", None)
        row = await q1("SELECT role, status FROM users WHERE id = $1", users.admin)
        assert (row["role"], row["status"]) == ("admin", "active")
        # what leaves them an active administrator is allowed
        r = await call("PUT", last, headers=stale, json={"name": "Still The Last"})
        assert r.status_code == 200

        # a disabled administrator, or a customer's user, does not count as "another"
        await mk_user("user", customer)
        assert code(await call("DELETE", last, headers=stale)) == (409, "last_admin", None)

        # with a second active administrator each of the three is allowed
        for body in ({"status": "disabled"}, {"role": "user", "customer_id": customer}, None):
            spare = await mk_user("admin")
            url = f"/v1/auth/users/{spare}"
            r = (await call("PUT", url, headers=users.headers, json=body) if body
                 else await call("DELETE", url, headers=users.headers))
            assert r.status_code == 200, r.text
        # deleting or changing an administrator who is not active is not the last-admin case
        assert (await call("DELETE", f"/v1/auth/users/{gone}",
                           headers=users.headers)).status_code == 200
    users.run(go())


def test_two_administrators_removing_each_other_at_once_leave_one(users):
    async def go():
        customer = await mk_customer()
        removals = [
            lambda uid: ("DELETE", f"/v1/auth/users/{uid}", {}),
            lambda uid: ("PUT", f"/v1/auth/users/{uid}", {"json": {"status": "disabled"}}),
            lambda uid: ("PUT", f"/v1/auth/users/{uid}",
                         {"json": {"role": "user", "customer_id": customer}}),
        ]
        for round_no in range(12):
            await ex("UPDATE users SET status = 'disabled' WHERE role = 'admin' AND email LIKE $1",
                     f"%@{DOMAIN}")
            a, b = await mk_user("admin"), await mk_user("admin")
            first = removals[round_no % 3](b)
            second = removals[(round_no // 3) % 3](a)
            answers = await asyncio.gather(
                call(first[0], first[1], headers=as_admin(a), **first[2]),
                call(second[0], second[1], headers=as_admin(b), **second[2]),
            )
            assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
            refused = next(r for r in answers if r.status_code == 409)
            assert code(refused) == (409, "last_admin", None)
            left = await q1(
                "SELECT count(*) AS n FROM users WHERE role = 'admin' AND status = 'active'")
            assert left["n"] == 1, f"round {round_no}"
    users.run(go())


def test_user_writes_wait_for_the_user_management_lock(users):
    """Every write takes the same transaction-scoped advisory lock before it
    reads what it decides on: held elsewhere, no write gets through."""
    async def go():
        from db import database as db
        from services import user_admin
        customer = await mk_customer()
        spare = await mk_user("admin")
        doomed = await mk_user("user", customer)
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)",
                               user_admin._USER_ADMIN_LOCK_KEY)
            writes = [
                asyncio.ensure_future(create(users.headers, role="admin")),
                asyncio.ensure_future(call("PUT", f"/v1/auth/users/{spare}", headers=users.headers,
                                           json={"status": "disabled"})),
                asyncio.ensure_future(call("DELETE", f"/v1/auth/users/{doomed}",
                                           headers=users.headers)),
            ]
            done, pending = await asyncio.wait(writes, timeout=0.6)
            assert not done and len(pending) == 3
            read = await call("GET", "/v1/auth/users", headers=users.headers)
            assert read.status_code == 200
            await tx.rollback()
        answers = await asyncio.gather(*writes)
        assert [r.status_code for r in answers] == [201, 200, 200]
    users.run(go())


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

def test_delete(users):
    async def go():
        customer = await mk_customer()
        for prefix in ("/v1", ""):
            target = await mk_user("readonly", customer)
            r = await call("DELETE", f"{prefix}/auth/users/{target}", headers=users.headers)
            assert r.status_code == 200 and r.json() == {"deleted": True, "id": target}
            assert await q1("SELECT 1 AS x FROM users WHERE id = $1", target) is None
            again = await call("DELETE", f"{prefix}/auth/users/{target}", headers=users.headers)
            assert code(again) == (404, "user_not_found", None)
        for missing in (0, 2**40):
            r = await call("DELETE", f"/v1/auth/users/{missing}", headers=users.headers)
            assert code(r) == (404, "user_not_found", None)
    users.run(go())


def test_delete_of_a_user_named_on_other_records_is_refused_cleanly(users):
    async def go():
        target = await mk_user("admin")
        await ex("INSERT INTO did_inventory (did, assigned_by) VALUES ($1, $2)",
                 f"+1999555{next(_seq):04d}", target)
        r = await call("DELETE", f"/v1/auth/users/{target}", headers=users.headers)
        assert code(r) == (409, "user_in_use", None)
        assert await q1("SELECT 1 AS x FROM users WHERE id = $1", target)
        assert await audit_rows(target) == []
    users.run(go())


# ---------------------------------------------------------------------------
# Audit, and what must never leave
# ---------------------------------------------------------------------------

def test_create_update_and_delete_are_audited_with_the_acting_administrator(users):
    async def go():
        customer = await mk_customer()
        address = email()
        made = (await create(users.headers, email=address, name="Audited Person",
                             role="user", customer_id=customer)).json()
        url = f"/v1/auth/users/{made['id']}"
        await call("PUT", url, headers=users.headers,
                   json={"status": "disabled", "password": "a-new-secret-value"})
        await call("PUT", url, headers=users.headers,
                   json={"role": "admin", "customer_id": None, "name": "Promoted Person"})
        await call("PUT", url, headers=users.headers, json={"password": "only-the-password"})
        await call("DELETE", url, headers=users.headers)

        rows = await audit_rows(made["id"])
        assert [r["action"] for r in rows] == [
            "user_create", "user_update", "user_update", "user_update", "user_delete"]
        assert all(
            (r["actor_user_id"], r["actor_email"], r["target_type"], r["ip_address"]) == (
                users.admin, f"u{users.admin}@test.example", "user", "127.0.0.1")
            for r in rows)
        assert rows[0]["detail"] == {"email": address, "name": "Audited Person",
                                     "role": "user", "customer_id": customer}
        assert rows[1]["detail"] == {
            "fields": ["status", "password"],
            "changes": {"status": {"from": "active", "to": "disabled"}}}
        assert rows[2]["detail"] == {
            "fields": ["customer_id", "name", "role"],
            "changes": {"customer_id": {"from": customer, "to": None},
                        "name": {"from": "Audited Person", "to": "Promoted Person"},
                        "role": {"from": "user", "to": "admin"}}}
        assert rows[3]["detail"] == {"fields": ["password"], "changes": {}}
        assert rows[4]["detail"] == {"email": address, "name": "Promoted Person", "role": "admin",
                                     "customer_id": None, "status": "disabled"}
    users.run(go())


def test_the_audit_row_uses_the_real_client_address(users):
    async def go():
        r = await call("POST", "/v1/auth/register",
                       headers={**users.headers, "X-Real-IP": "203.0.113.9"},
                       json={"email": email(), "name": "From Proxy", "password": PASSWORD,
                             "role": "admin"})
        assert (await audit_rows(r.json()["id"]))[0]["ip_address"] == "203.0.113.9"
    users.run(go())


def test_a_refused_request_writes_nothing_and_a_change_is_never_committed_unaudited(
        users, monkeypatch):
    async def go():
        from services import user_admin
        customer = await mk_customer()
        target = await mk_user("user", customer)
        before = await q1("SELECT count(*) AS n FROM admin_audit_log")
        await create(users.headers, role="admin", customer_id=2_000_000_000)
        await call("PUT", f"/v1/auth/users/{target}", headers=users.headers,
                   json={"customer_id": None})
        await call("DELETE", f"/v1/auth/users/{users.admin}", headers=users.headers)
        assert await q1("SELECT count(*) AS n FROM admin_audit_log") == before

        async def broken(conn, action, **kw):
            raise RuntimeError("audit log is away")
        monkeypatch.setattr(user_admin, "_audit", broken)
        address = email()
        async with h.client() as c:
            for method, path, body in (
                    ("POST", "/v1/auth/register", {"email": address, "name": "Never Stored",
                                                   "password": PASSWORD, "role": "admin"}),
                    ("PUT", f"/v1/auth/users/{target}", {"status": "disabled"}),
                    ("DELETE", f"/v1/auth/users/{target}", None)):
                with pytest.raises(RuntimeError):
                    await c.request(method, path, headers=users.headers, json=body)
        assert await q1("SELECT 1 AS x FROM users WHERE email = $1", address) is None
        row = await q1("SELECT status FROM users WHERE id = $1", target)
        assert row["status"] == "active"
    users.run(go())


def test_no_password_or_hash_in_any_response_log_record_or_audit_row(users, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = ["Create-Secret-91xK", "Update-Secret-47pQ", "Refused-Secret-" + "z" * 120]

    async def go():
        customer = await mk_customer()
        texts, hashes = [], []

        async def keep(response):
            texts.append(response.text)
            return response

        async def stored_hash(user_id):
            row = await q1("SELECT password_hash FROM users WHERE id = $1", user_id)
            hashes.append(row["password_hash"])

        made = (await keep(await create(users.headers, password=secrets[0], role="user",
                                        customer_id=customer))).json()
        url = f"/v1/auth/users/{made['id']}"
        await stored_hash(made["id"])
        await keep(await call("PUT", url, headers=users.headers,
                              json={"password": secrets[1], "name": "After Reset"}))
        await stored_hash(made["id"])
        # refusals that carry a password: bad password, bad other field, guards
        await keep(await call("PUT", url, headers=users.headers, json={"password": secrets[2]}))
        await keep(await create(users.headers, password=secrets[2], role="admin"))
        await keep(await create(users.headers, password=secrets[0], email="not-an-email"))
        await keep(await create(users.headers, password=secrets[0], email=made["email"],
                                role="admin"))
        await keep(await call("PUT", url, headers=users.headers,
                              json={"password": secrets[0], "role": "admin"}))
        await keep(await call("PUT", f"/v1/auth/users/{users.admin}", headers=users.headers,
                              json={"password": secrets[0], "status": "disabled"}))
        await keep(await call("PUT", "/v1/auth/users/2000000000", headers=users.headers,
                              json={"password": secrets[0]}))
        await keep(await call("GET", url, headers=users.headers))
        await keep(await call("GET", "/v1/auth/users", headers=users.headers))
        await keep(await call("GET", f"/v1/auth/users?customer_id={customer}",
                              headers=users.headers))
        await keep(await call("DELETE", url, headers=users.headers))
        audit = await q("SELECT * FROM admin_audit_log WHERE target_type = 'user'")
        return texts, hashes, repr(audit)

    texts, hashes, audit = users.run(go())
    assert len(hashes) == 2 and hashes[0] != hashes[1]
    assert all(value.startswith("$2") for value in hashes)
    logged = caplog.text + "".join(repr(rec.__dict__) for rec in caplog.records)
    assert "ADMIN_AUDIT action=user_update" in logged
    for forbidden in secrets + hashes + ["password_hash", "not-a-hash"]:
        assert all(forbidden not in text for text in texts), forbidden
        assert forbidden not in logged, forbidden
        assert forbidden not in audit, forbidden
    # the only trace of a password is the word, as a changed field's name
    assert "'fields': ['name', 'password']" in logged


def test_field_rules_are_pure_and_exact():
    from fastapi import HTTPException
    from services import user_admin as ua
    assert ua.clean_email("  Ada@Example.COM ") == "ada@example.com"
    assert ua.clean_name("  Ada  Lovelace ") == "Ada  Lovelace"
    assert ua.check_password("abcdef") == "abcdef"
    assert ua.check_password("x" * 72) == "x" * 72
    for check, bad in ((ua.check_password, "abcde"), (ua.check_password, "x" * 129),
                       (ua.check_password, "x" * 73), (ua.check_role, "root"),
                       (ua.check_status, "suspended"), (ua.clean_email, "a@b"),
                       (ua.clean_name, "\x7f")):
        with pytest.raises(HTTPException) as refused:
            check(bad)
        assert refused.value.status_code == 422
        assert set(refused.value.detail) == {"code", "field", "message"}
