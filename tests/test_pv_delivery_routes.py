"""The delivery-and-money routes of the public ``/v2`` API (contract K6,
``pv/routes_b.py``) through the real application and a REAL database:
signing secrets, webhook deliveries, recordings, usage, and the reworked
admin webhook-secret routes.

The request rate limit needs Redis; it is replaced here (the limiter has its
own tests). Customers' servers are a fake transport.

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_pv_delivery_routes.py -q
"""
import datetime as dt
import itertools
import uuid
from decimal import Decimal as D

import httpx
import pytest

import api_harness as h
from api_harness import INGEST_SECRET, admin_headers, bearer

_seq = itertools.count(1)
FS = {"X-Ingest-Secret": INGEST_SECRET}
AUDIO = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64


@pytest.fixture()
def v2(pg, monkeypatch):
    from pv import limits
    from pv.delivery import transport

    async def unlimited(identity):
        return 600, 599

    async def resolve(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(limits, "check_request_rate", unlimited)
    monkeypatch.setattr(transport, "resolve", resolve)
    monkeypatch.setattr(transport, "transport",
                        httpx.MockTransport(lambda request: httpx.Response(200, text="ok")))
    monkeypatch.setenv("PV_PUBLIC_BASE_URL", "https://api.crag.test")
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


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


async def mk_customer(account_type="api") -> int:
    return (await q1(
        "INSERT INTO customers (name, account_type, status, balance) "
        "VALUES ($1, $2, 'active', 10) RETURNING id",
        f"PV routes {next(_seq)}", account_type))["id"]


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    return (await q1("INSERT INTO users (email, password_hash, customer_id, role, name) "
                     "VALUES ($1, 'x', $2, $3, $4) RETURNING id",
                     f"pvroutes{n}@test.example", customer_id, role, f"PV Routes {n}"))["id"]


async def session(customer_id, role="user") -> dict:
    return bearer(await mk_user(customer_id, role), role, customer_id)


async def api_key(customer_id, *scopes) -> dict:
    from pv import keys
    _, full_key = await keys.create_key(customer_id, "test key", list(scopes), None, None)
    return {"Authorization": f"Bearer {full_key}"}


async def mk_call(customer_id, **over) -> dict:
    row = {"call_sid": "CA" + uuid.uuid4().hex, "direction": "outbound-api",
           "status": "completed", "status_callback": "https://hooks.customer.test/status",
           "from_number": "+16175550100", "to_number": "+16175550199"}
    row.update(over)
    await ex(
        "INSERT INTO pv_calls (call_sid, customer_id, direction, from_number, to_number, status, "
        "status_callback, status_callback_events, price, price_unit, billed_seconds, rated_at, "
        "created_at) VALUES ($1, $2, $3, $4, $5, $6, $7, '{initiated,ringing,answered,completed}', "
        "$8, 'USD', $9, NOW(), COALESCE($10, NOW()))",
        row["call_sid"], customer_id, row["direction"], row["from_number"], row["to_number"],
        row["status"], row["status_callback"], row.get("price"), row.get("billed_seconds"),
        row.get("created_at"))
    return {**row, "customer_id": customer_id, "parent_call_sid": None,
            "status_callback_events": ["initiated", "ringing", "answered", "completed"],
            "duration_seconds": 0, "hangup_cause": None, "sip_code": None}


async def enqueue(call_row, event) -> None:
    from db import database as db
    from pv import delivery
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await delivery.enqueue_status_callback(conn, call_row, event)


def error_code(response) -> str:
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {
        "code", "message", "request_id", "doc_url"}
    assert response.headers["x-request-id"] == body["error"]["request_id"]
    return body["error"]["code"]


# ===========================================================================
# Signing secrets
# ===========================================================================

def test_signing_secret_routes(v2):
    async def go():
        customer, other = await mk_customer(), await mk_customer()
        me, them = await session(customer), await session(other)

        listed = await call("GET", "/v2/signing-secrets", headers=me)
        assert listed.status_code == 200, listed.text
        first = listed.json()["data"]
        assert len(first) == 1 and listed.json()["next_cursor"] is None
        assert set(first[0]) == {"id", "created_at", "retired_at", "last4"}
        assert first[0]["retired_at"] is None and first[0]["created_at"].endswith("Z")

        created = await call("POST", "/v2/signing-secrets", headers=me)
        assert created.status_code == 201, created.text
        new = created.json()
        assert set(new) == {"id", "created_at", "retired_at", "last4", "secret"}
        secret = new["secret"]
        assert len(secret) == 64 and new["last4"] == secret[-4:]

        # shown once: no later response carries it
        listed = await call("GET", "/v2/signing-secrets", headers=me)
        assert [s["id"] for s in listed.json()["data"]] == [new["id"], first[0]["id"]]
        assert secret not in listed.text
        assert all(set(s) == {"id", "created_at", "retired_at", "last4"}
                   for s in listed.json()["data"])

        third = await call("POST", "/v2/signing-secrets", headers=me)
        assert third.status_code == 409 and error_code(third) == "too_many_secrets"

        # another customer cannot see or retire it
        theirs = (await call("GET", "/v2/signing-secrets", headers=them)).json()["data"]
        assert new["id"] not in [s["id"] for s in theirs]
        foreign = await call("DELETE", f"/v2/signing-secrets/{new['id']}", headers=them)
        assert foreign.status_code == 404 and error_code(foreign) == "secret_not_found"

        retired = await call("DELETE", f"/v2/signing-secrets/{first[0]['id']}", headers=me)
        assert retired.status_code == 200 and retired.json()["retired_at"] is not None
        assert "secret" not in retired.json() and secret not in retired.text
        last = await call("DELETE", f"/v2/signing-secrets/{new['id']}", headers=me)
        assert last.status_code == 409 and error_code(last) == "last_secret"
        missing = await call("DELETE", "/v2/signing-secrets/999999999", headers=me)
        assert missing.status_code == 404
    v2.run(go())


def test_signing_secrets_are_for_a_signed_in_user_only(v2):
    async def go():
        customer = await mk_customer()
        key = await api_key(customer)                    # every scope
        for method, path in (("GET", "/v2/signing-secrets"), ("POST", "/v2/signing-secrets"),
                             ("DELETE", "/v2/signing-secrets/1")):
            r = await call(method, path, headers=key)
            assert r.status_code == 403 and error_code(r) == "session_required", (method, path)
        anonymous = await call("GET", "/v2/signing-secrets")
        assert anonymous.status_code == 401 and error_code(anonymous) == "unauthorized"
        readonly = await call("POST", "/v2/signing-secrets",
                              headers=await session(customer, "readonly"))
        assert readonly.status_code == 403 and error_code(readonly) == "read_only"
        # a customer without the product
        rcf = await mk_customer("rcf")
        gated = await call("GET", "/v2/signing-secrets", headers=await session(rcf))
        assert gated.status_code == 403 and error_code(gated) == "product_not_enabled"
        # an administrator names the customer
        admin = await call("GET", f"/v2/signing-secrets?customer_id={customer}",
                           headers=admin_headers())
        assert admin.status_code == 200 and len(admin.json()["data"]) == 1
    v2.run(go())


def test_admin_webhook_secret_routes_no_longer_return_stored_secrets(v2):
    async def go():
        customer = await mk_customer()
        stored = (await q1("SELECT secret FROM pv_signing_secrets WHERE customer_id = $1",
                           customer))["secret"]
        shown = await call("GET", f"/v1/customers/{customer}/webhook-secret",
                           headers=admin_headers())
        assert shown.status_code == 200 and stored not in shown.text
        assert [set(s) for s in shown.json()["signing_secrets"]] == [
            {"id", "created_at", "retired_at", "last4"}]
        assert shown.json()["signature_headers"] == ["X-Crag-Signature", "X-Revup-Signature"]

        rotated = await call("POST", f"/v1/customers/{customer}/webhook-secret/rotate",
                             headers=admin_headers())
        assert rotated.status_code == 200
        new = rotated.json()["webhook_signing_secret"]
        assert len(new) == 64 and new != stored and "secret" not in rotated.json()["signing_secret"]
        # the old secret still signs: no hard cut-over
        active = await q("SELECT secret FROM pv_fs_signing_secret WHERE customer_id = $1", customer)
        assert [r["secret"] for r in active] == [new, stored]
        again = await call("POST", f"/v1/customers/{customer}/webhook-secret/rotate",
                           headers=admin_headers())
        assert again.status_code == 409 and again.json()["detail"]["code"] == "too_many_secrets"

        tenant = await session(customer)
        for method, path in (("GET", "webhook-secret"), ("POST", "webhook-secret/rotate")):
            r = await call(method, f"/v1/customers/{customer}/{path}", headers=tenant)
            assert r.status_code == 403
        assert (await call("GET", "/v1/customers/999999999/webhook-secret",
                           headers=admin_headers())).status_code == 404
        assert (await call("POST", "/v1/customers/999999999/webhook-secret/rotate",
                           headers=admin_headers())).status_code == 404
    v2.run(go())


# ===========================================================================
# Webhook deliveries
# ===========================================================================

def test_delivery_routes_list_detail_replay(v2):
    async def go():
        from pv.delivery import worker
        await ex("DELETE FROM pv_webhook_outbox")
        customer, other = await mk_customer(), await mk_customer()
        me = await session(customer)
        first, second = await mk_call(customer), await mk_call(customer)
        foreign = await mk_call(other)
        for event in ("initiated", "ringing", "completed"):
            await enqueue(first, event)
        await enqueue(second, "completed")
        await enqueue(foreign, "completed")
        await worker.drain()                              # the head of each call

        listed = await call("GET", "/v2/webhooks/deliveries", headers=me)
        assert listed.status_code == 200, listed.text
        data = listed.json()["data"]
        assert len(data) == 4 and listed.json()["next_cursor"] is None
        assert {d["call_sid"] for d in data} == {first["call_sid"], second["call_sid"]}
        assert set(data[0]) == {
            "id", "kind", "call_sid", "url", "event", "status", "attempts", "last_status_code",
            "last_latency_ms", "last_error", "created_at", "next_attempt_at", "delivered_at"}
        assert [d["event"] for d in data if d["call_sid"] == first["call_sid"]] == [
            "completed", "ringing", "initiated"]          # newest first

        async def ids(query):
            r = await call("GET", f"/v2/webhooks/deliveries?{query}", headers=me)
            assert r.status_code == 200, r.text
            return [d["id"] for d in r.json()["data"]]
        assert len(await ids(f"call_sid={first['call_sid']}")) == 3
        assert len(await ids("status=delivered")) == 2 and len(await ids("status=pending")) == 2
        assert await ids("status=failed") == [] and await ids("kind=recording") == []
        assert len(await ids("kind=status")) == 4
        assert await ids(f"call_sid={foreign['call_sid']}") == []
        assert await ids("call_sid=nonsense") == []
        bad = await call("GET", "/v2/webhooks/deliveries?status=sending", headers=me)
        assert bad.status_code == 422 and error_code(bad) == "invalid_request"

        # cursor paging walks every row once
        seen, cursor = [], None
        while True:
            page = (await call("GET", "/v2/webhooks/deliveries?limit=3"
                               + (f"&cursor={cursor}" if cursor else ""), headers=me)).json()
            seen += [d["id"] for d in page["data"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert seen == [d["id"] for d in data]
        junk = await call("GET", "/v2/webhooks/deliveries?cursor=xxx", headers=me)
        assert junk.status_code == 400 and error_code(junk) == "invalid_cursor"

        delivered = next(d for d in data if d["status"] == "delivered"
                         and d["call_sid"] == first["call_sid"])
        detail = await call("GET", f"/v2/webhooks/deliveries/{delivered['id']}", headers=me)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["request_body"].startswith("CallSid=" + first["call_sid"])
        assert "SequenceNumber=0" in body["request_body"] and body["method"] == "POST"
        assert body["last_response_body"] == "ok" and body["replay_of"] is None
        assert [a["status_code"] for a in body["attempt_log"]] == [200]
        assert body["delivered_at"].endswith("Z") and body["next_attempt_at"] is None

        # another customer's delivery, an unknown id, a malformed id: all 404
        them = await session(other)
        for path, who in ((f"/v2/webhooks/deliveries/{delivered['id']}", them),
                          (f"/v2/webhooks/deliveries/{uuid.uuid4()}", me),
                          ("/v2/webhooks/deliveries/not-a-uuid", me)):
            r = await call("GET", path, headers=who)
            assert r.status_code == 404 and error_code(r) == "delivery_not_found"
        r = await call("POST", f"/v2/webhooks/deliveries/{delivered['id']}/replay", headers=them)
        assert r.status_code == 404

        replayed = await call("POST", f"/v2/webhooks/deliveries/{delivered['id']}/replay",
                              headers=me)
        assert replayed.status_code == 201, replayed.text
        new = replayed.json()
        assert new["id"] != delivered["id"] and new["status"] == "pending" and new["attempts"] == 0
        again = (await call("GET", f"/v2/webhooks/deliveries/{new['id']}", headers=me)).json()
        assert again["replay_of"] == delivered["id"]
        assert again["request_body"] == body["request_body"]
    v2.run(go())


def test_delivery_routes_need_their_scopes(v2):
    async def go():
        customer = await mk_customer()
        row = await mk_call(customer)
        await enqueue(row, "completed")
        delivery_id = str((await q1("SELECT id FROM pv_webhook_outbox WHERE call_sid = $1",
                                    row["call_sid"]))["id"])
        reader = await api_key(customer, "webhooks:read")
        writer = await api_key(customer, "webhooks:write")
        unrelated = await api_key(customer, "calls:read")
        everything = await api_key(customer)

        assert (await call("GET", "/v2/webhooks/deliveries", headers=reader)).status_code == 200
        assert (await call("GET", f"/v2/webhooks/deliveries/{delivery_id}",
                           headers=reader)).status_code == 200
        for headers in (unrelated, writer):
            r = await call("GET", "/v2/webhooks/deliveries", headers=headers)
            assert r.status_code == 403 and error_code(r) == "insufficient_scope"
        r = await call("POST", f"/v2/webhooks/deliveries/{delivery_id}/replay", headers=reader)
        assert r.status_code == 403 and error_code(r) == "insufficient_scope"
        assert (await call("POST", f"/v2/webhooks/deliveries/{delivery_id}/replay",
                           headers=writer)).status_code == 201
        assert (await call("POST", f"/v2/webhooks/deliveries/{delivery_id}/replay",
                           headers=everything)).status_code == 201
        for path in ("/v2/usage", "/v2/recordings"):
            r = await call("GET", path, headers=reader)
            assert r.status_code == 403 and error_code(r) == "insufficient_scope"
    v2.run(go())


# ===========================================================================
# Recordings
# ===========================================================================

async def mk_recording(customer_id, call_sid, *, stored=True) -> tuple[int, str]:
    recording_uuid = str(uuid.uuid4())
    call_uuid = str(uuid.UUID(call_sid[2:]))
    row = await q1(
        "INSERT INTO recordings (customer_id, call_uuid, recording_uuid, object_key, bucket, "
        "duration_ms, kind) VALUES ($1, $2, $3, $4, $5, 12300, 'programmable') RETURNING id",
        customer_id, call_uuid, recording_uuid,
        "customers/x/secret-key.wav" if stored else None,
        "voip-recordings" if stored else None)
    return row["id"], "RE" + recording_uuid.replace("-", "")


def test_an_api_customer_reaches_their_recordings_and_nobody_elses(v2, monkeypatch):
    from services import storage
    deleted = []
    monkeypatch.setattr(storage, "get_bytes", lambda bucket, key: AUDIO)
    monkeypatch.setattr(storage, "delete", lambda bucket, key: deleted.append(key))

    async def go():
        customer, other = await mk_customer("api"), await mk_customer("api")   # no UCaaS
        me, them = await session(customer), await session(other)
        mine, theirs = await mk_call(customer), await mk_call(other)
        row_id, sid = await mk_recording(customer, mine["call_sid"])
        _, second = await mk_recording(customer, mine["call_sid"], stored=False)
        _, foreign = await mk_recording(other, theirs["call_sid"])
        # a recording that is not of a Programmable Voice call (a UCaaS call recording)
        await ex("INSERT INTO recordings (customer_id, call_uuid, recording_uuid, object_key) "
                 "VALUES ($1, $2, $3, 'k')", customer, str(uuid.uuid4()), str(uuid.uuid4()))

        listed = await call("GET", "/v2/recordings", headers=me)
        assert listed.status_code == 200, listed.text
        data = listed.json()["data"]
        assert [r["id"] for r in data] == [second, sid]
        assert data[1] == {"id": sid, "call_sid": mine["call_sid"], "status": "available",
                           "duration_seconds": 13, "created_at": data[1]["created_at"]}
        assert data[0]["status"] == "unavailable"
        # nothing internal: no storage key, bucket, numeric id or key material
        assert "secret-key" not in listed.text and "voip-recordings" not in listed.text
        by_call = await call("GET", f"/v2/recordings?call_sid={mine['call_sid']}&limit=1",
                             headers=me)
        assert len(by_call.json()["data"]) == 1 and by_call.json()["next_cursor"]
        assert (await call("GET", f"/v2/recordings?call_sid={theirs['call_sid']}",
                           headers=me)).json()["data"] == []

        one = await call("GET", f"/v2/recordings/{sid}", headers=me)
        assert one.status_code == 200 and one.json()["id"] == sid

        # across customers: 404 on every route, and nothing in the list
        for method, path in (("GET", f"/v2/recordings/{foreign}"),
                             ("POST", f"/v2/recordings/{foreign}/media-link"),
                             ("DELETE", f"/v2/recordings/{foreign}"),
                             ("GET", "/v2/recordings/RE" + "0" * 32),
                             ("GET", "/v2/recordings/12")):
            r = await call(method, path, headers=me)
            assert r.status_code == 404 and error_code(r) == "recording_not_found", path
        assert foreign not in (await call("GET", "/v2/recordings", headers=me)).text
        assert sid not in (await call("GET", "/v2/recordings", headers=them)).text

        # the media link works without credentials, for this recording, for a short time
        link = await call("POST", f"/v2/recordings/{sid}/media-link", headers=me)
        assert link.status_code == 200, link.text
        url = link.json()["url"]
        assert link.json()["expires_in"] == 120
        assert url.startswith(f"https://api.crag.test/v1/recordings/{row_id}/stream?t=")
        audio = await call("GET", url.removeprefix("https://api.crag.test"))
        assert audio.status_code == 200 and audio.content == AUDIO
        no_audio = await call("POST", f"/v2/recordings/{second}/media-link", headers=me)
        assert no_audio.status_code == 409 and error_code(no_audio) == "recording_unavailable"

        # an API key with the scope reads; only a signed-in user deletes
        key = await api_key(customer, "recordings:read")
        assert (await call("GET", f"/v2/recordings/{sid}", headers=key)).status_code == 200
        assert (await call("POST", f"/v2/recordings/{sid}/media-link",
                           headers=key)).status_code == 200
        refused = await call("DELETE", f"/v2/recordings/{sid}", headers=key)
        assert refused.status_code == 403 and error_code(refused) == "session_required"
        assert deleted == []

        gone = await call("DELETE", f"/v2/recordings/{sid}", headers=me)
        assert gone.status_code == 200 and gone.json()["status"] == "deleted"
        assert deleted == ["customers/x/secret-key.wav"]
        assert (await call("POST", f"/v2/recordings/{sid}/media-link",
                           headers=me)).status_code == 409
        audit = await q1("SELECT action FROM admin_audit_log WHERE target_type = 'recording' "
                         "AND target_id = $1", str(row_id))
        assert audit["action"] == "recording_crypto_erase"
    v2.run(go())


def test_recording_ingest_queues_the_recording_callback_once(v2, monkeypatch):
    from services import storage
    monkeypatch.setattr(storage, "put_bytes", lambda *a, **k: None, raising=False)

    async def go():
        from urllib.parse import parse_qsl
        customer = await mk_customer()
        row = await mk_call(customer)
        silent = await mk_call(customer, status_callback=None)
        call_uuid = str(uuid.UUID(row["call_sid"][2:]))
        recording_uuid = str(uuid.uuid4())
        body = {"recording_uuid": recording_uuid, "customer_id": customer,
                "spool_path": "/dev/shm/pv/never-read.wav", "call_uuid": call_uuid,
                "duration_ms": 4200, "kind": "programmable", "channels": 2}
        for _ in range(2):                                   # FreeSWITCH notifies twice
            r = await call("POST", "/v1/recordings/ingest", json=body, headers=FS)
            assert r.status_code == 200 and r.json()["status"] == "ok", r.text
        queued = await q("SELECT * FROM pv_webhook_outbox WHERE call_sid = $1", row["call_sid"])
        assert len(queued) == 1 and queued[0]["kind"] == "recording"
        sent = dict(parse_qsl(queued[0]["body"]))
        sid = "RE" + recording_uuid.replace("-", "")
        assert sent["RecordingSid"] == sid and sent["RecordingDuration"] == "5"
        assert sent["RecordingUrl"] == f"https://api.crag.test/v2/recordings/{sid}"
        assert sent["RecordingChannels"] == "2" and sent["CallSid"] == row["call_sid"]
        assert "shm" not in queued[0]["body"]
        # the URL in the callback is the recording's resource
        found = await call("GET", f"/v2/recordings/{sid}", headers=await session(customer))
        assert found.status_code == 200 and found.json()["call_sid"] == row["call_sid"]

        # no callback URL, another customer's call uuid, a call that is not ours: nothing queued
        other = await mk_customer()
        for cust, call_row in ((customer, silent), (other, row)):
            r = await call("POST", "/v1/recordings/ingest", headers=FS, json={
                **body, "recording_uuid": str(uuid.uuid4()), "customer_id": cust,
                "call_uuid": str(uuid.UUID(call_row["call_sid"][2:]))})
            assert r.json()["status"] == "ok"
        r = await call("POST", "/v1/recordings/ingest", headers=FS, json={
            **body, "recording_uuid": str(uuid.uuid4()), "call_uuid": "conference-room-7"})
        assert r.json()["status"] == "ok"
        assert len(await q("SELECT 1 FROM pv_webhook_outbox WHERE kind = 'recording' "
                           "AND customer_id = ANY($1::int[])", [customer, other])) == 1
    v2.run(go())


# ===========================================================================
# Usage
# ===========================================================================

def test_usage_route(v2):
    async def go():
        customer, other = await mk_customer(), await mk_customer()
        me = await session(customer)
        today = dt.datetime.now(dt.timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        yesterday = today - dt.timedelta(days=1)
        await mk_call(customer, price=D("0.0340"), billed_seconds=120, created_at=today)
        await mk_call(customer, price=D("0.0013"), billed_seconds=6, created_at=today)
        await mk_call(customer, price=D("0"), billed_seconds=0, created_at=yesterday)
        await mk_call(customer, created_at=yesterday)                    # not rated
        await mk_call(customer, price=D("9"), billed_seconds=999,
                      created_at=today - dt.timedelta(days=45))          # outside the default
        await mk_call(other, price=D("5"), billed_seconds=500, created_at=today)

        r = await call("GET", "/v2/usage", headers=me)
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body) == {"from", "to", "group_by", "currency", "data", "totals"}
        assert body["group_by"] == "day" and body["currency"] == "USD"
        assert body["to"] == today.date().isoformat()
        assert body["from"] == (today.date() - dt.timedelta(days=29)).isoformat()
        assert body["data"] == [
            {"date": yesterday.date().isoformat(), "calls": 2, "billed_seconds": 0,
             "amount": "0.0000"},
            {"date": today.date().isoformat(), "calls": 2, "billed_seconds": 126,
             "amount": "0.0353"},
        ]
        assert body["totals"] == {"calls": 4, "billed_seconds": 126, "amount": "0.0353"}

        day = today.date().isoformat()
        one = (await call("GET", f"/v2/usage?from={day}&to={day}&group_by=day", headers=me)).json()
        assert one["totals"] == {"calls": 2, "billed_seconds": 126, "amount": "0.0353"}
        wide = (await call("GET", f"/v2/usage?from={today.date() - dt.timedelta(days=60)}",
                           headers=me)).json()
        assert wide["totals"]["amount"] == "9.0353"

        for query in (f"from={day}&to={yesterday.date()}",
                      f"from={today.date() - dt.timedelta(days=400)}"):
            bad = await call("GET", f"/v2/usage?{query}", headers=me)
            assert bad.status_code == 422 and error_code(bad) == "invalid_range", query
        for query in ("group_by=hour", "from=yesterday"):
            bad = await call("GET", f"/v2/usage?{query}", headers=me)
            assert bad.status_code == 422 and error_code(bad) == "invalid_request", query

        key = await api_key(customer, "usage:read")
        assert (await call("GET", "/v2/usage", headers=key)).json()["totals"] == body["totals"]
        # never cost, margin, carrier or node
        for word in ("cost", "margin", "carrier", "node"):
            assert word not in r.text
    v2.run(go())


def test_the_public_reference_lists_these_routes(v2):
    async def go():
        document = (await call("GET", "/v2/openapi.json")).json()
        paths = document["paths"]
        for path, methods in {
            "/v2/signing-secrets": {"get", "post"},
            "/v2/signing-secrets/{secret_id}": {"delete"},
            "/v2/webhooks/deliveries": {"get"},
            "/v2/webhooks/deliveries/{delivery_id}": {"get"},
            "/v2/webhooks/deliveries/{delivery_id}/replay": {"post"},
            "/v2/recordings": {"get"},
            "/v2/recordings/{recording_id}": {"get", "delete"},
            "/v2/recordings/{recording_id}/media-link": {"post"},
            "/v2/usage": {"get"},
        }.items():
            assert methods <= set(paths[path]), path
    v2.run(go())
