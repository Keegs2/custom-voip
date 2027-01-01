"""Customer account numbers: migration 66_customer_account_numbers.sql and the
five fields on /v1/customers — full stack.

Migration (scratch database built from the real init scripts, customers seeded
BEFORE 66, then the real file applied TWICE):
  * existing rows byte-identical, the five columns NULL; no default, no index;
  * every CHECK accepts NULL and good values and refuses each bad one,
    a trailing newline and non-ASCII digits / letters included;
  * duplicates are allowed; an INSERT that does not name the columns (the old
    API) still works; a held lock makes the file fail fast;
  * check_migrations.sql reports 66 MISSING before and applied after.

API (the real router behind the real JWT middleware):
  * create / get / list / update carry all five, MACNUMs padded to 8;
  * PUT: unsent unchanged, null / "" / spaces clear, clearing alone is a 200,
    null on an older field is still ignored;
  * bad input is a 422 with a plain message that never repeats the value;
  * admin and support rows always have all five keys; tenant rows, /me and
    /rcf/{did}-style joined rows never do;
  * the values never reach the application log, also when the database refuses
    the row for another reason.

All numbers are invented.

Run:  TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests/test_customer_account_numbers.py -q
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from admin_redesign_harness import AdminHarness, asyncpg  # noqa: E402
from voicemail_api_harness import CUST_A, CUST_B, PG_BIN  # noqa: E402
from voicemail_db import CHECK_MIGRATIONS, INIT, EphemeralPG, apply_prerequisites  # noqa: E402

PORT = 55543            # admin-redesign range 55540-55549
MIGRATION_PORT = 55544

MIG_66 = INIT / "66_customer_account_numbers.sql"
FIELDS = ("macnum", "parent_macnum", "salesforce_account_id",
          "connectwise_account_number", "connectwise_company_id")
EMPTY = dict.fromkeys(FIELDS)
SF_ID = "001TESTtest0000AAA"
FULL = {"macnum": "1234567", "parent_macnum": "42", "salesforce_account_id": SF_ID,
        "connectwise_account_number": "1234567", "connectwise_company_id": "Example Dental #7"}
FULL_STORED = {**FULL, "macnum": "01234567", "parent_macnum": "00000042"}


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def _five(row: dict) -> dict:
    return {k: row[k] for k in FIELDS}


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------
class MigrationDB:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.pg = EphemeralPG(PG_BIN, MIGRATION_PORT)
        self.pg.start()
        self.conn = self.run(self.connect())

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    async def connect(self):
        return await asyncpg.connect(host=self.pg.sock, port=self.pg.port, user="postgres",
                                     database="postgres", statement_cache_size=0)

    def sql(self, statement, *args):
        return self.run(self.conn.execute(statement, *args))

    def rows(self, statement, *args):
        return [dict(r) for r in self.run(self.conn.fetch(statement, *args))]

    def check_status(self) -> str:
        return {r["migration"]: r["status"]
                for r in self.rows(CHECK_MIGRATIONS.read_text())}["66_customer_account_numbers"]

    def stop(self):
        self.run(self.conn.close())
        self.pg.stop()
        self.loop.close()


@pytest.fixture(scope="module")
def mig():
    if PG_BIN is None:
        pytest.skip("no local PostgreSQL binaries; set TEST_PG_BIN")
    d = MigrationDB()
    try:
        d.run(apply_prerequisites(d.conn))
        d.sql("INSERT INTO customers (id, name, account_type, balance, credit_limit, status) VALUES "
              "(1, 'Example Dental', 'rcf', 12.5, 100, 'active'), "
              "(2, 'Example Bakery', 'trunk', 0, 0, 'suspended')")
        d.sql("SELECT setval('customers_id_seq', 1000)")
        d.before = d.rows("SELECT * FROM customers ORDER BY id")
        d.check_before = d.check_status()
        d.after = []
        for _ in range(2):
            d.sql(MIG_66.read_text())
            d.after.append(d.rows("SELECT * FROM customers ORDER BY id"))
        yield d
    finally:
        d.stop()


def test_migration_twice_leaves_existing_rows_unchanged(mig):
    assert mig.before
    for rows in mig.after:
        assert rows == [{**row, **EMPTY} for row in mig.before]


def test_migration_columns_checks_and_no_index(mig):
    cols = mig.rows(
        "SELECT column_name, data_type, is_nullable, column_default, "
        "       col_description('customers'::regclass, ordinal_position) AS comment "
        "FROM information_schema.columns WHERE table_name = 'customers' "
        "AND column_name = ANY($1::text[])", list(FIELDS))
    assert {c["column_name"] for c in cols} == set(FIELDS)
    for c in cols:
        assert (c["data_type"], c["is_nullable"], c["column_default"]) == ("text", "YES", None)
        assert c["comment"]
    names = [r["conname"] for r in mig.rows(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'customers'::regclass "
        "AND conname = ANY($1::text[])", [f"customers_{f}_check" for f in FIELDS])]
    assert sorted(names) == sorted(f"customers_{f}_check" for f in FIELDS)
    assert not mig.rows("SELECT 1 FROM pg_indexes WHERE tablename = 'customers' "
                        "AND indexdef ~ 'macnum|salesforce|connectwise'")


def test_check_migrations_row(mig):
    assert mig.check_before == "*** MISSING ***"
    assert mig.check_status() == "applied"


_MACNUM_BAD = ("1234567", "123456789", "00000000", "1234567a", "", " 1234567",
               "01234567\n", "\n01234567", "١٢٣٤٥٦٧٨", "１２３４５６７８")
_SF_BAD = (SF_ID[:15], SF_ID[:17], SF_ID + "A", SF_ID + "\n", SF_ID[:17] + "-",
           SF_ID[:17] + "é", "")
BAD_ROWS = ([("macnum", v) for v in _MACNUM_BAD] + [("parent_macnum", v) for v in _MACNUM_BAD]
            + [("salesforce_account_id", v) for v in _SF_BAD]
            + [("connectwise_account_number", "x" * 65), ("connectwise_company_id", "x" * 65)])


@pytest.mark.parametrize("field,value", BAD_ROWS)
def test_check_refuses(mig, field, value):
    with pytest.raises(asyncpg.exceptions.CheckViolationError) as exc:
        mig.sql(f"UPDATE customers SET {field} = $1::text WHERE id = 1", value)
    assert exc.value.constraint_name == f"customers_{field}_check"


def test_checks_accept_null_good_values_and_duplicates(mig):
    good = {**FULL_STORED, "connectwise_account_number": "é" * 64,   # characters, not bytes
            "connectwise_company_id": "x" * 64}
    sets = ", ".join(f"{f} = ${i}::text" for i, f in enumerate(FIELDS, 1))
    mig.sql(f"UPDATE customers SET {sets}", *good.values())          # both rows: not unique
    assert [_five(r) for r in mig.rows("SELECT * FROM customers")] == [good, good]
    mig.sql(f"UPDATE customers SET {sets}", *[None] * 5)
    assert [_five(r) for r in mig.rows("SELECT * FROM customers")] == [EMPTY, EMPTY]


def test_old_api_insert_still_works(mig):
    row = mig.rows("INSERT INTO customers (name, account_type, credit_limit, traffic_grade, "
                   "daily_limit, cpm_limit, ucaas_enabled) "
                   "VALUES ('Old API', 'rcf', 0, 'standard', 500, 60, false) RETURNING *")[0]
    assert _five(row) == EMPTY


def test_migration_fails_fast_behind_a_lock(mig):
    async def go():
        holder = await mig.connect()
        other = await mig.connect()
        try:
            async with holder.transaction():
                await holder.fetch("SELECT 1 FROM customers")
                with pytest.raises(asyncpg.exceptions.LockNotAvailableError):
                    await asyncio.wait_for(other.execute(MIG_66.read_text()), 10)
        finally:
            await holder.close()
            await other.close()
    mig.run(go())


def test_header_states_command_and_order():
    txt = MIG_66.read_text()
    assert ("hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on "
            "-f /opt/revup/docker/postgres/init/66_customer_account_numbers.sql") in txt
    assert "apply BEFORE the new API build" in txt
    assert "OLD API keeps working" in txt
    assert re.search(r"BEGIN;\s+SET LOCAL lock_timeout = '1s';", txt)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
class ApiHarness(AdminHarness):
    # 63: create sends traffic_grade 'enterprise'. 66 is already in Harness.
    EXTRA_MIGRATIONS = ("63_admin_redesign.sql",)


@pytest.fixture(scope="module")
def h():
    harness = ApiHarness(PORT).start()
    try:
        yield harness
    finally:
        harness.stop()


def _create(h, name="Example Dental", **extra):
    return _ok(h.post("/v1/customers", {"name": name, "account_type": "rcf", **extra}))


def _stored(h, cid):
    return h.rows("SELECT * FROM customers WHERE id = $1", cid)[0]


def test_create_read_list_update_all_five(h):
    created = _create(h, **FULL)
    cid = created["id"]
    assert _five(created) == FULL_STORED
    assert _five(_stored(h, cid)) == FULL_STORED
    assert _five(_ok(h.get(f"/v1/customers/{cid}"))) == FULL_STORED
    for who in ("admin", "support"):
        listed = {c["id"]: c for c in _ok(h.get("/v1/customers", who=who, limit=500))}
        assert _five(listed[cid]) == FULL_STORED, who

    new = {"macnum": " 7 ", "parent_macnum": "87654321",
           "salesforce_account_id": f"  {SF_ID.swapcase()} ",
           "connectwise_account_number": "  CW 9/a  ", "connectwise_company_id": "x" * 64}
    want = {"macnum": "00000007", "parent_macnum": "87654321",
            "salesforce_account_id": SF_ID.swapcase(),
            "connectwise_account_number": "CW 9/a", "connectwise_company_id": "x" * 64}
    assert _five(_ok(h.put(f"/v1/customers/{cid}", new))) == want
    assert _five(_ok(h.get(f"/v1/customers/{cid}"))) == want


def test_contract_put_example(h):
    """Section 6 of the contract: one set, one clear, nothing else changes."""
    cid = _create(h, macnum="1234567", salesforce_account_id=SF_ID,
                  connectwise_account_number="1234567", credit_limit=25)["id"]
    before = _stored(h, cid)
    body = _ok(h.put(f"/v1/customers/{cid}",
                     {"macnum": "7654321", "connectwise_account_number": None}))
    changed = {"macnum": "07654321", "connectwise_account_number": None}
    assert _five(body) == {**_five(before), **changed}
    after = _stored(h, cid)
    assert {**after, "updated_at": None} == {**before, **changed, "updated_at": None}


@pytest.mark.parametrize("raw,stored", [
    ("1", "00000001"), ("1234567", "01234567"), ("12345678", "12345678"),
    ("01234567", "01234567"), ("0012", "00000012"), ("10000000", "10000000")])
def test_macnum_padding(h, raw, stored):
    row = _create(h, macnum=raw, parent_macnum=raw)
    assert row["macnum"] == row["parent_macnum"] == stored


def test_create_empty_means_null_and_duplicates_are_allowed(h):
    assert _five(_create(h)) == EMPTY
    assert _five(_create(h, **dict.fromkeys(FIELDS, ""))) == EMPTY
    assert _five(_create(h, **dict.fromkeys(FIELDS))) == EMPTY
    for _ in range(2):
        assert _five(_create(h, **FULL)) == FULL_STORED


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("empty", [None, "", "   "])
def test_put_clearing_alone_succeeds(h, field, empty):
    cid = _create(h, **FULL)["id"]
    body = _ok(h.put(f"/v1/customers/{cid}", {field: empty}))
    assert _five(body) == {**FULL_STORED, field: None}
    assert _five(_stored(h, cid)) == {**FULL_STORED, field: None}


def test_put_unsent_is_unchanged_and_null_on_old_fields_is_ignored(h):
    cid = _create(h, credit_limit=25, **FULL)["id"]
    body = _ok(h.put(f"/v1/customers/{cid}", {"name": "Example Dental 2"}))
    assert body["name"] == "Example Dental 2" and _five(body) == FULL_STORED

    old_nulls = {"credit_limit": None, "name": None, "status": None, "daily_limit": None}
    _ok(h.put(f"/v1/customers/{cid}", {**old_nulls, "macnum": None}))
    row = _stored(h, cid)
    assert (row["credit_limit"], row["name"], row["status"]) == (25, "Example Dental 2", "active")
    assert row["macnum"] is None

    for body in (old_nulls, {}):
        r = h.put(f"/v1/customers/{cid}", body)
        assert r.status_code == 400 and r.json()["detail"] == "No fields to update"
    assert h.put("/v1/customers/999999", {"macnum": None}).status_code == 404


_MACNUM_MSG = "must be 1 to 8 digits and not all zeros"
_TYPE_MSG = "must be a string or null"
_CHAR_MSG = "contains a character that cannot be stored"
BAD_INPUT = [
    *[(f, v, _MACNUM_MSG) for f in ("macnum", "parent_macnum") for v in (
        "12A4567", "123456789", "00000000", "0", "000000000", "12 345", "-1234567",
        "1234567\x00", "١٢٣٤٥٦٧", "１２３４５６７")],
    *[("salesforce_account_id", v, "must be exactly 18 letters or digits") for v in (
        SF_ID[:15], SF_ID[:17], SF_ID + "A", SF_ID[:17] + "-", SF_ID[:17] + "é")],
    *[(f, "y" * 65, "must be at most 64 characters")
      for f in ("connectwise_account_number", "connectwise_company_id")],
    ("connectwise_account_number", "a\x00b", _CHAR_MSG),
    ("connectwise_company_id", "a\ud800b", _CHAR_MSG),
    *[(f, v, _TYPE_MSG) for f in FIELDS for v in (1234567, 1.5, True, ["1"], {"a": "1"},
                                                  float("nan"))],
]


@pytest.mark.parametrize("field,value,message", BAD_INPUT)
def test_bad_input_is_a_plain_422(h, field, value, message):
    headers = {**h.auth("admin"), "Content-Type": "application/json"}
    count = h.val("SELECT count(*) FROM customers")
    before = _stored(h, CUST_B)
    for method, path in (("POST", "/v1/customers"), ("PUT", f"/v1/customers/{CUST_B}")):
        # json.dumps, not httpx's json=: it also writes NaN and lone surrogates
        r = h.run(h.client.request(method, path, headers=headers,
                                   content=json.dumps({"name": "Bad", field: value})))
        assert r.status_code == 422, (method, r.text)
        assert r.json() == {"detail": [{"type": "value_error", "loc": ["body", field],
                                        "msg": f"{field} {message}"}]}
    assert h.val("SELECT count(*) FROM customers") == count
    assert _stored(h, CUST_B) == before


def test_staff_rows_always_have_all_five_keys(h):
    h.sql("UPDATE customers SET macnum = NULL, parent_macnum = NULL, salesforce_account_id = NULL, "
          "connectwise_account_number = NULL, connectwise_company_id = NULL")
    for who in ("admin", "support"):
        rows = _ok(h.get("/v1/customers", who=who, limit=500))
        assert len(rows) >= 3
        assert all(_five(r) == EMPTY for r in rows)
    assert _five(_ok(h.get(f"/v1/customers/{CUST_A}"))) == EMPTY


def test_tenants_never_receive_them(h):
    from services import tenant_redaction as tr
    assert set(FIELDS) <= tr.FORBIDDEN_TENANT_CUSTOMER_KEYS
    assert not set(FIELDS) & tr.TENANT_CUSTOMER_FIELDS
    assert tr.redact_customer_fields({"did": "x", **FULL}) == {"did": "x"}

    _ok(h.put(f"/v1/customers/{CUST_A}", FULL))
    for who in ("user_a", "ro_a"):
        rows = _ok(h.get("/v1/customers", who=who))
        assert [r["id"] for r in rows] == [CUST_A]
        for body in (rows[0], _ok(h.get("/v1/customers/me", who=who))):
            assert not set(FIELDS) & set(body)
            text = json.dumps(body)
            assert not any(v in text for v in FULL_STORED.values())
        assert h.get(f"/v1/customers/{CUST_A}", who=who).status_code == 403
        assert h.put(f"/v1/customers/{CUST_A}", {"macnum": "1"}, who=who).status_code == 403
    assert h.put(f"/v1/customers/{CUST_A}", {"macnum": "1"}, who="support").status_code == 403


def test_tenant_query_does_not_select_them(h, monkeypatch):
    from db import database as db
    seen = []
    for name in ("fetch_one", "fetch_all"):
        real = getattr(db, name)

        def spy(query, *args, _real=real):
            seen.append(query)
            return _real(query, *args)
        monkeypatch.setattr(db, name, spy)
    for path in ("/v1/customers", "/v1/customers/me"):
        _ok(h.get(path, who="user_a"))
    assert seen and not any(f in q for q in seen for f in FIELDS)


def test_values_never_reach_the_log(h, caplog):
    """A row the database refuses for ANOTHER field is still a 500, and
    PostgreSQL's "Failing row contains (...)" is not logged."""
    caplog.set_level(logging.DEBUG)
    cid = _create(h, **FULL)["id"]
    _ok(h.put(f"/v1/customers/{cid}", FULL))
    assert h.put(f"/v1/customers/{cid}", {"macnum": "99999999X"}).status_code == 422
    assert h.put(f"/v1/customers/{cid}", {"status": "nope"}).status_code == 500
    assert h.post("/v1/customers", {"name": "x", "account_type": "nope", **FULL}).status_code == 500
    text = caplog.text
    assert "customers_status_check" in text and "customers_account_type_check" in text
    for value in (*FULL_STORED.values(), "1234567", "99999999X"):
        assert value not in text
