"""Programmable Voice money (contract K2 script 50, K8) against a REAL
database built from docker/postgres/init/ (tests/pg_harness.py): automatic
rating at CDR ingest, exactly once; the balance functions; per-product
redaction; and the proof that other products are rated as before.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_money.py -q
"""
import asyncio
import datetime as dt
import itertools
import re
import time
import uuid
from decimal import Decimal as D

import pytest

import api_harness as h
import pg_harness
from api_harness import INGEST_SECRET, admin_headers, bearer

_seq = itertools.count(1)
FS = {"X-Ingest-Secret": INGEST_SECRET}

FORBIDDEN = {"carrier_cost", "margin", "total_cost", "rate_per_min", "carrier_used", "network_addr",
             "freeswitch_node", "fraud_score", "fraud_flags", "traffic_grade", "sbc_id",
             "sip_user_agent", "rated_at", "destination_prefix"}
PRICE_KEYS = {"price", "price_unit", "billed_seconds", "price_per_minute"}


async def q(sql, *args):
    from db import database as db
    return await db.fetch_all(sql, *args)


async def q1(sql, *args):
    from db import database as db
    return await db.fetch_one(sql, *args)


async def val(sql, *args):
    row = await q1(sql, *args)
    return row[0] if row else None


async def ex(sql, *args):
    from db import database as db
    return await db.execute(sql, *args)


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


