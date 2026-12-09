"""Programmable Voice callback delivery and signing secrets (contract K5, K7)
against a REAL database built from docker/postgres/init/ (tests/pg_harness.py).

The customers' servers are a fake ``httpx`` transport and DNS is a fake
resolver: nothing here touches the network. Time is a fake clock.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_delivery.py -q
"""
import asyncio
import datetime as dt
import hashlib
import hmac
import itertools
import uuid
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

import api_harness  # noqa: F401  (import path)
import pg_harness
from pv import delivery, signing
from pv.delivery import outbox, transport, worker
from services.webhook_signing import compute_signature

_seq = itertools.count(1)
PUBLIC_IP = "93.184.216.34"
T0 = dt.datetime(2026, 12, 9, 12, 0, 0, tzinfo=dt.timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += dt.timedelta(**kw)


class Receiver:
    """The customer's server: records every request, answers from a script."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(200, text="ok")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)

    def event_ids(self) -> list[str]:
        return [r.headers["x-crag-event-id"] for r in self.requests]


@pytest.fixture()
def env(pg, monkeypatch):
    """Database + fake clock + fake receiver + fake DNS (everything public)."""
    clock, receiver = Clock(), Receiver()
    resolved: list[str] = []

    async def resolve(host, port):
        resolved.append(host)
        return [PUBLIC_IP]

    monkeypatch.setattr(worker, "clock", clock)
    monkeypatch.setattr(worker, "jitter", lambda: 0.5)          # factor 1.0
    monkeypatch.setattr(transport, "resolve", resolve)
    monkeypatch.setattr(transport, "transport", httpx.MockTransport(receiver))
    monkeypatch.setenv("PV_PUBLIC_BASE_URL", "https://api.crag.test")
    pg.run(ex("DELETE FROM pv_webhook_outbox"))
    pg.clock, pg.receiver, pg.resolved = clock, receiver, resolved
    return pg


async def q(sql, *args):
    from db import database as db
    return await db.fetch_all(sql, *args)


async def q1(sql, *args):
    from db import database as db
    return await db.fetch_one(sql, *args)


async def ex(sql, *args):
    from db import database as db
    return await db.execute(sql, *args)


async def mk_customer() -> int:
    row = await q1(
        "INSERT INTO customers (name, account_type, status, webhook_signing_secret) "
        "VALUES ($1, 'api', 'active', $2) RETURNING id",
        f"PV delivery {next(_seq)}", "first-secret-" + uuid.uuid4().hex)
    return row["id"]


def mk_call(customer_id: int, **over) -> dict:
    call = {
        "call_sid": "CA" + uuid.uuid4().hex, "customer_id": customer_id,
        "parent_call_sid": None, "direction": "outbound-api",
        "from_number": "+16175550100", "to_number": "+16175550199", "status": "ringing",
        "status_callback": "https://hooks.customer.test/status?tenant=a&x=1",
        "status_callback_events": ["initiated", "ringing", "answered", "completed"],
        "duration_seconds": None, "billed_seconds": None, "hangup_cause": None,
        "sip_code": None,
    }
    call.update(over)
    return call


async def enqueue(call: dict, event: str) -> None:
    from db import database as db
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await delivery.enqueue_status_callback(conn, call, event)


async def rows(call_sid: str) -> list:
    return await q("SELECT * FROM pv_webhook_outbox WHERE call_sid = $1 ORDER BY seq", call_sid)


def form(request: httpx.Request) -> dict:
    return dict(parse_qsl(request.content.decode(), keep_blank_values=True))


# ===========================================================================
# Signing secrets
# ===========================================================================

def test_secret_lifecycle_two_active_retire_never_the_last(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            first = await signing.list_secrets(conn, customer)
            assert len(first) == 1 and first[0]["retired_at"] is None
            original = (await signing.active_secrets(conn, customer))[0]
            assert original.startswith("first-secret-")          # copied from the old column
            assert first[0]["last4"] == original[-4:]

            created = await signing.create_secret(conn, customer)
            assert len(created["secret"]) == 64 and created["last4"] == created["secret"][-4:]
            # both are active, newest first: the overlap a rotation needs
            assert await signing.active_secrets(conn, customer) == [created["secret"], original]

            with pytest.raises(signing.SecretRuleError) as too_many:
                await signing.create_secret(conn, customer)
            assert too_many.value.code == "too_many_secrets"

            retired = await signing.retire_secret(conn, customer, first[0]["id"])
            assert retired["retired_at"] is not None
            assert await signing.active_secrets(conn, customer) == [created["secret"]]
            # retiring it again changes nothing
            again = await signing.retire_secret(conn, customer, first[0]["id"])
            assert again["retired_at"] == retired["retired_at"]

            with pytest.raises(signing.SecretRuleError) as last:
                await signing.retire_secret(conn, customer, created["id"])
            assert last.value.code == "last_secret"
            assert await signing.active_secrets(conn, customer) == [created["secret"]]

            # never returned after creation
            listed = await signing.list_secrets(conn, customer)
            assert len(listed) == 2
            for item in listed:
                assert set(item) == {"id", "created_at", "retired_at", "last4"}
                assert created["secret"] not in repr(item) and original not in repr(item)

            # another customer's secret cannot be retired, an unknown customer gets none
            other = await mk_customer()
            assert await signing.retire_secret(conn, other, created["id"]) is None
            assert await signing.create_secret(conn, 2_000_000_000) is None
    env.run(go())


def test_concurrent_creates_never_leave_three_active(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()

        async def one():
            async with pool.acquire() as conn:
                try:
                    await signing.create_secret(conn, customer)
                    return "created"
                except signing.SecretRuleError as exc:
                    return exc.code
        results = await asyncio.gather(*(one() for _ in range(4)))
        assert sorted(results) == ["created", "too_many_secrets", "too_many_secrets",
                                   "too_many_secrets"]
        row = await q1("SELECT count(*) AS n FROM pv_signing_secrets "
                       "WHERE customer_id = $1 AND retired_at IS NULL", customer)
        assert row["n"] == 2
    env.run(go())


def test_freeswitch_reads_the_view_and_nothing_else(env):
    async def go():
        import asyncpg
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            created = await signing.create_secret(conn, customer)
            original = (await signing.active_secrets(conn, customer))[1]
            third_party = await mk_customer()
            await signing.create_secret(conn, third_party)
            old = (await signing.list_secrets(conn, third_party))[1]
            await signing.retire_secret(conn, third_party, old["id"])

        fs = await asyncpg.connect(host=env.pg.sock, port=env.pg.port, user="freeswitch",
                                   database="postgres", statement_cache_size=0)
        try:
            view = await fs.fetch(
                "SELECT * FROM pv_fs_signing_secret WHERE customer_id = $1", customer)
            assert list(view[0].keys()) == ["customer_id", "secret", "created_at"]
            assert [r["secret"] for r in view] == [created["secret"], original]   # newest first
            # a retired secret is not in the view
            only = await fs.fetch(
                "SELECT secret FROM pv_fs_signing_secret WHERE customer_id = $1", third_party)
            assert len(only) == 1
            for table in ("pv_signing_secrets", "pv_webhook_outbox", "pv_webhook_deliveries"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await fs.fetch(f"SELECT * FROM {table} LIMIT 1")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await fs.execute("UPDATE pv_fs_signing_secret SET secret = 'x'")
            # the balance functions are callable by the engine
            assert await fs.fetchval("SELECT pv_max_inbound_seconds($1)", customer) == 0
            assert isinstance(
                await fs.fetchval("SELECT pv_max_call_seconds($1, '+16175550199')", customer), int)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await fs.fetchval("SELECT pv_rate_call('x', NOW())")
        finally:
            await fs.close()
    env.run(go())


def test_script_50_rerun_keeps_secrets_as_they_are(env):
    """Re-applying the script neither duplicates a secret nor brings a
    retired or replaced one back."""
    async def setup():
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            created = await signing.create_secret(conn, customer)
            first = (await signing.list_secrets(conn, customer))[1]
            await signing.retire_secret(conn, customer, first["id"])
        return customer, created["secret"]
    customer, current = env.run(setup())
    script = pg_harness.INIT_DIR / "50_pv_delivery.sql"
    env.pg.apply_init_file(script)
    env.pg.apply_init_file(script)

    async def check():
        from db import database as db
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            assert await signing.active_secrets(conn, customer) == [current]
            assert len(await signing.list_secrets(conn, customer)) == 2
    env.run(check())


# ===========================================================================
# Queueing
# ===========================================================================

def test_enqueue_is_a_noop_unless_the_call_wants_the_event(env):
    async def go():
        customer = await mk_customer()
        silent = mk_call(customer, status_callback=None)
        await enqueue(silent, "completed")
        only_completed = mk_call(customer, status_callback_events=["completed"])
        await enqueue(only_completed, "ringing")
        assert await rows(silent["call_sid"]) == []
        assert await rows(only_completed["call_sid"]) == []
        await enqueue(only_completed, "completed")
        assert len(await rows(only_completed["call_sid"])) == 1
        with pytest.raises(ValueError):
            await enqueue(only_completed, "paused")
    env.run(go())


def test_status_callback_parameters(env):
    async def go():
        customer = await mk_customer()
        account_sid = (await q1("SELECT account_sid FROM customers WHERE id = $1", customer))[0]
        parent = "CA" + uuid.uuid4().hex
        call = mk_call(customer, direction="outbound-dial", parent_call_sid=parent)
        await enqueue(call, "ringing")
        call.update(status="completed", duration_seconds=61, billed_seconds=66,
                    hangup_cause="NORMAL_CLEARING", sip_code=200)
        await enqueue(call, "completed")
        await worker.drain()
        await worker.drain()
        ringing, completed = [form(r) for r in env.receiver.requests]
        assert ringing == {
            "CallSid": call["call_sid"], "AccountSid": account_sid,
            "From": "+16175550100", "To": "+16175550199", "CallStatus": "ringing",
            "Direction": "outbound-dial", "ApiVersion": "v2",
            "Timestamp": "2026-12-09T12:00:00.000Z", "ParentCallSid": parent,
            "SequenceNumber": "0",
        }
        assert completed["SequenceNumber"] == "1" and completed["CallStatus"] == "completed"
        assert completed["CallDuration"] == "61"
        assert completed["Duration"] == "2"                 # billed minutes, rounded up
        assert completed["HangupCause"] == "NORMAL_CLEARING"
        assert completed["SipResponseCode"] == "200"
        # a top-level call has no ParentCallSid; an unanswered one bills nothing
        plain = mk_call(customer, status="no-answer", duration_seconds=0)
        await enqueue(plain, "completed")
        await worker.drain()
        sent = form(env.receiver.requests[-1])
        assert "ParentCallSid" not in sent
        assert sent["Duration"] == "0" and sent["SipResponseCode"] == ""
    env.run(go())


def test_recording_callback_names_a_platform_url_never_a_path(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        call = mk_call(customer, status="completed", status_callback_events=["completed"])
        recording_uuid = str(uuid.uuid4())
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await delivery.enqueue_recording_callback(conn, call, {
                    "recording_uuid": recording_uuid, "duration_ms": 12_300, "channels": 2,
                    "spool_path": "/dev/shm/pv/rec.wav", "object_key": "customers/1/x.wav"})
        await worker.drain()
        sent = form(env.receiver.requests[0])
        sid = "RE" + recording_uuid.replace("-", "")
        assert sent["RecordingSid"] == sid
        assert sent["RecordingUrl"] == f"https://api.crag.test/v2/recordings/{sid}"
        assert sent["RecordingDuration"] == "13" and sent["RecordingChannels"] == "2"
        body = env.receiver.requests[0].content.decode()
        assert "shm" not in body and "x.wav" not in body
        row = (await rows(call["call_sid"]))[0]
        assert row["kind"] == "recording" and row["event"] == "recording"
    env.run(go())


# ===========================================================================
# Sending: signatures, ordering, retries, claims, restart
# ===========================================================================

def test_delivery_is_signed_with_every_active_secret(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            await signing.create_secret(conn, customer)
            secrets = await signing.active_secrets(conn, customer)
        call = mk_call(customer)
        await enqueue(call, "ringing")
        env.clock.advance(seconds=42)
        assert await worker.drain() == 1
        request = env.receiver.requests[0]
        row = (await rows(call["call_sid"]))[0]
        assert request.method == "POST"
        assert request.headers["content-type"] == "application/x-www-form-urlencoded"
        assert request.headers["x-crag-event-id"] == str(row["id"])
        assert request.headers["x-crag-call-sid"] == call["call_sid"]
        t = int(env.clock.now.timestamp())
        expected = f"t={t}," + ",".join(
            "v1=" + hmac.new(s.encode(), f"{t}.".encode() + request.content,
                             hashlib.sha256).hexdigest() for s in secrets)
        assert request.headers["x-crag-signature"] == expected
        assert request.headers["x-revup-signature"] == compute_signature(
            secrets[0], call["status_callback"], form(request))
        assert row["status"] == "delivered" and row["delivered_at"] == env.clock.now
    env.run(go())


def test_get_callbacks_carry_the_parameters_in_the_signed_url(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        call = mk_call(customer, status_callback_method="GET")
        await enqueue(call, "ringing")
        await worker.drain()
        request = env.receiver.requests[0]
        assert request.method == "GET" and request.content == b""
        row = (await rows(call["call_sid"]))[0]
        sent_url = call["status_callback"] + "&" + row["body"]
        assert urlsplit(str(request.url)).query == urlsplit(sent_url).query
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            secret = (await signing.active_secrets(conn, customer))[0]
        t = int(env.clock.now.timestamp())
        digest = hmac.new(secret.encode(), f"{t}.{sent_url}".encode(), hashlib.sha256).hexdigest()
        assert request.headers["x-crag-signature"] == f"t={t},v1={digest}"
        assert request.headers["x-revup-signature"] == compute_signature(secret, sent_url, {})
    env.run(go())


def test_a_customer_without_a_secret_gets_unsigned_callbacks(env):
    async def go():
        customer = await mk_customer()
        await ex("DELETE FROM pv_signing_secrets WHERE customer_id = $1", customer)
        await enqueue(mk_call(customer), "ringing")
        await worker.drain()
        headers = env.receiver.requests[0].headers
        assert "x-crag-signature" not in headers and "x-revup-signature" not in headers
        assert "x-crag-event-id" in headers
    env.run(go())


def test_callbacks_of_one_call_are_sent_in_order(env):
    """A later event is not sent before an earlier one has succeeded or has
    failed for good; other calls are not held up."""
    async def go():
        customer = await mk_customer()
        slow, other = mk_call(customer), mk_call(customer)
        for event in ("initiated", "ringing", "answered"):
            await enqueue(slow, event)
        await enqueue(other, "ringing")
        down = {slow["call_sid"]}
        env.receiver.answer = lambda r: httpx.Response(
            503 if r.headers["x-crag-call-sid"] in down else 200)

        assert await worker.drain() == 2            # the head of each call, nothing more
        assert [form(r)["CallStatus"] for r in env.receiver.requests] == ["ringing", "ringing"]
        statuses = [r["status"] for r in await rows(slow["call_sid"])]
        assert statuses == ["pending", "pending", "pending"]
        assert (await rows(other["call_sid"]))[0]["status"] == "delivered"

        assert await worker.drain() == 0            # head is waiting for its retry; rest wait
        env.clock.advance(seconds=31)
        down.clear()
        # one pass sends one event of the call; each next pass the next one
        sent = []
        for _ in range(3):
            before = len(env.receiver.requests)
            await worker.drain()
            sent += [form(r)["SequenceNumber"] for r in env.receiver.requests[before:]]
        assert sent == ["0", "1", "2"]
        assert [r["status"] for r in await rows(slow["call_sid"])] == ["delivered"] * 3
    env.run(go())


def test_a_finally_failed_callback_releases_the_next_one(env):
    async def go():
        customer = await mk_customer()
        call = mk_call(customer)
        await enqueue(call, "ringing")
        await enqueue(call, "answered")
        env.receiver.answer = lambda r: httpx.Response(
            500 if form(r)["SequenceNumber"] == "0" else 200)
        for _ in range(outbox.MAX_ATTEMPTS):
            await worker.drain()
            assert (await rows(call["call_sid"]))[1]["attempts"] == 0
            env.clock.advance(hours=16)
        first, second = await rows(call["call_sid"])
        assert first["status"] == "failed" and first["attempts"] == outbox.MAX_ATTEMPTS
        assert second["status"] == "pending"
        await worker.drain()
        assert (await rows(call["call_sid"]))[1]["status"] == "delivered"
    env.run(go())


def test_retries_follow_the_backoff_and_stop_after_eight_attempts(env):
    async def go():
        customer = await mk_customer()
        call = mk_call(customer)
        await enqueue(call, "ringing")
        env.receiver.answer = lambda r: httpx.Response(500, text="boom")
        waits = []
        for attempt in range(1, outbox.MAX_ATTEMPTS + 1):
            assert await worker.drain() == 1
            row = (await rows(call["call_sid"]))[0]
            assert row["attempts"] == attempt and row["last_status_code"] == 500
            assert row["last_error"] == "http_500"
            if attempt < outbox.MAX_ATTEMPTS:
                assert row["status"] == "pending"
                wait = (row["next_attempt_at"] - env.clock.now).total_seconds()
                waits.append(wait)
                # not a second early
                env.clock.advance(seconds=wait - 1)
                assert await worker.drain() == 0
                env.clock.advance(seconds=1)
        assert waits == list(outbox.BACKOFF_SECONDS)
        assert all(b > a for a, b in zip(waits, waits[1:]))          # grows every time
        assert 23 * 3600 <= sum(waits) <= 25 * 3600                    # about 24 hours
        row = (await rows(call["call_sid"]))[0]
        assert row["status"] == "failed" and row["finished_at"] is not None
        assert row["delivered_at"] is None
        env.clock.advance(days=3)
        assert await worker.drain() == 0                               # never again
        assert len(env.receiver.requests) == outbox.MAX_ATTEMPTS
    env.run(go())


def test_jitter_stays_within_ten_percent():
    for attempts, base in enumerate(outbox.BACKOFF_SECONDS, start=1):
        assert outbox.backoff_seconds(attempts, 0.0) == pytest.approx(base * 0.9)
        assert outbox.backoff_seconds(attempts, 0.999999) == pytest.approx(base * 1.1, rel=1e-5)
    assert outbox.backoff_seconds(99, 0.5) == outbox.BACKOFF_SECONDS[-1]


def test_only_2xx_is_delivered_and_a_redirect_is_not_followed(env):
    async def go():
        customer = await mk_customer()
        codes = {}
        for code in (200, 204, 301, 302, 400, 404, 500):
            call = mk_call(customer)
            codes[call["call_sid"]] = code
            await enqueue(call, "ringing")
        env.receiver.answer = lambda r: httpx.Response(
            codes[r.headers["x-crag-call-sid"]],
            headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        await worker.drain()
        assert len(env.receiver.requests) == len(codes)               # no second request
        for call_sid, code in codes.items():
            row = (await rows(call_sid))[0]
            assert row["status"] == ("delivered" if code < 300 else "pending"), code
            assert row["last_status_code"] == code
    env.run(go())


def test_concurrent_workers_never_send_a_callback_twice(env):
    async def go():
        customer = await mk_customer()
        calls = [mk_call(customer) for _ in range(40)]
        for call in calls:
            await enqueue(call, "ringing")
            await enqueue(call, "answered")

        # four workers, several passes each, all at once
        for _ in range(4):
            await asyncio.gather(*(worker.drain(limit=7) for _ in range(4)))
        while await worker.drain():
            pass
        ids = env.receiver.event_ids()
        assert len(ids) == 80 and len(set(ids)) == 80
        per_call: dict[str, list[str]] = {}
        for request in env.receiver.requests:
            per_call.setdefault(request.headers["x-crag-call-sid"], []).append(
                form(request)["SequenceNumber"])
        assert all(order == ["0", "1"] for order in per_call.values())
        left = await q1("SELECT count(*) AS n FROM pv_webhook_outbox WHERE status <> 'delivered'")
        assert left["n"] == 0
        log = await q1("SELECT count(*) AS n, count(DISTINCT outbox_id) AS d "
                       "FROM pv_webhook_deliveries")
        assert log["n"] == 80 and log["d"] == 80
    env.run(go())


def test_concurrent_claims_are_disjoint(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        for _ in range(30):
            await enqueue(mk_call(customer), "ringing")
        pool = await db.get_pool()

        async def claim():
            async with pool.acquire() as conn:
                return [r["id"] for r in await outbox.claim(conn, env.clock.now, 10)]
        batches = await asyncio.gather(*(claim() for _ in range(5)))
        claimed = [i for batch in batches for i in batch]
        assert len(claimed) == len(set(claimed)) == 30
    env.run(go())


def test_a_claim_lost_in_a_restart_is_sent_again_and_the_old_claim_is_void(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        call = mk_call(customer)
        await enqueue(call, "ringing")
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            lost = (await outbox.claim(conn, env.clock.now, 10))[0]     # the worker dies here
        assert (await rows(call["call_sid"]))[0]["status"] == "sending"

        env.clock.advance(seconds=outbox.STALE_SENDING_SECONDS - 1)
        assert await worker.drain() == 0                                 # still the dead worker's
        env.clock.advance(seconds=2)
        assert await worker.drain() == 1
        row = (await rows(call["call_sid"]))[0]
        assert row["status"] == "delivered" and row["attempts"] == 2
        assert len(env.receiver.requests) == 1

        # the dead worker wakes up and reports: it changes nothing
        async with pool.acquire() as conn:
            result = await outbox.finish(
                conn, lost, status_code=500, latency_ms=1, error="http_500",
                response_excerpt=None, final=False, now=env.clock.now, jitter_unit=0.5)
        assert result is None
        assert (await rows(call["call_sid"]))[0]["status"] == "delivered"
    env.run(go())


def test_pending_callbacks_survive_a_restart(env):
    """Nothing is held in memory: a worker that starts later sends what was
    queued before it existed."""
    async def go():
        customer = await mk_customer()
        call = mk_call(customer)
        await enqueue(call, "ringing")
        await worker.start()
        try:
            await worker.start()                       # starting twice keeps one loop
            for _ in range(100):
                if env.receiver.requests:
                    break
                await asyncio.sleep(0.02)
        finally:
            await worker.stop()
        assert len(env.receiver.requests) == 1
        assert (await rows(call["call_sid"]))[0]["status"] == "delivered"
        await delivery.stop()                          # stopping twice is harmless
    env.run(go())


# ===========================================================================
# SSRF
# ===========================================================================

@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254", "0.0.0.0",
    "100.64.0.1", "224.0.0.1", "255.255.255.255", "192.0.2.1", "::1", "fe80::1", "fc00::1",
    "::ffff:10.0.0.1", "::ffff:169.254.169.254", "64:ff9b::a00:1", "2002:a00:1::1",
    "2001:db8::1", "not-an-address",
])
def test_non_public_addresses_are_recognised(address):
    assert transport.is_public_address(address) is False


@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111",
                                     "::ffff:8.8.8.8"])
def test_public_addresses_are_recognised(address):
    assert transport.is_public_address(address) is True


def _refusal(url, answers=None, fail=False, monkeypatch=None):
    async def resolve(host, port):
        if fail:
            raise OSError("no such host")
        return answers or []
    monkeypatch.setattr(transport, "resolve", resolve)

    async def go():
        try:
            await transport.checked_address(url)
        except transport.Refused as refused:
            return refused
        return None
    return asyncio.run(go())


@pytest.mark.parametrize("url,answers,reason", [
    ("http://127.0.0.1/hook", None, "address_not_public"),
    ("http://169.254.169.254/latest/meta-data/", None, "address_not_public"),
    ("https://[::1]:8443/hook", None, "address_not_public"),
    ("https://10.0.0.8/hook", None, "address_not_public"),
    ("https://internal.customer.test/hook", ["10.142.0.103"], "address_not_public"),
    ("https://rebind.customer.test/hook", ["93.184.216.34", "127.0.0.1"], "address_not_public"),
    ("https://metadata.google.internal/", ["169.254.169.254"], "address_not_public"),
    ("ftp://hooks.customer.test/x", ["93.184.216.34"], "scheme_not_allowed"),
    ("file:///etc/passwd", None, "scheme_not_allowed"),
    ("https://user:pw@hooks.customer.test/x", ["93.184.216.34"], "credentials_in_url"),
    ("https:///nohost", None, "invalid_url"),
    ("https://hooks.customer.test:99999/x", ["93.184.216.34"], "invalid_url"),
])
def test_urls_that_are_refused(url, answers, reason, monkeypatch):
    refused = _refusal(url, answers, monkeypatch=monkeypatch)
    assert refused is not None and refused.reason == reason and refused.final is True


def test_a_name_that_does_not_resolve_is_refused_but_may_be_retried(monkeypatch):
    refused = _refusal("https://gone.customer.test/x", fail=True, monkeypatch=monkeypatch)
    assert refused.reason == "host_not_resolved" and refused.final is False
    refused = _refusal("https://empty.customer.test/x", answers=[], monkeypatch=monkeypatch)
    assert refused.reason == "host_not_resolved" and refused.final is False


def test_the_request_goes_to_the_address_that_was_checked(env):
    """One resolution; the connection target is that address, while Host and
    the TLS server name stay the customer's host (so the certificate is
    checked against it)."""
    async def go():
        customer = await mk_customer()
        await enqueue(mk_call(customer, status_callback="https://hooks.customer.test:8443/cb?a=1"),
                      "ringing")
        await enqueue(mk_call(customer, status_callback="http://plain.customer.test/cb"), "ringing")
        await worker.drain()
        assert sorted(env.resolved) == ["hooks.customer.test", "plain.customer.test"]
        by_host = {r.headers["host"]: r for r in env.receiver.requests}
        tls = by_host["hooks.customer.test:8443"]
        assert str(tls.url) == f"https://{PUBLIC_IP}:8443/cb?a=1"
        assert tls.extensions["sni_hostname"] == "hooks.customer.test"
        plain = by_host["plain.customer.test"]
        assert plain.url.host == PUBLIC_IP and plain.url.path == "/cb"
    env.run(go())


def test_a_callback_to_a_private_address_is_never_sent(env, monkeypatch):
    async def go():
        customer = await mk_customer()
        literal = mk_call(customer, status_callback="http://169.254.169.254/latest/meta-data/")
        named = mk_call(customer, status_callback="https://intranet.customer.test/x")
        gone = mk_call(customer, status_callback="https://gone.customer.test/x")

        async def resolve(host, port):
            if host == "gone.customer.test":
                raise OSError("no such host")
            return ["192.168.10.2"]
        monkeypatch.setattr(transport, "resolve", resolve)
        for call in (literal, named, gone):
            await enqueue(call, "ringing")
        await worker.drain()
        assert env.receiver.requests == []
        for call in (literal, named):
            row = (await rows(call["call_sid"]))[0]
            assert row["status"] == "failed" and row["attempts"] == 1
            assert row["last_error"] == "address_not_public" and row["last_status_code"] is None
        row = (await rows(gone["call_sid"]))[0]
        assert row["status"] == "pending" and row["last_error"] == "host_not_resolved"
    env.run(go())


def test_a_slow_or_broken_server_is_an_attempt_not_a_crash(env, monkeypatch):
    async def go():
        customer = await mk_customer()
        slow, broken = mk_call(customer), mk_call(customer)
        await enqueue(slow, "ringing")
        await enqueue(broken, "ringing")
        monkeypatch.setattr(transport, "TIMEOUT_SECONDS", 0.05)

        async def handler(request):
            if request.headers["x-crag-call-sid"] == slow["call_sid"]:
                await asyncio.sleep(5)
            raise httpx.ConnectError(f"refused {request.headers['x-crag-signature']}")
        monkeypatch.setattr(transport, "transport", httpx.MockTransport(handler))
        await worker.drain()
        slow_row = (await rows(slow["call_sid"]))[0]
        broken_row = (await rows(broken["call_sid"]))[0]
        assert slow_row["status"] == "pending" and slow_row["last_error"] == "timeout"
        assert broken_row["status"] == "pending" and broken_row["last_error"] == "ConnectError"
        # the error text is the class name only: never the request or its signature
        assert "v1=" not in broken_row["last_error"]
    env.run(go())


# ===========================================================================
# The delivery log and replay
# ===========================================================================

def test_delivery_log_contents_and_truncation(env):
    async def go():
        from db import database as db
        customer = await mk_customer()
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            secret = (await signing.active_secrets(conn, customer))[0]
        call = mk_call(customer)
        await enqueue(call, "ringing")
        big = ("é" * 3000 + "\x00tail").encode()
        answers = iter([httpx.Response(502, content=big), httpx.Response(200, text="thanks")])
        env.receiver.answer = lambda r: next(answers)
        await worker.drain()
        env.clock.advance(seconds=31)
        await worker.drain()

        delivery_id = str((await rows(call["call_sid"]))[0]["id"])
        async with pool.acquire() as conn:
            listed = await outbox.list_deliveries(
                conn, customer, call_sid=call["call_sid"], status=None, kind=None,
                before_seq=None, limit=50)
            found = await outbox.get_delivery(conn, customer, delivery_id)
            assert await outbox.get_delivery(conn, await mk_customer(), delivery_id) is None
        summary = outbox.public(listed[0])
        assert set(summary) == {
            "id", "kind", "call_sid", "url", "event", "status", "attempts", "last_status_code",
            "last_latency_ms", "last_error", "created_at", "next_attempt_at", "delivered_at"}
        assert summary["status"] == "delivered" and summary["attempts"] == 2
        assert summary["kind"] == "status" and summary["event"] == "ringing"
        assert summary["url"] == call["status_callback"] and summary["last_status_code"] == 200
        assert summary["next_attempt_at"] is None and summary["delivered_at"] == env.clock.now

        assert found["request_body"] == env.receiver.requests[0].content.decode()
        assert found["last_response_body"] == "thanks" and found["method"] == "POST"
        assert [(a["attempt"], a["status_code"], a["error"]) for a in found["attempt_log"]] == [
            (1, 502, "http_502"), (2, 200, None)]

        logged = await q("SELECT response_body FROM pv_webhook_deliveries "
                         "WHERE outbox_id = $1::uuid ORDER BY attempt", delivery_id)
        first = logged[0]["response_body"]
        assert len(first.encode()) <= transport.RESPONSE_EXCERPT_BYTES + 3
        assert first.startswith("ééé") and "tail" not in first and "\x00" not in first
        # no secret and no signature anywhere in what is stored or shown
        stored = repr(found) + repr([dict(r) for r in await rows(call["call_sid"])])
        assert secret not in stored and "v1=" not in stored

        timeline = await q("SELECT event_id, type, detail FROM pv_call_events WHERE call_sid = $1",
                           call["call_sid"])
        assert len(timeline) == 1 and timeline[0]["type"] == "callback"
        assert timeline[0]["event_id"] == delivery_id
        assert '"status": "delivered"' in timeline[0]["detail"]
    env.run(go())


def test_replay_queues_the_same_payload_as_a_new_delivery(env):
    async def go():
        from db import database as db
        customer, stranger = await mk_customer(), await mk_customer()
        call = mk_call(customer)
        await enqueue(call, "ringing")
        await worker.drain()
        original = (await rows(call["call_sid"]))[0]
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            assert await outbox.replay(conn, stranger, str(original["id"]), env.clock.now) is None
            assert await outbox.replay(conn, customer, str(uuid.uuid4()), env.clock.now) is None
            env.clock.advance(minutes=5)
            again = await outbox.replay(conn, customer, str(original["id"]), env.clock.now)
        assert again["id"] != original["id"] and again["replay_of"] == original["id"]
        assert again["status"] == "pending" and again["attempts"] == 0
        await worker.drain()
        first, second = env.receiver.requests
        assert second.content == first.content                       # the same payload
        assert second.headers["x-crag-event-id"] == str(again["id"])
        assert second.headers["x-crag-signature"] != first.headers["x-crag-signature"]  # new t
        # a replay does not take a sequence number away from the call's next event
        await enqueue(call, "answered")
        await worker.drain()
        assert form(env.receiver.requests[-1])["SequenceNumber"] == "1"
    env.run(go())
