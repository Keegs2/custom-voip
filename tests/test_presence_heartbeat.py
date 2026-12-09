"""Presence heartbeat — ``PUT /presence/heartbeat``.

A heartbeat that carries the softphone's status brings a user back after the
cleanup task stored 'offline' (a gap longer than the 60 s TTL); a heartbeat
without a body only moves the timestamp, as before.

Real routes against a throwaway PostgreSQL (tests/pg_harness.py). SKIPS when no
PostgreSQL binaries are available (set TEST_PG_BIN).
"""
import itertools
import json

import api_harness as h
from api_harness import bearer

_seq = itertools.count(1)


class _Redis:
    def __init__(self):
        self.published = []

    async def publish(self, channel, payload):
        self.published.append((channel, json.loads(payload)))


async def _q1(sql, *args):
    from db import database as db
    row = await db.fetch_one(sql, *args)
    return dict(row) if row else None


async def _mk_user_with_extension() -> tuple[int, int]:
    cid = (await _q1(
        "INSERT INTO customers (name, account_type) VALUES ($1, 'ucaas') RETURNING id",
        f"Heartbeat customer {next(_seq)}"))["id"]
    uid = (await _q1(
        "INSERT INTO users (email, password_hash, name, role, customer_id, status) "
        "VALUES ($1, 'not-a-hash', 'Pat', 'user', $2, 'active') RETURNING id",
        f"hb{next(_seq)}@heartbeat.example", cid))["id"]
    await _q1(
        "INSERT INTO extensions (extension, user_id, customer_id, display_name) "
        "VALUES ('101', $1, $2, 'Pat') RETURNING id", uid, cid)
    return cid, uid


async def _call(method, path, headers, **kw):
    async with h.client() as c:
        return await c.request(method, path, headers=headers, **kw)


async def _directory_status(headers) -> str:
    rows = (await _call("GET", "/v1/extensions/directory?include_presence=true", headers)).json()
    return {r["extension"]: r["presence_status"] for r in rows}["101"]


def test_heartbeat_with_status_brings_a_user_back_after_the_ttl_flip(pg, monkeypatch):
    from auth import dependencies
    from db import redis_client
    fake = _Redis()

    async def get_client():
        return fake
    monkeypatch.setattr(redis_client, "get_client", get_client)

    async def scenario():
        cid, uid = await _mk_user_with_extension()
        dependencies.clear_entitlement_cache()
        me = bearer(uid, "user", cid)

        # First heartbeat of a session creates the row (no PUT /presence needed).
        r = await _call("PUT", "/v1/presence/heartbeat", me, json={"status": "available"})
        assert r.status_code == 200, r.text
        assert await _directory_status(me) == "available"
        assert [p["status"] for _c, p in fake.published] == ["available"]
        assert fake.published[-1][1]["customer_id"] == cid

        # An unchanged status is not published again.
        await _call("PUT", "/v1/presence/heartbeat", me, json={"status": "available"})
        assert len(fake.published) == 1

        # The cleanup task after a gap longer than the TTL (main._presence_ttl_cleanup).
        await _q1("UPDATE presence_status SET status = 'offline', updated_at = NOW() "
                  "WHERE user_id = $1 RETURNING user_id", uid)

        # A heartbeat without a body moves the timestamp only: still offline.
        r = await _call("PUT", "/v1/presence/heartbeat", me)
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert await _directory_status(me) == "offline"

        # With the softphone's status the user is online again, and it is published.
        r = await _call("PUT", "/v1/presence/heartbeat", me, json={"status": "available"})
        assert r.status_code == 200
        assert await _directory_status(me) == "available"
        assert [p["status"] for _c, p in fake.published] == ["available", "available"]

        # A chosen status and its message survive a heartbeat.
        await _call("PUT", "/v1/presence", me, json={"status": "away", "status_message": "Lunch"})
        await _call("PUT", "/v1/presence/heartbeat", me, json={"status": "away"})
        row = await _q1("SELECT status, status_message FROM presence_status WHERE user_id = $1", uid)
        assert (row["status"], row["status_message"]) == ("away", "Lunch")

        # An unknown status is refused and changes nothing.
        r = await _call("PUT", "/v1/presence/heartbeat", me, json={"status": "on-the-moon"})
        assert r.status_code == 422
        assert await _directory_status(me) == "away"

    pg.run(scenario())