async def mk_rate_table(*rates) -> int:
    """A rate table with ``(prefix, rate_per_min, cost_per_min, connection_fee,
    min_duration, increment)`` rows."""
    table = await val("INSERT INTO rate_tables (name) VALUES ($1) RETURNING id",
                      f"pv test {next(_seq)}")
    for prefix, rate, cost, fee, minimum, increment in rates:
        await ex(
            "INSERT INTO rates (rate_table_id, prefix, rate_per_min, cost_per_min, "
            "connection_fee, min_duration, increment) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            table, prefix, D(rate), D(cost), D(fee), minimum, increment)
    return table


async def mk_customer(*, balance="0", credit_limit="0", account_type="api", fee="0.0100",
                      outbound=None, inbound=None, status="active") -> int:
    """A customer with its own API tier (``fee`` per call; None = no tier) and
    rate tables (None = no assignment, so the default table applies)."""
    n = next(_seq)
    customer = await val(
        "INSERT INTO customers (name, account_type, status, balance, credit_limit) "
        "VALUES ($1, $2, $3, $4, $5) RETURNING id",
        f"PV money {n}", account_type, status, D(balance), D(credit_limit))
    if fee is None:
        await ex("UPDATE customers SET api_tier_id = NULL WHERE id = $1", customer)
    else:
        tier = await val(
            "INSERT INTO cps_tiers (name, tier_type, cps_limit, per_call_fee) "
            "VALUES ($1, 'api', 5, $2) RETURNING id", f"pv_test_tier_{n}", D(fee))
        await ex("UPDATE customers SET api_tier_id = $2 WHERE id = $1", customer, tier)
    if outbound is not None or inbound is not None:
        await ex("INSERT INTO customer_rate_assignments "
                 "(customer_id, inbound_rate_table_id, outbound_rate_table_id) VALUES ($1, $2, $3)",
                 customer, inbound, outbound)
    return customer


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    return await val("INSERT INTO users (email, password_hash, customer_id, role, name) "
                     "VALUES ($1, 'x', $2, $3, $4) RETURNING id",
                     f"pvmoney{n}@test.example", customer_id, role, f"PV Money {n}")


def cdr_body(customer_id, *, billsec=0, duration=None, direction="inbound", product="api",
             to="+16175550199", origin=None, call_uuid=None, hangup="NORMAL_CLEARING",
             started=None, **extra) -> dict:
    start = int(started or (time.time() - 600))
    duration = billsec + 5 if duration is None else duration
    variables = {
        "uuid": call_uuid or str(uuid.uuid4()),
        "direction": direction,
        "product_type": product,
        "customer_id": str(customer_id),
        "destination_number": to,
        "caller_id_number": "+16175550100",
        "start_epoch": str(start),
        "answer_epoch": str(start + 5) if billsec else "0",
        "end_epoch": str(start + duration),
        "duration": str(duration),
        "billsec": str(billsec),
        "hangup_cause": hangup,
        "carrier_used": "carrier-x",
        "FreeSWITCH-Hostname": "east-fs-1",
    }
    if origin:
        variables["pv_origin"] = origin
    variables.update(extra)
    return {"variables": variables}


async def ingest(body) -> dict:
    r = await call("POST", "/v1/cdrs/ingest", json=body, headers=FS)
    assert r.status_code == 200, r.text
    return r.json()


def sid(body) -> str:
    return "CA" + body["variables"]["uuid"].replace("-", "")


async def pv_call(body):
    return await q1("SELECT * FROM pv_calls WHERE call_sid = $1", sid(body))


async def cdr_row(body):
    return await q1("SELECT * FROM cdrs WHERE uuid = $1", body["variables"]["uuid"])


async def ledger(customer_id):
    return await q("SELECT * FROM ledger_entries WHERE customer_id = $1 ORDER BY id", customer_id)


async def balance(customer_id) -> D:
    return await val("SELECT balance FROM customers WHERE id = $1", customer_id)


US = ("1", "0.012", "0.004", "0", 0, 6)


# ===========================================================================
# Automatic rating at ingest
# ===========================================================================

def test_an_api_leg_is_rated_when_its_cdr_arrives_even_if_no_event_was_seen(pg):
    async def go():
        table = await mk_rate_table(("1", "0.012", "0.004", "0.005", 0, 6))
        customer = await mk_customer(balance="10", inbound=table, outbound=table)
        body = cdr_body(customer, billsec=61, direction="inbound")
        assert (await ingest(body))["status"] == "ok"

        leg = await pv_call(body)                       # created from the CDR alone
        assert leg["status"] == "completed" and leg["direction"] == "inbound"
        assert leg["duration_seconds"] == 61 and leg["to_number"] == "+16175550199"
        assert leg["billed_seconds"] == 66              # 61 s in 6-second increments
        assert leg["price"] == D("0.0182")              # 0.005 + 66/60 * 0.012
        assert leg["price_unit"] == "USD" and leg["rated_at"] is not None

        row = await cdr_row(body)
        assert row["rated_at"] is not None and row["billable_ms"] == 66_000
        assert row["total_cost"] == D("0.0182") and row["rate_per_min"] == D("0.012")
        assert row["carrier_cost"] == D("0.0044") and row["margin"] == D("0.0138")

        entries = await ledger(customer)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["amount"] == D("-0.0182") and entry["entry_type"] == "usage"
        assert entry["source"] == "rating" and entry["idempotency_key"] == f"pv_usage:{sid(body)}"
        assert entry["balance_after"] == D("9.9818") == await balance(customer)
        # the customer's ledger entry names what they paid, never the cost
        assert "cost" not in entry["metadata"] and "margin" not in entry["metadata"]
    pg.run(go())


@pytest.mark.parametrize("billsec,minimum,increment,rate,fee,billed,price", [
    (1, 0, 6, "0.012", "0", 6, "0.0012"),
    (6, 0, 6, "0.012", "0", 6, "0.0012"),
    (7, 0, 6, "0.012", "0", 12, "0.0024"),
    (1, 30, 6, "0.012", "0.005", 30, "0.0110"),        # the minimum, plus the connection fee
    (31, 30, 6, "0.012", "0.005", 36, "0.0122"),
    (60, 0, 60, "0.030", "0", 60, "0.0300"),
    (61, 0, 60, "0.030", "0", 120, "0.0600"),
    (59, 0, 1, "0.060", "0", 59, "0.0590"),            # per-second billing
    (10, 0, 6, "0.0125", "0", 12, "0.0025"),
    (5, 0, 6, "0.0125", "0", 6, "0.0013"),             # 0.00125 rounds to the ledger's 4 places
    (3600, 0, 6, "0", "0", 3600, "0.0000"),            # a free rate is a rate
])
def test_increments_minimums_and_the_connection_fee(pg, billsec, minimum, increment, rate, fee,
                                                    billed, price):
    async def go():
        table = await mk_rate_table(("1", rate, "0", fee, minimum, increment))
        customer = await mk_customer(balance="5", inbound=table, outbound=table)
        body = cdr_body(customer, billsec=billsec, direction="outbound")
        await ingest(body)
        leg = await pv_call(body)
        assert leg["direction"] == "outbound-dial"
        assert (leg["billed_seconds"], leg["price"]) == (billed, D(price))
        assert await balance(customer) == D("5") - D(price)
        entries = await ledger(customer)
        assert [e["amount"] for e in entries] == ([-D(price)] if D(price) > 0 else [])
    pg.run(go())


def test_an_unanswered_leg_pays_no_usage_and_no_connection_fee(pg):
    async def go():
        table = await mk_rate_table(("1", "0.012", "0.004", "0.05", 30, 6))
        customer = await mk_customer(balance="5", inbound=table, outbound=table)
        inbound = cdr_body(customer, billsec=0, duration=20, hangup="ORIGINATOR_CANCEL")
        dial = cdr_body(customer, billsec=0, duration=20, direction="outbound", hangup="USER_BUSY")
        placed = cdr_body(customer, billsec=0, duration=20, direction="outbound", origin="rest",
                          hangup="NO_ANSWER")
        for body in (inbound, dial, placed):
            await ingest(body)
        legs = [await pv_call(b) for b in (inbound, dial, placed)]
        assert [leg["status"] for leg in legs] == ["canceled", "busy", "no-answer"]
        assert [leg["price"] for leg in legs[:2]] == [D("0"), D("0")]
        assert all(leg["rated_at"] is not None for leg in legs)
        assert all(leg["billed_seconds"] == 0 for leg in legs)
        # only the API-placed attempt pays, and only its per-call fee
        assert (await pv_call(placed))["price"] == D("0.01")
        entries = await ledger(customer)
        assert [e["amount"] for e in entries] == [D("-0.0100")]
        assert await balance(customer) == D("4.99")
    pg.run(go())


def test_the_per_call_fee_is_part_of_the_one_usage_entry(pg):
    async def go():
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", fee="0.0080", outbound=table, inbound=table)
        body = cdr_body(customer, billsec=60, direction="outbound", origin="rest")
        await ingest(body)
        leg = await pv_call(body)
        assert leg["direction"] == "outbound-api"
        assert leg["price"] == D("0.0200")              # 0.012 usage + 0.008 fee
        entries = await ledger(customer)
        assert len(entries) == 1 and entries[0]["entry_type"] == "usage"
        assert entries[0]["amount"] == D("-0.0200")
        assert '"per_call_fee": 0.0080' in entries[0]["metadata"]
        # the old separate fee entry is gone
        assert await val("SELECT count(*) FROM ledger_entries "
                         "WHERE idempotency_key LIKE 'api_call_fee:%' AND customer_id = $1",
                         customer) == 0
        # legs the API did not place pay no per-call fee
        for direction in ("inbound", "outbound"):
            other = cdr_body(customer, billsec=60, direction=direction)
            await ingest(other)
            assert (await pv_call(other))["price"] == D("0.0120")
    pg.run(go())


@pytest.mark.parametrize("fee", ["0", None])
def test_a_zero_fee_is_zero_and_no_tier_means_no_fee(pg, fee):
    """The old code replaced a 0 fee (and a missing tier) with a made-up 0.01."""
    async def go():
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", fee=fee, outbound=table)
        answered = cdr_body(customer, billsec=60, direction="outbound", origin="rest")
        missed = cdr_body(customer, billsec=0, direction="outbound", origin="rest",
                          hangup="NO_ANSWER")
        await ingest(answered)
        await ingest(missed)
        assert (await pv_call(answered))["price"] == D("0.0120")
        assert (await pv_call(missed))["price"] == D("0")
        assert [e["amount"] for e in await ledger(customer)] == [D("-0.0120")]
        assert await val("SELECT pv_per_call_fee($1)", customer) == D("0")
    pg.run(go())


def test_the_destination_is_matched_whatever_its_spelling(pg):
    async def go():
        assert await val("SELECT pv_rate_destination('+16175550199')") == "16175550199"
        assert await val("SELECT pv_rate_destination('6175550199')") == "16175550199"
        assert await val("SELECT pv_rate_destination('16175550199')") == "16175550199"
        assert await val("SELECT pv_rate_destination('+442079460000')") == "442079460000"
        assert await val("SELECT pv_rate_destination('+1 (617) 555-0199')") == "16175550199"
        assert await val("SELECT pv_rate_destination(NULL)") == ""
        table = await mk_rate_table(US, ("1617", "0.020", "0.004", "0", 0, 6))
        customer = await mk_customer(balance="5", outbound=table)
        for to in ("+16175550199", "6175550199", "16175550199"):
            body = cdr_body(customer, billsec=60, direction="outbound", to=to)
            await ingest(body)
            assert (await pv_call(body))["price"] == D("0.0200"), to    # the longest prefix
    pg.run(go())


def test_a_customer_without_an_assignment_uses_the_default_rate_table(pg):
    async def go():
        default = await val("SELECT id FROM rate_tables WHERE is_default ORDER BY id LIMIT 1")
        rate = await val("SELECT rate_per_min FROM rates WHERE rate_table_id = $1 AND prefix = '1'",
                         default)
        customer = await mk_customer(balance="5")
        body = cdr_body(customer, billsec=60, direction="outbound", to="+15085550123")
        await ingest(body)
        leg = await pv_call(body)
        assert leg["price"] == rate.quantize(D("0.0001")) and leg["rated_at"] is not None
    pg.run(go())


# ===========================================================================
# Exactly once
# ===========================================================================

def test_a_repeated_cdr_is_rated_once(pg):
    async def go():
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", fee="0.01", outbound=table)
        body = cdr_body(customer, billsec=120, direction="outbound", origin="rest")
        assert (await ingest(body))["status"] == "ok"
        for _ in range(3):
            assert (await ingest(body))["status"] == "duplicate"
        bulk = await call("POST", "/v1/cdrs/ingest/bulk", json=[body, body], headers=FS)
        assert bulk.json()["duplicate"] == 2
        admin = await call("POST", f"/v1/cdrs/{body['variables']['uuid']}/rate",
                           headers=admin_headers())
        assert admin.status_code == 404                 # already rated
        entries = await ledger(customer)
        assert len(entries) == 1 and entries[0]["amount"] == D("-0.0340")
        assert await balance(customer) == D("4.9660")
        assert await val("SELECT count(*) FROM pv_call_events WHERE call_sid = $1 "
                         "AND type LIKE 'call.%'", sid(body)) == 3   # initiated, answered, completed
    pg.run(go())


def test_concurrent_workers_rate_a_leg_once(pg):
    """Four API workers get the same CDR at once, an administrator presses
    Rate, and a second batch arrives: one ledger entry, one balance move."""
    async def go():
        from db import database as db
        from pv import rating
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", fee="0.01", outbound=table)
        body = cdr_body(customer, billsec=120, direction="outbound", origin="rest")
        v = body["variables"]
        start = dt.datetime.fromtimestamp(int(v["start_epoch"]), tz=dt.timezone.utc)
        await ex(
            "INSERT INTO cdrs (uuid, customer_id, product_type, direction, destination, "
            "start_time, answer_time, end_time, duration_ms, billable_ms) "
            "VALUES ($1, $2, 'api', 'outbound', $3, $4, $4, $4, 125000, 120000)",
            v["uuid"], customer, v["destination_number"], start)
        cdr = {"uuid": v["uuid"], "customer_id": customer, "direction": "outbound",
               "caller_id": "+16175550100", "destination": v["destination_number"],
               "start_time": start, "answer_time": start, "end_time": start,
               "duration_seconds": 125, "billsec": 120, "hangup_cause": "NORMAL_CLEARING",
               "sip_code": 200, "node": "east-fs-1", "variables": v}
        pool = await db.get_pool()

        async def worker():
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await rating.finalize_call_from_cdr(conn, cdr)

        async def administrator():
            async with pool.acquire() as conn:
                return await conn.fetchval("SELECT rate_cdr($1)", v["uuid"])

        results = await asyncio.gather(worker(), worker(), administrator(), worker(), worker(),
                                       administrator(), return_exceptions=True)
        assert not [r for r in results if isinstance(r, Exception)], results
        await asyncio.gather(*(worker() for _ in range(4)))

        entries = await ledger(customer)
        assert len(entries) == 1 and entries[0]["amount"] == D("-0.0340")
        assert await balance(customer) == D("4.9660")
        leg = await pv_call(body)
        assert leg["price"] == D("0.0340") and leg["status"] == "completed"
        assert await val("SELECT count(*) FROM pv_calls WHERE call_sid = $1", sid(body)) == 1
    pg.run(go())


def test_a_leg_already_closed_by_its_events_is_only_rated(pg):
    async def go():
        from pv import calls
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", inbound=table)
        body = cdr_body(customer, billsec=30)
        call_sid = sid(body)
        now = dt.datetime.now(dt.timezone.utc)
        for event_type, detail in (
            ("call.initiated", {"direction": "inbound", "from": "+16175550100",
                                "to": "+16175550199"}),
            ("call.answered", {}),
            ("call.completed", {"status": "completed", "duration_seconds": 29,
                                "hangup_cause": "NORMAL_CLEARING"}),
        ):
            await calls.emit({"event_id": str(uuid.uuid4()), "call_sid": call_sid,
                              "customer_id": customer, "at": now, "type": event_type,
                              "detail": detail})
        await ingest(body)
        leg = await pv_call(body)
        assert leg["status"] == "completed" and leg["duration_seconds"] == 29   # not rewritten
        assert leg["price"] == D("0.0060") and leg["billed_seconds"] == 30
    pg.run(go())


# ===========================================================================
# No silent defaults
# ===========================================================================

def test_an_unrated_destination_is_not_billed_and_is_listed_for_an_admin(pg):
    async def go():
        uk_only = await mk_rate_table(("44", "0.015", "0.008", "0", 0, 6))
        customer = await mk_customer(balance="5", fee="0.01", outbound=uk_only)
        user = await mk_user(customer)
        body = cdr_body(customer, billsec=120, direction="outbound", origin="rest",
                        to="+16175550199")
        await ingest(body)
        await ingest(body)

        leg = await pv_call(body)
        assert leg["status"] == "completed" and leg["duration_seconds"] == 120
        assert leg["rated_at"] is None and leg["price"] is None and leg["billed_seconds"] is None
        row = await cdr_row(body)
        assert row["rated_at"] is None and row["rate_per_min"] is None
        assert await ledger(customer) == [] and await balance(customer) == D("5")
        notes = await q("SELECT detail FROM pv_call_events WHERE call_sid = $1 "
                        "AND type = 'unrated'", sid(body))
        assert len(notes) == 1 and "no_rate" in notes[0]["detail"]

        listed = await call("GET", "/v1/cdrs/unrated", headers=admin_headers())
        assert listed.status_code == 200
        mine = [c for c in listed.json()["unrated"] if c["uuid"] == body["variables"]["uuid"]]
        assert len(mine) == 1 and mine[0]["customer_id"] == customer
        assert mine[0]["answered_seconds"] == 120
        tenant = await call("GET", "/v1/cdrs/unrated", headers=bearer(user, "user", customer))
        assert tenant.status_code == 403

        # the administrator adds the rate and rates the leg: billed once, fee included
        await ex("INSERT INTO rates (rate_table_id, prefix, rate_per_min, cost_per_min, increment) "
                 "VALUES ($1, '1', 0.012, 0.004, 6)", uk_only)
        rate = await call("POST", f"/v1/cdrs/{body['variables']['uuid']}/rate",
                          headers=admin_headers())
        assert rate.status_code == 200 and rate.json()["cost"] == pytest.approx(0.034)
        again = await call("POST", f"/v1/cdrs/{body['variables']['uuid']}/rate",
                           headers=admin_headers())
        assert again.status_code == 404
        assert (await pv_call(body))["price"] == D("0.0340")
        assert [e["amount"] for e in await ledger(customer)] == [D("-0.0340")]
        listed = await call("GET", "/v1/cdrs/unrated", headers=admin_headers())
        assert body["variables"]["uuid"] not in [c["uuid"] for c in listed.json()["unrated"]]
    pg.run(go())


def test_ingest_answers_200_when_the_leg_cannot_be_finalised(pg):
    """A CDR without a real customer is stored and listed as unrated; the
    ingest never fails (FreeSWITCH would retry forever)."""
    async def go():
        body = cdr_body(0, billsec=30)
        assert (await ingest(body))["status"] == "ok"
        assert await pv_call(body) is None
        assert (await cdr_row(body))["rated_at"] is None
        listed = await call("GET", "/v1/cdrs/unrated", headers=admin_headers())
        assert body["variables"]["uuid"] in [c["uuid"] for c in listed.json()["unrated"]]
    pg.run(go())


# ===========================================================================
# The update of cdrs is bounded by the call's start time
# ===========================================================================

def test_rating_touches_only_the_cdr_row_at_the_calls_start_time(pg):
    async def go():
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", inbound=table)
        body = cdr_body(customer, billsec=60)
        v = body["variables"]
        old = dt.datetime.fromtimestamp(int(v["start_epoch"]), tz=dt.timezone.utc) \
            - dt.timedelta(days=30)
        # a row with the same uuid in another (older, compressed) chunk
        await ex(
            "INSERT INTO cdrs (uuid, customer_id, product_type, direction, destination, "
            "start_time, end_time, duration_ms, billable_ms) "
            "VALUES ($1, $2, 'api', 'inbound', '+16175550199', $3, $3, 60000, 60000)",
            v["uuid"], customer, old)
        from pv import rating
        from db import database as db
        start = dt.datetime.fromtimestamp(int(v["start_epoch"]), tz=dt.timezone.utc)
        await ex(
            "INSERT INTO cdrs (uuid, customer_id, product_type, direction, destination, "
            "start_time, answer_time, end_time, duration_ms, billable_ms) "
            "VALUES ($1, $2, 'api', 'inbound', '+16175550199', $3, $3, $3, 65000, 60000)",
            v["uuid"], customer, start)
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await rating.finalize_call_from_cdr(conn, {
                    "uuid": v["uuid"], "customer_id": customer, "direction": "inbound",
                    "caller_id": "+16175550100", "destination": "+16175550199",
                    "start_time": start, "answer_time": start, "end_time": start,
                    "duration_seconds": 65, "billsec": 60, "hangup_cause": "NORMAL_CLEARING",
                    "sip_code": 200, "node": None, "variables": v})
        both = await q("SELECT start_time, rated_at, total_cost FROM cdrs WHERE uuid = $1 "
                       "ORDER BY start_time", v["uuid"])
        assert both[0]["rated_at"] is None and both[0]["total_cost"] == D("0")   # untouched
        assert both[1]["rated_at"] is not None and both[1]["total_cost"] == D("0.012")
    pg.run(go())


def test_every_update_of_cdrs_in_the_rating_functions_names_the_start_time(pg):
    async def go():
        for name in ("rate_cdr", "pv_rate_call"):
            source = await val("SELECT prosrc FROM pg_proc WHERE proname = $1", name)
            updates = re.findall(r"UPDATE cdrs.*?;", source, flags=re.S)
            assert updates, name
            for statement in updates:
                assert re.search(r"WHERE uuid = p_uuid AND start_time = \w+;", statement), name
    pg.run(go())


# ===========================================================================
# The ledger invariant, and usage
# ===========================================================================

def test_ledger_invariant_and_usage_totals(pg):
    async def go():
        from db import database as db
        from pv import usage
        from services import ledger as ledger_service
        table = await mk_rate_table(("1", "0.0125", "0.004", "0.0005", 0, 6),
                                    ("44", "0.0333", "0.02", "0", 0, 1))
        customer = await mk_customer(balance="0", fee="0.0075", outbound=table, inbound=table)
        await ledger_service.post_ledger_entry(
            customer, amount=D("25"), entry_type="topup", source="admin",
            idempotency_key=f"topup:{uuid.uuid4()}")
        legs = [
            cdr_body(customer, billsec=5, direction="outbound", origin="rest"),
            cdr_body(customer, billsec=47, direction="outbound", origin="rest",
                     to="+442079460000"),
            cdr_body(customer, billsec=0, direction="outbound", origin="rest", hangup="USER_BUSY"),
            cdr_body(customer, billsec=611),
            cdr_body(customer, billsec=13, direction="outbound"),
            cdr_body(customer, billsec=0, hangup="ORIGINATOR_CANCEL"),
            cdr_body(customer, billsec=90, direction="outbound", to="+819012345678"),  # unrated
        ]
        for body in legs:
            await ingest(body)
            await ingest(body)

        check = await ledger_service.reconcile_balance(customer)
        assert check["reconciled"] is True and check["balance"] < D("25")
        entries = await ledger(customer)
        usage_entries = [e for e in entries if e["entry_type"] == "usage"]
        assert all(e["idempotency_key"].startswith("pv_usage:CA") for e in usage_entries)
        # every entry's balance_after is the running sum
        running = D("0")
        for entry in entries:
            running += entry["amount"]
            assert entry["balance_after"] == running

        prices = [(await pv_call(b))["price"] for b in legs]
        assert prices[-1] is None                                    # the unrated leg
        assert sum(p for p in prices if p is not None) == -sum(e["amount"] for e in usage_entries)
        # each price is exactly its ledger entry (four decimals, no drift)
        by_key = {e["idempotency_key"]: e["amount"] for e in usage_entries}
        for body, price in zip(legs, prices):
            if price:
                assert by_key[f"pv_usage:{sid(body)}"] == -price

        pool = await db.get_pool()
        now = dt.datetime.now(dt.timezone.utc)
        async with pool.acquire() as conn:
            report = await usage.daily_usage(conn, customer, now - dt.timedelta(days=1),
                                             now + dt.timedelta(days=1))
            empty = await usage.daily_usage(conn, customer, now - dt.timedelta(days=9),
                                            now - dt.timedelta(days=8))
        assert report["totals"]["calls"] == len(legs)
        assert report["totals"]["amount"] == -sum(e["amount"] for e in usage_entries)
        billed = [(await pv_call(b))["billed_seconds"] or 0 for b in legs]
        assert report["totals"]["billed_seconds"] == sum(billed) > 0
        assert sum(d["amount"] for d in report["data"]) == report["totals"]["amount"]
        assert report["currency"] == "USD"
        assert empty["data"] == [] and empty["totals"]["calls"] == 0
    pg.run(go())


# ===========================================================================
# Other products are rated exactly as before
# ===========================================================================

def _legacy_rate_cdr_sql() -> str:
    """rate_cdr() as 40_payments_ledger.sql defines it, under another name."""
    text = (pg_harness.INIT_DIR / "40_payments_ledger.sql").read_text()
    start = text.index("CREATE OR REPLACE FUNCTION rate_cdr(")
    end = text.index("$$;", start) + 3
    return text[start:end].replace("FUNCTION rate_cdr(", "FUNCTION rate_cdr_legacy(")


@pytest.mark.parametrize("product,direction,destination,assigned", [
    ("rcf", "inbound", "16175550199", False),
    ("rcf", "outbound", "+16175550199", False),        # no prefix matches: the old default rate
    ("trunk", "outbound", "442079460000", False),
    ("trunk", "outbound", "18005550100", True),
    ("trunk", "inbound", "16175550199", True),
    ("ucaas", "outbound", "999", True),                # unknown destination, assigned table
    ("bot", "outbound", "12125550100", False),
])
def test_other_products_are_rated_exactly_as_before(pg, product, direction, destination,
                                                    assigned):
    pg.pg.psql(_legacy_rate_cdr_sql())

    async def go():
        table = await mk_rate_table(("1", "0.0137", "0.0061", "0.0025", 30, 6),
                                    ("1800", "0.0219", "0.0150", "0", 0, 60)) if assigned else None
        customers = [await mk_customer(balance="50", account_type="hybrid",
                                       outbound=table, inbound=table) for _ in range(2)]
        start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=10)
        uuids = [str(uuid.uuid4()) for _ in range(2)]
        for customer, cdr_uuid in zip(customers, uuids):
            await ex(
                "INSERT INTO cdrs (uuid, customer_id, product_type, direction, destination, "
                "start_time, answer_time, end_time, duration_ms, billable_ms) "
                "VALUES ($1, $2, $3, $4, $5, $6, $6, $6, 47300, 41000)",
                cdr_uuid, customer, product, direction, destination, start)
        old = await val("SELECT rate_cdr_legacy($1)", uuids[0])
        new = await val("SELECT rate_cdr($1)", uuids[1])
        assert new == old and old is not None

        columns = ("billable_ms", "rate_per_min", "total_cost", "carrier_cost", "margin")
        rows = [await q1("SELECT * FROM cdrs WHERE uuid = $1", u) for u in uuids]
        assert all(r["rated_at"] is not None for r in rows)
        assert [rows[0][c] for c in columns] == [rows[1][c] for c in columns]

        assert await balance(customers[0]) == await balance(customers[1]) != D("50")
        entries = [(await ledger(c))[0] for c in customers]
        for field in ("amount", "currency", "entry_type", "source", "balance_after"):
            assert entries[0][field] == entries[1][field], field
        assert [e["idempotency_key"] for e in entries] == uuids
        assert entries[0]["metadata"].replace(uuids[0], "U") == \
            entries[1]["metadata"].replace(uuids[1], "U")
        assert len(await ledger(customers[1])) == 1
        # rating again is a no-op in both
        assert await val("SELECT rate_cdr_legacy($1)", uuids[0]) is None
        assert await val("SELECT rate_cdr($1)", uuids[1]) is None
        # and nothing of Programmable Voice was touched
        assert await val("SELECT count(*) FROM pv_calls WHERE customer_id = ANY($1::int[])",
                         customers) == 0
    pg.run(go())


def test_ingest_does_not_rate_other_products(pg):
    async def go():
        customer = await mk_customer(balance="5", account_type="hybrid")
        for product in ("trunk", "rcf"):
            body = cdr_body(customer, billsec=60, product=product, direction="outbound")
            await ingest(body)
            row = await cdr_row(body)
            assert row["rated_at"] is None and row["total_cost"] == D("0")
            assert await pv_call(body) is None
        assert await ledger(customer) == [] and await balance(customer) == D("5")
    pg.run(go())


# ===========================================================================
# pv_max_call_seconds / pv_max_inbound_seconds
# ===========================================================================

def test_max_call_seconds_edges(pg):
    async def go():
        async def seconds(customer, to="+16175550199"):
            return await val("SELECT pv_max_call_seconds($1, $2)", customer, to)

        # 0.60 per minute = one cent a second, 6-second increments, 1 cent per call
        table = await mk_rate_table(("1", "0.60", "0.1", "0", 0, 6),
                                    ("1900", "0.60", "0.1", "0.50", 0, 6),
                                    ("1808", "0.60", "0.1", "0", 60, 6),
                                    ("1877", "0", "0", "0", 0, 6))
        rich = await mk_customer(balance="1.00", fee="0.01", outbound=table)
        assert await seconds(rich) == 96                 # 0.99 buys 99 s, in 6 s steps: 96
        assert await seconds(rich, "6175550199") == 96   # any spelling of the number
        assert await seconds(rich, "+442079460000") == 0  # no rate: refuse
        assert await seconds(rich, "") == 0
        assert await seconds(rich, "+19005550100") == 48  # the connection fee comes off first
        assert await seconds(rich, "+18775550100") == 14400   # a free rate: the clamp

        assert await seconds(await mk_customer(balance="0", outbound=table)) == 0
        assert await seconds(await mk_customer(balance="-5", outbound=table)) == 0
        assert await seconds(await mk_customer(balance="0.01", outbound=table)) == 0   # the fee only
        assert await seconds(await mk_customer(balance="0.06", outbound=table)) == 0   # 5 s < one step
        assert await seconds(await mk_customer(balance="0.07", outbound=table)) == 6
        assert await seconds(await mk_customer(balance="0.07", fee=None, outbound=table)) == 6
        assert await seconds(await mk_customer(balance="0.06", fee=None, outbound=table)) == 6
        # the credit limit counts, also below zero
        assert await seconds(await mk_customer(balance="0", credit_limit="1", outbound=table)) == 96
        assert await seconds(await mk_customer(balance="-0.50", credit_limit="1",
                                               outbound=table)) == 48
        # cannot pay for the minimum duration: refuse
        assert await seconds(await mk_customer(balance="0.50", outbound=table),
                             "+18085550100") == 0
        assert await seconds(await mk_customer(balance="0.70", outbound=table),
                             "+18085550100") == 66
        # the clamp, and a free destination with no money at all
        assert await seconds(await mk_customer(balance="100000", outbound=table)) == 14400
        assert await seconds(await mk_customer(balance="0", outbound=table), "+18775550100") == 0
        # not an active customer, or no customer
        assert await seconds(await mk_customer(balance="9", outbound=table,
                                               status="suspended")) == 0
        assert await seconds(2_000_000_000) == 0
        assert await seconds(None) == 0
        # always a whole number in [0, 14400]
        assert isinstance(await seconds(rich), int)
    pg.run(go())


def test_a_call_cut_at_max_call_seconds_never_costs_more_than_is_available(pg):
    async def go():
        for cents, rate, fee, connection, minimum, increment in [
            (100, "0.0137", "0.01", "0.0025", 30, 6), (7, "0.60", "0.01", "0", 0, 6),
            (333, "0.0219", "0", "0.05", 0, 60), (50, "0.0125", "0.008", "0", 0, 1),
            (2, "0.012", "0.01", "0.0099", 6, 6),
        ]:
            table = await mk_rate_table(("1", rate, "0", connection, minimum, increment))
            available = D(cents) / 100
            customer = await mk_customer(balance=str(available), fee=fee, outbound=table)
            limit = await val("SELECT pv_max_call_seconds($1, '+16175550199')", customer)
            if limit == 0:
                continue
            body = cdr_body(customer, billsec=limit, direction="outbound", origin="rest")
            await ingest(body)
            price = (await pv_call(body))["price"]
            assert price <= available + D("0.00005"), (cents, rate, limit, price)
            assert await balance(customer) >= D("-0.0001")
    pg.run(go())


def test_max_inbound_seconds_edges(pg):
    async def go():
        async def seconds(customer):
            return await val("SELECT pv_max_inbound_seconds($1)", customer)

        async def number(customer, did, enabled=True):
            await ex("INSERT INTO api_dids (customer_id, did, voice_url, enabled) "
                     "VALUES ($1, $2, 'https://app.customer.test/voice', $3)",
                     customer, did, enabled)

        n = next(_seq)
        cheap, dear, unrated = f"+1617555{n:04d}", f"+1212555{n:04d}", f"+4420794{n:05d}"
        table = await mk_rate_table(("1617", "0.60", "0", "0", 0, 6),
                                    ("1212", "1.20", "0", "0.10", 0, 6))
        customer = await mk_customer(balance="1.00", fee="0.50", inbound=table)
        assert await seconds(customer) == 0              # no number yet: nothing to bill by
        await number(customer, cheap)
        assert await seconds(customer) == 96             # 1.00 at a cent a second; no per-call fee
        await number(customer, dear)
        assert await seconds(customer) == 42             # the dearest number decides
        await number(customer, unrated, enabled=False)
        assert await seconds(customer) == 42             # a disabled number does not count
        await ex("UPDATE api_dids SET enabled = true WHERE did = $1", unrated)
        assert await seconds(customer) == 0              # a number that cannot be billed: refuse
        await ex("DELETE FROM api_dids WHERE did = $1", unrated)

        await ex("UPDATE customers SET balance = 0 WHERE id = $1", customer)
        assert await seconds(customer) == 0
        await ex("UPDATE customers SET balance = 100000, status = 'suspended' WHERE id = $1",
                 customer)
        assert await seconds(customer) == 0
        await ex("UPDATE customers SET status = 'active' WHERE id = $1", customer)
        assert await seconds(customer) == 14400
        assert await seconds(2_000_000_000) == 0
    pg.run(go())


# ===========================================================================
# Redaction per product
# ===========================================================================

def test_redaction_keeps_the_price_on_api_rows_only():
    from services import tenant_redaction as tr
    internal = {k: 1 for k in tr.FORBIDDEN_TENANT_CDR_KEYS}
    priced = {"price": 2, "price_unit": "USD", "billed_seconds": 6, "price_per_minute": 3}
    base = {"uuid": "u", "destination": "+1", "mos": 4.1}

    api = tr.redact_cdr_row({**base, **internal, **priced, "product_type": "api"})
    assert api == {**base, **priced, "product_type": "api"}
    for product in ("trunk", "rcf", "ucaas", "voicemail", "bot", None):
        other = tr.redact_cdr_row({**base, **internal, **priced, "product_type": product})
        assert other == {**base, "product_type": product}
    # never for anyone: cost, margin, carrier, node
    for key in ("carrier_cost", "margin", "total_cost", "rate_per_min", "carrier_used",
                "freeswitch_node", "network_addr"):
        assert key in tr.FORBIDDEN_TENANT_CDR_KEYS and key not in tr.API_PRICE_KEYS
    assert tr.API_PRICE_KEYS == PRICE_KEYS


def test_an_api_customer_sees_the_price_of_their_own_calls_and_nothing_internal(pg):
    async def go():
        table = await mk_rate_table(("1", "0.012", "0.004", "0", 0, 6))
        customer = await mk_customer(balance="5", account_type="hybrid", outbound=table,
                                     inbound=table)
        other = await mk_customer(balance="5", outbound=table)
        user, stranger = await mk_user(customer), await mk_user(other)
        api_leg = cdr_body(customer, billsec=61, direction="outbound", origin="rest")
        unrated_leg = cdr_body(customer, billsec=30, direction="outbound", to="+819012345678")
        trunk_leg = cdr_body(customer, billsec=61, product="trunk", direction="outbound")
        for body in (api_leg, unrated_leg, trunk_leg):
            await ingest(body)
        await val("SELECT rate_cdr($1)", trunk_leg["variables"]["uuid"])    # a rated trunk call
        tenant = bearer(user, "user", customer)

        listed = (await call("GET", "/v1/cdrs", headers=tenant)).json()["cdrs"]
        by_uuid = {c["uuid"]: c for c in listed}
        assert set(by_uuid) == {b["variables"]["uuid"] for b in (api_leg, unrated_leg, trunk_leg)}
        for shape in (by_uuid[api_leg["variables"]["uuid"]],
                      (await call("GET", f"/v1/cdrs/{api_leg['variables']['uuid']}",
                                  headers=tenant)).json()):
            assert float(shape["price"]) == pytest.approx(0.0232)        # usage + per-call fee
            assert shape["price_unit"] == "USD" and shape["billed_seconds"] == 66
            assert float(shape["price_per_minute"]) == pytest.approx(0.012)
            assert not (set(shape) & FORBIDDEN)
        # not rated yet: the keys are there and empty (never a default 0 price)
        pending = by_uuid[unrated_leg["variables"]["uuid"]]
        assert pending["price"] is None and pending["price_per_minute"] is None
        # another product's call: exactly the old tenant shape, no price
        trunk = by_uuid[trunk_leg["variables"]["uuid"]]
        assert not (set(trunk) & (FORBIDDEN | PRICE_KEYS))
        detail = (await call("GET", f"/v1/cdrs/{trunk_leg['variables']['uuid']}",
                             headers=tenant)).json()
        assert not (set(detail) & (FORBIDDEN | PRICE_KEYS)) and detail["product_type"] == "trunk"
        from routers import cdrs as cdrs_router
        from services import tenant_redaction as tr
        assert set(detail) == (set(tr.tenant_cdr_columns(cdrs_router._CDR_DETAIL_COLUMNS))
                               - {"duration_ms", "billable_ms"}
                               | {"duration_seconds", "billable_seconds"})

        # another customer never sees the call; the admin sees everything
        foreign = await call("GET", f"/v1/cdrs/{api_leg['variables']['uuid']}",
                             headers=bearer(stranger, "user", other))
        assert foreign.status_code == 404
        admin = (await call("GET", f"/v1/cdrs/{api_leg['variables']['uuid']}",
                            headers=admin_headers())).json()
        assert {"carrier_cost", "margin", "total_cost", "carrier_used",
                "freeswitch_node"} <= set(admin)
        assert "price" not in admin
        summary = (await call("GET", "/v1/cdrs/summary", headers=tenant)).json()["summary"]
        assert summary and all("total_cost" not in row for row in summary)
    pg.run(go())


# ===========================================================================
# Small pure rules
# ===========================================================================

@pytest.mark.parametrize("cdr,status", [
    ({"billsec": 3, "hangup_cause": "NORMAL_CLEARING"}, "completed"),
    ({"billsec": 0, "answer_time": dt.datetime(2026, 1, 1), "hangup_cause": "x"}, "completed"),
    ({"billsec": 0, "hangup_cause": "USER_BUSY"}, "busy"),
    ({"billsec": 0, "hangup_cause": "NO_ANSWER"}, "no-answer"),
    ({"billsec": 0, "hangup_cause": "NO_USER_RESPONSE"}, "no-answer"),
    ({"billsec": 0, "hangup_cause": "ALLOTTED_TIMEOUT"}, "no-answer"),
    ({"billsec": 0, "hangup_cause": "ORIGINATOR_CANCEL"}, "canceled"),
    ({"billsec": 0, "hangup_cause": "CALL_REJECTED"}, "failed"),
    ({"billsec": 0, "hangup_cause": None}, "failed"),
])
def test_status_from_cdr(cdr, status):
    from pv import rating
    assert rating.status_from_cdr(cdr) == status


def test_direction_from_cdr():
    from pv import rating
    assert rating.direction_from_cdr({"direction": "outbound",
                                      "variables": {"pv_origin": "rest"}}) == "outbound-api"
    assert rating.direction_from_cdr({"direction": "outbound", "variables": {}}) == "outbound-dial"
    assert rating.direction_from_cdr({"direction": "inbound"}) == "inbound"


def test_the_completed_callback_of_a_leg_closed_by_its_cdr_carries_billed_minutes(pg):
    async def go():
        from urllib.parse import parse_qsl
        table = await mk_rate_table(US)
        customer = await mk_customer(balance="5", inbound=table)
        did = f"+1617556{next(_seq):04d}"
        await ex("INSERT INTO api_dids (customer_id, did, voice_url, status_callback) "
                 "VALUES ($1, $2, 'https://app.customer.test/voice', "
                 "'https://app.customer.test/status')", customer, did)
        body = cdr_body(customer, billsec=61, to=did)
        await ingest(body)
        await ingest(body)
        queued = await q("SELECT * FROM pv_webhook_outbox WHERE call_sid = $1", sid(body))
        assert len(queued) == 1 and queued[0]["event"] == "completed"
        sent = dict(parse_qsl(queued[0]["body"]))
        assert sent["CallStatus"] == "completed" and sent["CallDuration"] == "61"
        assert sent["Duration"] == "2" and sent["To"] == did      # 66 billed seconds
    pg.run(go())


def test_a_call_closed_from_its_cdr_alone_has_an_answer_time(pg):
    """No live event was seen: the CDR must still leave the call answered,
    with its talk time, not "completed but never answered"."""
    async def scenario():
        customer = await mk_customer(balance="5")
        body = cdr_body(customer, billsec=42, direction="outbound", origin="rest")
        await ingest(body)
        row = await pv_call(body)
        assert row["status"] == "completed"
        assert row["answered_at"] is not None
        assert row["duration_seconds"] == 42

    pg.run(scenario())
