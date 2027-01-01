"""Tenant redaction — customers never see how we bill/rate a call.

Owner rule: tenant (non-staff) callers must never receive rates, costs,
carrier cost, margin, rating state, fraud internals, routing/supplier
internals, or an exact call duration. Staff (admin/support) shapes are
unchanged.

Covers:
  * services/tenant_redaction.py pure helpers — duration_minutes rounding
    (0s unanswered, 1s, 29s, 30s, 89s, 90s, 3600s), aggregate + average
    minutes, allowlist/denylist disjointness, minute flooring.
  * REAL routers over an ephemeral PostgreSQL behind the REAL JWT middleware
    with REAL minted JWTs (same harness as test_cdr_search_filters.py):
      - GET /v1/cdrs, /v1/cdrs/{uuid}, /v1/cdrs/summary (day/destination/hour)
      - GET /v1/trunks/{id}/stats
      - GET /v1/calls/{id} (completed + active)
      - GET /v1/customers, /v1/customers/me, /v1/rcf/{did}: traffic_grade
        (internal routing grade) absent for tenants, present for staff; the
        tenant customer record is an ALLOWLIST (no daily_limit / cpm_limit,
        ucaas_enabled kept, counts.api_dids always 0)
    Tenant responses contain NONE of the forbidden keys (full denylist,
    asserted recursively); tenant-ignored filters (rated_only/sbc_id/zone)
    cannot be used as an oracle; staff responses keep the historical keys
    and exact values.

Run:  JWT_SECRET_KEY=x python3 -m pytest tests/test_tenant_redaction.py -q
"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ.setdefault("ENV", "development")

REPO = Path(__file__).resolve().parents[1]
API_SRC = REPO / "docker" / "api" / "src"
sys.path.insert(0, str(API_SRC))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from services import tenant_redaction as tr  # noqa: E402  (pure; no DB deps)


def assert_no_forbidden(obj, path="$"):
    """Recursively fail on ANY forbidden tenant key, anywhere in the body."""
    if isinstance(obj, dict):
        hit = tr.FORBIDDEN_TENANT_CDR_KEYS & set(obj)
        assert not hit, f"forbidden tenant keys at {path}: {sorted(hit)}"
        for k, v in obj.items():
            assert_no_forbidden(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            assert_no_forbidden(v, f"{path}[{i}]")


# ---------------------------------------------------------------------------
# 1) Pure helper tests (no DB)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("ms,answered,expected", [
    (0, False, 0),          # 0s unanswered
    (45_000, False, 0),     # unanswered with ring time -> still 0
    (0, True, 0),           # answered but zero duration -> 0
    (1_000, True, 1),       # 1s -> at least 1 ("never 0 for an answered call")
    (29_000, True, 1),      # 29s -> rounds to 0, floored up to 1
    (30_000, True, 1),      # 30s -> half-up -> 1
    (89_000, True, 1),      # 89s -> 1.48 -> 1
    (90_000, True, 2),      # 90s -> 1.5 -> half-up -> 2
    (3_600_000, True, 60),  # 1h -> 60
    (None, True, 0),
])
def test_duration_minutes_rounding(ms, answered, expected):
    assert tr.duration_minutes(ms, answered) == expected


def test_aggregate_minutes_rounds_the_total_once():
    # Three 20s calls: per-call minimums would sum to 3; the total (60s) is 1.
    assert tr.aggregate_minutes(3 * 20_000) == 1
    assert tr.aggregate_minutes(0) == 0
    assert tr.aggregate_minutes(None) == 0
    assert tr.aggregate_minutes(1_000) == 1          # any talk time -> >= 1
    assert tr.aggregate_minutes(90_000) == 2         # half-up
    assert tr.aggregate_minutes(89_999) == 1


def test_average_minutes_one_decimal_half_up():
    assert tr.average_minutes(None) is None
    assert tr.average_minutes(2.25) == 2.3
    assert tr.average_minutes(2.24) == 2.2
    assert tr.average_minutes(1) == 1.0


def test_allowlist_and_denylist_are_disjoint_and_sane():
    assert not (tr.TENANT_CDR_FIELDS & tr.FORBIDDEN_TENANT_CDR_KEYS)
    # minutes come from TALK time (end - answer): duration_ms (ring-inclusive)
    # is never even selected for a tenant; talk_ms is read, never returned.
    assert "duration_ms" not in tr.TENANT_CDR_SELECT_COLUMNS
    assert tr.tenant_cdr_select_sql().endswith("AS talk_ms")
    assert "talk_ms" not in tr.TENANT_CDR_FIELDS
    assert "duration_minutes" in tr.TENANT_CDR_FIELDS
    for col in tr.TENANT_CDR_SELECT_COLUMNS:
        assert col not in tr.FORBIDDEN_TENANT_CDR_KEYS, col


def test_redact_cdr_row_drops_unknown_and_sensitive_keys():
    ans = datetime(2026, 9, 1, 12, 0, 7, 123456, tzinfo=timezone.utc)
    row = {
        "uuid": "u1", "answer_time": ans, "end_time": ans + timedelta(seconds=95),
        "duration_ms": 95_000, "billable_ms": 90_000, "total_cost": 1,
        "rate_per_min": 1, "margin": 1, "some_future_column": "x",
        "mos": 4.1, "stir_attestation": "A",
    }
    out = tr.redact_cdr_row(row)
    assert_no_forbidden(out)
    assert "some_future_column" not in out     # allowlist, not denylist
    assert out["duration_minutes"] == 2
    assert out["answer_time"] == ans.replace(second=0, microsecond=0)
    assert out["end_time"].second == 0 and out["end_time"].microsecond == 0
    assert out["stir_badge"] == "A" and out["stir_badge_source"] == "intent"


# ---------------------------------------------------------------------------
# 2) Integration — real routers, ephemeral PostgreSQL
# ---------------------------------------------------------------------------
asyncpg = pytest.importorskip("asyncpg", reason="asyncpg required for integration tests")
httpx = pytest.importorskip("httpx", reason="httpx required for integration tests")

from cdr_schema import apply_cdr_column_migrations  # noqa: E402


def _find_pg_bin():
    override = os.getenv("TEST_PG_BIN")
    candidates = [override] if override else []
    pgctl = shutil.which("pg_ctl")
    if pgctl:
        candidates.append(str(Path(pgctl).parent))
    candidates += [
        "/opt/homebrew/opt/postgresql@16/bin", "/opt/homebrew/opt/postgresql@15/bin",
        "/opt/homebrew/opt/postgresql@14/bin", "/usr/local/opt/postgresql@16/bin",
        "/usr/lib/postgresql/16/bin", "/usr/lib/postgresql/15/bin",
    ]
    for d in candidates:
        if d and Path(d, "initdb").exists() and Path(d, "pg_ctl").exists():
            return d
    return None


PG_BIN = _find_pg_bin()

# Production-shaped cdrs (05 base + 16 detail + 18 sbc_id + 40 inbound
# carrier). 23 (on-net) and 47 (stir outcome) are replayed from the REAL
# migration files via tests/cdr_schema.py.
#
# Split in two so a module that builds the product tables from the REAL init
# scripts (tests/test_reports.py: 02/03/.../22/54) can still borrow the cdrs
# side: `_CDR_SCHEMA` (cdrs, call_attestations, active_calls — IF NOT EXISTS,
# 03 creates it) and `_PRODUCT_SCHEMA` (trimmed 02/03 product tables). `_SCHEMA`
# (imported by six modules) is the same DDL as before.
_CDR_SCHEMA = """
CREATE TABLE cdrs (
  id BIGSERIAL,
  uuid VARCHAR(64) NOT NULL,
  customer_id INT NOT NULL,
  product_type VARCHAR(10) NOT NULL,
  trunk_id INT,
  direction VARCHAR(10) NOT NULL,
  caller_id VARCHAR(30),
  destination VARCHAR(30) NOT NULL,
  destination_prefix VARCHAR(20),
  start_time TIMESTAMPTZ NOT NULL,
  answer_time TIMESTAMPTZ,
  end_time TIMESTAMPTZ NOT NULL,
  duration_ms INT NOT NULL DEFAULT 0,
  billable_ms INT NOT NULL DEFAULT 0,
  rate_per_min DECIMAL(10,6),
  total_cost DECIMAL(12,6) DEFAULT 0,
  carrier_cost DECIMAL(12,6) DEFAULT 0,
  margin DECIMAL(12,6) DEFAULT 0,
  rated_at TIMESTAMPTZ,
  hangup_cause VARCHAR(50),
  sip_code INT,
  carrier_used VARCHAR(50),
  traffic_grade VARCHAR(10),
  fraud_score SMALLINT DEFAULT 0,
  fraud_flags JSONB,
  freeswitch_node VARCHAR(50),
  mos NUMERIC(3,2),
  quality_pct NUMERIC(5,2),
  jitter_min_ms NUMERIC(8,3),
  jitter_max_ms NUMERIC(8,3),
  jitter_avg_ms NUMERIC(8,3),
  packet_loss_count INTEGER,
  packet_total_count INTEGER,
  packet_loss_pct NUMERIC(5,2),
  flaw_total INTEGER,
  r_factor NUMERIC(5,2),
  rtp_audio_in_raw_bytes BIGINT,
  rtp_audio_in_media_bytes BIGINT,
  rtp_audio_out_raw_bytes BIGINT,
  rtp_audio_out_media_bytes BIGINT,
  rtp_audio_in_packet_count INTEGER,
  rtp_audio_out_packet_count INTEGER,
  rtp_audio_in_jitter_burst_rate NUMERIC(8,4),
  rtp_audio_in_jitter_loss_rate NUMERIC(8,4),
  rtp_audio_in_mean_interval NUMERIC(8,3),
  read_codec VARCHAR(20),
  write_codec VARCHAR(20),
  read_rate INTEGER,
  write_rate INTEGER,
  sip_from_user VARCHAR(64),
  sip_to_user VARCHAR(64),
  hangup_cause_q850 SMALLINT,
  sip_hangup_disposition VARCHAR(30),
  sip_user_agent VARCHAR(128),
  network_addr VARCHAR(45),
  bridge_uuid VARCHAR(64),
  sbc_id VARCHAR(30),
  inbound_carrier VARCHAR(32),
  inbound_carrier_pop VARCHAR(32),
  PRIMARY KEY (id, start_time));

CREATE TABLE call_attestations (
  call_id            TEXT PRIMARY KEY,
  customer_id        INT NOT NULL,
  signed_attestation TEXT,
  attest_intent      TEXT,
  inbound_signed     BOOLEAN,
  inbound_attest     TEXT,
  inbound_verstat    TEXT,
  verstat_source     TEXT,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS active_calls (
  uuid UUID PRIMARY KEY,
  customer_id INT NOT NULL,
  product_type VARCHAR(10) NOT NULL,
  trunk_id INT,
  direction VARCHAR(10) NOT NULL,
  caller_id VARCHAR(30),
  destination VARCHAR(30),
  start_time TIMESTAMPTZ DEFAULT NOW(),
  answer_time TIMESTAMPTZ,
  state VARCHAR(20) DEFAULT 'ringing');
"""

_PRODUCT_SCHEMA = """
CREATE TABLE sip_trunks (
  id SERIAL PRIMARY KEY,
  customer_id INT NOT NULL,
  trunk_name VARCHAR(100),
  max_channels INT NOT NULL,
  cps_limit INT DEFAULT 10);

CREATE TABLE trunk_dids (
  id SERIAL PRIMARY KEY,
  trunk_id INT NOT NULL,
  did VARCHAR(20) NOT NULL);

-- customers / product tables (02_schema_core.sql shape, trimmed) for the
-- traffic_grade redaction cases (GET /customers, /customers/me, /rcf/{did}).
CREATE TABLE customers (
  id SERIAL PRIMARY KEY,
  name VARCHAR(255) NOT NULL,
  account_type VARCHAR(20) NOT NULL DEFAULT 'rcf',
  balance DECIMAL(12,4) DEFAULT 0,
  credit_limit DECIMAL(12,4) DEFAULT 0,
  status VARCHAR(20) DEFAULT 'active',
  traffic_grade VARCHAR(10) DEFAULT 'standard',
  daily_limit DECIMAL(10,2) DEFAULT 500,
  cpm_limit INT DEFAULT 60,
  fraud_score INT DEFAULT 0,
  ucaas_enabled BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT NOW(),
  updated_at TIMESTAMPTZ DEFAULT NOW());

CREATE TABLE rcf_numbers (
  id SERIAL PRIMARY KEY,
  customer_id INT NOT NULL REFERENCES customers(id),
  did VARCHAR(20) UNIQUE NOT NULL,
  name VARCHAR(100),
  forward_to VARCHAR(20) NOT NULL,
  pass_caller_id BOOLEAN DEFAULT true,
  enabled BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW());

CREATE TABLE api_dids (
  id SERIAL PRIMARY KEY,
  customer_id INT NOT NULL,
  did VARCHAR(20) UNIQUE NOT NULL);
"""

_SCHEMA = (
    "CREATE ROLE api LOGIN PASSWORD 'api_secret';\n"
    + _CDR_SCHEMA
    + _PRODUCT_SCHEMA
    + """
GRANT ALL ON ALL TABLES IN SCHEMA public TO api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO api;
""")

#: THIS module only: bring the trimmed product tables up to the columns the
#: REAL number_routing view (22) reads, then run the real 22 — /customers/me
#: counts.numbers reads it (services/customer_numbers.py).
_NUMBER_ROUTING_SETUP = """
CREATE ROLE freeswitch;
ALTER TABLE rcf_numbers ADD ring_timeout INT DEFAULT 30, ADD max_channels INT DEFAULT 0;
ALTER TABLE api_dids ADD enabled BOOLEAN DEFAULT true, ADD voice_url VARCHAR(512),
                     ADD fallback_url VARCHAR(512);
ALTER TABLE sip_trunks ADD enabled BOOLEAN DEFAULT true;
"""
_MIG_22 = REPO / "docker" / "postgres" / "init" / "22_number_routing.sql"
#: routers/customers.py selects its columns for staff; tenants must not see them.
_MIG_66 = REPO / "docker" / "postgres" / "init" / "66_customer_account_numbers.sql"


class _EphemeralPG:
    def __init__(self, pg_bin):
        self.pg_bin = pg_bin
        self.tmp = tempfile.mkdtemp(prefix="revup_redact_pg.")
        self.data = os.path.join(self.tmp, "data")
        self.sock = os.path.join(self.tmp, "sock")
        os.makedirs(self.sock, exist_ok=True)
        # distinct from payments (55432-55434), authz (55435), carrier trunks
        # (55436), did-intake/schema-guard (55437), cdr search (55438)
        self.port = 55439

    def start(self):
        subprocess.run(
            [f"{self.pg_bin}/initdb", "-D", self.data, "-U", "postgres",
             "--auth=trust", "-E", "UTF8"], check=True, capture_output=True)
        subprocess.run(
            [f"{self.pg_bin}/pg_ctl", "-D", self.data,
             "-o", f"-p {self.port} -k {self.sock} -c listen_addresses=''",
             "-w", "-l", os.path.join(self.tmp, "log"), "start"],
            check=True, capture_output=True)

    def stop(self):
        subprocess.run([f"{self.pg_bin}/pg_ctl", "-D", self.data, "-w", "stop"],
                       capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


_LOOP = asyncio.new_event_loop()


def _run(coro):
    return _LOOP.run_until_complete(coro)


CID_A, CID_B = 101, 202
TRUNK_A = 71
# Seeded CDRs for tenant A (all inside the default 24h window).
#   uuid                   answered  duration_ms  note
CDR_ANS_95 = "a0000000-0000-0000-0000-000000000095"   # yes, 95_000 -> 2 min, RATED, trunk 71
CDR_ANS_20 = "a0000000-0000-0000-0000-000000000020"   # yes, 20_000 -> 1 min
CDR_NOANS = "a0000000-0000-0000-0000-000000000000"    # no,  30_000 ring -> 0 min
CDR_B = "b0000000-0000-0000-0000-000000000001"        # tenant B, answered 60_000
ACTIVE_A = "c0000000-0000-0000-0000-00000000000a"     # live call, tenant A
RCF_DID_A = "+16175550101"                            # tenant A RCF DID
CDR_B_LEG_PREFIX = "d0000000-0000-0000-0000-00000000000"  # + attempt: B legs of CDR_ANS_95


@pytest.fixture(scope="module")
def redact_db():
    if PG_BIN is None:
        pytest.skip("no local PostgreSQL binaries; set TEST_PG_BIN to run")
    pg = _EphemeralPG(PG_BIN)
    try:
        pg.start()
    except Exception as e:  # noqa: BLE001
        pg.stop()
        pytest.skip(f"could not start throwaway PostgreSQL: {e}")

    from db import database as db

    # Anchor at :13s of the previous minute so seeded answer times (start+7s
    # -> :20s) are deterministically NOT on a minute boundary.
    now = (datetime.now(timezone.utc).replace(second=13, microsecond=0)
           - timedelta(minutes=1))
    state = {"db": db, "now": now}

    async def _setup():
        owner = await asyncpg.create_pool(
            host=pg.sock, port=pg.port, user="postgres", database="postgres",
            min_size=1, max_size=2, statement_cache_size=0)
        async with owner.acquire() as conn:
            await conn.execute(_SCHEMA)
            await apply_cdr_column_migrations(conn)
            await conn.execute(_NUMBER_ROUTING_SETUP)
            await conn.execute(_MIG_22.read_text())
            await conn.execute(_MIG_66.read_text())
            await conn.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO api")

            async def seed(uuid, cid, start, dur_ms, answered, trunk=None, rated=False):
                answer = start + timedelta(seconds=7) if answered else None
                end = start + timedelta(seconds=7) + timedelta(milliseconds=dur_ms)
                await conn.execute(
                    """
                    INSERT INTO cdrs (uuid, customer_id, product_type, trunk_id,
                      direction, caller_id, destination, destination_prefix,
                      start_time, answer_time, end_time, duration_ms, billable_ms,
                      rate_per_min, total_cost, carrier_cost, margin, rated_at,
                      hangup_cause, sip_code, carrier_used, traffic_grade,
                      fraud_score, fraud_flags, freeswitch_node, mos, r_factor,
                      packet_total_count, rtp_audio_in_raw_bytes,
                      rtp_audio_in_packet_count, sip_user_agent, network_addr,
                      bridge_uuid, sbc_id, inbound_carrier, inbound_carrier_pop,
                      on_net, stir_outcome, stir_eff_actual)
                    VALUES ($1, $2, 'trunk', $3, 'outbound', '+16175551000',
                      '+12125551111', '1212', $4, $5, $6, $7, $8,
                      0.012000, 0.024000, 0.010000, 0.014000, $9,
                      'NORMAL_CLEARING', 200, 'bandwidth-dallas', 'standard',
                      7, '{"flag": 1}'::jsonb, 'east-fs', 4.30, 88.5,
                      4750, 760000, 4750, 'PBX/1.0', '203.0.113.9',
                      'bleg-1', 'east-sbc-1', 'bandwidth', 'dallas',
                      false, 'eff=A;mode=relay', 'A')
                    """,
                    uuid, cid, trunk, start, answer, end, dur_ms,
                    (dur_ms // 6000) * 6000,
                    (start + timedelta(minutes=5)) if rated else None,
                )

            await conn.execute(
                "INSERT INTO customers (id, name, account_type, traffic_grade, fraud_score, "
                "macnum, salesforce_account_id) "
                "VALUES ($1, 'Tenant A', 'trunk', 'premium', 9, '01234567', '001TESTtest0000AAA'), "
                "($2, 'Tenant B', 'rcf', 'economy', 3, NULL, NULL)", CID_A, CID_B)
            await conn.execute(
                "INSERT INTO rcf_numbers (customer_id, did, forward_to) "
                "VALUES ($1, $2, '+17745550000')", CID_A, RCF_DID_A)

            await seed(CDR_ANS_95, CID_A, now - timedelta(minutes=10), 95_000, True,
                       trunk=TRUNK_A, rated=True)
            await seed(CDR_ANS_20, CID_A, now - timedelta(hours=2), 20_000, True)
            await seed(CDR_NOANS, CID_A, now - timedelta(hours=3), 30_000, False)
            await seed(CDR_B, CID_B, now - timedelta(hours=1), 60_000, True)
            # Leg split: stamp the A rows, then give CDR_ANS_95 two carrier
            # B-leg rows (failed attempt 1 + answered attempt 2) on the same
            # trunk/customer. Every tenant surface below must still count
            # ONE call (leg IS DISTINCT FROM 'B'); the B uuids never surface.
            await conn.execute("UPDATE cdrs SET leg = 'A', call_id = uuid")
            s95 = now - timedelta(minutes=10)
            for attempt, answered_b in ((1, False), (2, True)):
                b_start = s95 + timedelta(seconds=attempt)
                await conn.execute(
                    """
                    INSERT INTO cdrs (uuid, customer_id, product_type, trunk_id,
                      direction, caller_id, destination, start_time, answer_time,
                      end_time, duration_ms, billable_ms, hangup_cause,
                      leg, call_id, leg_attempt)
                    VALUES ($1, $2, 'trunk', $3, 'outbound', '+16175551000',
                      '+12125551111', $4, $5, $6, 999000, 999000, 'NORMAL_CLEARING',
                      'B', $7, $8)
                    """,
                    f"{CDR_B_LEG_PREFIX}{attempt}", CID_A, TRUNK_A, b_start,
                    (b_start + timedelta(seconds=5)) if answered_b else None,
                    b_start + timedelta(seconds=(100 if answered_b else 3)),
                    CDR_ANS_95, attempt)
            await conn.execute(
                "INSERT INTO call_attestations (call_id, customer_id, signed_attestation) "
                "VALUES ($1, $2, 'A')", CDR_ANS_95, CID_A)
            await conn.execute(
                "INSERT INTO sip_trunks (id, customer_id, trunk_name, max_channels, cps_limit) "
                "VALUES ($1, $2, 'alpha', 10, 5)", TRUNK_A, CID_A)
            await conn.execute(
                "INSERT INTO active_calls (uuid, customer_id, product_type, direction,"
                " caller_id, destination, start_time, answer_time, state) "
                "VALUES ($1::uuid, $2, 'api', 'outbound', '+16175551000', '+12125551111',"
                " $3, $4, 'answered')",
                ACTIVE_A, CID_A, now - timedelta(seconds=50),
                now - timedelta(seconds=41, microseconds=500))
        await owner.close()
        db.pool = await asyncpg.create_pool(
            host=pg.sock, port=pg.port, user="api", password="api_secret",
            database="postgres", min_size=1, max_size=5, statement_cache_size=0)

    async def _teardown():
        if db.pool is not None:
            await db.pool.close()
            db.pool = None

    _run(_setup())
    try:
        yield state
    finally:
        _run(_teardown())
        pg.stop()


@pytest.fixture(scope="module")
def client(redact_db):
    from fastapi import FastAPI
    from middleware.auth import JWTAuthMiddleware
    from routers import calls, cdrs, customers, rcf, trunks
    import services.esl_client as esl

    # No FreeSWITCH in tests: ESL returns nothing (trunk channel count 0,
    # live-call status falls back to the active_calls row).
    async def _no_esl(*_a, **_k):
        return None

    async def _no_status(*_a, **_k):
        return {}

    esl._send_esl_command = _no_esl
    calls.get_call_status = _no_status

    app = FastAPI()
    app.add_middleware(JWTAuthMiddleware)
    app.include_router(cdrs.router, prefix="/v1/cdrs")
    app.include_router(trunks.router, prefix="/v1/trunks")
    app.include_router(calls.router, prefix="/v1/calls")
    app.include_router(customers.router, prefix="/v1/customers")
    app.include_router(rcf.router, prefix="/v1/rcf")
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    c = httpx.AsyncClient(transport=transport, base_url="http://test")
    try:
        yield c
    finally:
        _run(c.aclose())


@pytest.fixture(scope="module")
def tokens(redact_db):
    from auth.security import create_access_token

    def mint(sub, role, cid):
        return create_access_token(
            {"sub": sub, "email": f"{role}@test.local", "role": role, "customer_id": cid})

    return {
        "admin": mint("1", "admin", None),
        "support": mint("2", "support", None),
        "user_a": mint("3", "user", CID_A),
        "readonly_a": mint("4", "readonly", CID_A),
        # admin in "View as Customer" mode: still role=admin to the API
        "admin_a": mint("5", "admin", CID_A),
    }


def _is_minute(value) -> bool:
    """True when an ISO/str timestamp has zero seconds and microseconds."""
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt.second == 0 and dt.microsecond == 0


def _h(tokens, who):
    return {"Authorization": f"Bearer {tokens[who]}"}


TENANTS = ("user_a", "readonly_a")


def test_tenant_cdr_list_has_no_forbidden_keys(client, tokens):
    async def go():
        for who in TENANTS:
            r = await client.get("/v1/cdrs", headers=_h(tokens, who))
            assert r.status_code == 200, r.text
            body = r.json()
            assert_no_forbidden(body)
            rows = {c["uuid"]: c for c in body["cdrs"]}
            assert set(rows) == {CDR_ANS_95, CDR_ANS_20, CDR_NOANS}  # scoped
            for c in rows.values():
                assert set(c) <= tr.TENANT_CDR_FIELDS, set(c) - tr.TENANT_CDR_FIELDS
            assert rows[CDR_ANS_95]["duration_minutes"] == 2
            assert rows[CDR_ANS_20]["duration_minutes"] == 1
            assert rows[CDR_NOANS]["duration_minutes"] == 0
            # quality + STIR badge survive redaction
            assert rows[CDR_ANS_95]["mos"] == pytest.approx(4.30)
            assert rows[CDR_ANS_95]["stir_badge"] == "A"
            # answer/end floored to the minute -> exact duration not derivable
            for key in ("answer_time", "end_time"):
                assert _is_minute(rows[CDR_ANS_95][key]), (key, rows[CDR_ANS_95][key])

    _run(go())


def test_tenant_cdr_detail_has_no_forbidden_keys(client, tokens):
    async def go():
        r = await client.get(f"/v1/cdrs/{CDR_ANS_95}", headers=_h(tokens, "user_a"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert_no_forbidden(body)
        assert set(body) <= tr.TENANT_CDR_FIELDS
        assert body["duration_minutes"] == 2
        # cross-tenant stays a no-leak 404
        r = await client.get(f"/v1/cdrs/{CDR_B}", headers=_h(tokens, "user_a"))
        assert r.status_code == 404
        # a carrier B-leg row is never a tenant-visible call (same 404)
        r = await client.get(f"/v1/cdrs/{CDR_B_LEG_PREFIX}2", headers=_h(tokens, "user_a"))
        assert r.status_code == 404

    _run(go())


def test_tenant_summary_minutes_not_seconds_or_cost(client, tokens):
    async def go():
        for group_by in ("day", "destination", "hour"):
            r = await client.get("/v1/cdrs/summary", params={"group_by": group_by},
                                 headers=_h(tokens, "user_a"))
            assert r.status_code == 200, r.text
            body = r.json()
            assert_no_forbidden(body)
            for row in body["summary"]:
                assert set(row) <= tr.TENANT_SUMMARY_FIELDS, row
        r = await client.get("/v1/cdrs/summary", params={"group_by": "destination"},
                             headers=_h(tokens, "user_a"))
        (row,) = r.json()["summary"]
        assert row["total_calls"] == 3 and row["answered_calls"] == 2
        # answered total 95s + 20s = 115s -> rounded ONCE -> 2 (not 2+1=3)
        assert row["total_minutes"] == 2
        # mean of per-call whole minutes (2, 1) -> 1.5
        assert row["avg_duration_minutes"] == 1.5

    _run(go())


def test_tenant_billing_filters_are_not_an_oracle(client, tokens):
    """rated_only / sbc_id / zone are IGNORED for tenants (same result set)."""
    async def go():
        h = _h(tokens, "user_a")
        base = await client.get("/v1/cdrs", headers=h)
        for params in ({"rated_only": "true"}, {"sbc_id": "nope"}, {"zone": "west"}):
            r = await client.get("/v1/cdrs", params=params, headers=h)
            assert r.status_code == 200, r.text
            assert r.json()["total"] == base.json()["total"] == 3, params
            s = await client.get("/v1/cdrs/summary", params=params, headers=h)
            assert sum(x["total_calls"] for x in s.json()["summary"]) == 3, params

    _run(go())


def test_tenant_trunk_stats_no_cost_no_seconds(client, tokens):
    async def go():
        r = await client.get(f"/v1/trunks/{TRUNK_A}/stats", headers=_h(tokens, "user_a"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert_no_forbidden(body)
        lh = body["last_hour"]
        assert lh["total_calls"] == 1 and lh["answered_calls"] == 1
        assert lh["avg_duration_minutes"] == 2.0

    _run(go())


def test_tenant_call_status_minutes_only(client, tokens, monkeypatch):
    # GET /v1/calls/{id} is part of the RETIRED API Calling product (router
    # 404s while API_CALLING_ENABLED is off) — enable it to keep the kept code
    # under the redaction test.
    monkeypatch.setenv("API_CALLING_ENABLED", "true")

    async def go():
        h = _h(tokens, "user_a")
        r = await client.get(f"/v1/calls/{CDR_ANS_95}", headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert_no_forbidden(body)
        assert body["status"] == "completed" and body["duration_minutes"] == 2
        assert _is_minute(body["end_time"]), body["end_time"]

        r = await client.get(f"/v1/calls/{ACTIVE_A}", headers=h)
        assert r.status_code == 200, r.text
        live = r.json()
        assert _is_minute(live["answer_time"]), live

    _run(go())


# ---------------------------------------------------------------------------
# 3) Staff shapes unchanged
# ---------------------------------------------------------------------------
STAFF_CDR_KEYS = {
    "duration_seconds", "billable_seconds", "rate_per_min", "total_cost",
    "carrier_used", "traffic_grade", "rated_at", "sbc_id", "network_addr",
    "sip_user_agent", "freeswitch_node", "inbound_carrier", "rtp_audio_in_raw_bytes",
}


def test_staff_cdr_list_and_detail_unchanged(client, tokens):
    async def go():
        for who in ("admin", "support"):
            r = await client.get("/v1/cdrs", headers=_h(tokens, who))
            assert r.status_code == 200, r.text
            rows = {c["uuid"]: c for c in r.json()["cdrs"]}
            assert CDR_B in rows  # platform-wide
            c = rows[CDR_ANS_95]
            assert STAFF_CDR_KEYS <= set(c), STAFF_CDR_KEYS - set(c)
            assert "duration_minutes" not in c
            assert c["duration_seconds"] == 95.0 and c["billable_seconds"] == 90.0
            assert float(c["total_cost"]) == pytest.approx(0.024)

            r = await client.get(f"/v1/cdrs/{CDR_ANS_95}", headers=_h(tokens, who))
            assert r.status_code == 200, r.text
            d = r.json()
            assert {"carrier_cost", "margin", "fraud_score", "fraud_flags",
                    "destination_prefix"} | STAFF_CDR_KEYS <= set(d)
            assert d["margin"] == pytest.approx(0.014)
            # staff timestamps keep full precision (answer = start + 7s)
            assert not _is_minute(d["answer_time"]) or d["answer_time"] is None

        # staff rated_only still filters
        r = await client.get("/v1/cdrs", params={"rated_only": "true"},
                             headers=_h(tokens, "admin"))
        assert {c["uuid"] for c in r.json()["cdrs"]} == {CDR_ANS_95}

    _run(go())


def test_staff_summary_and_trunk_stats_unchanged(client, tokens, monkeypatch):
    # GET /v1/calls/{id} is part of the RETIRED API Calling product (router
    # 404s while API_CALLING_ENABLED is off) — enable it to keep the kept code
    # under the redaction test.
    monkeypatch.setenv("API_CALLING_ENABLED", "true")

    async def go():
        h = _h(tokens, "admin")
        r = await client.get("/v1/cdrs/summary", params={"group_by": "day"}, headers=h)
        assert r.status_code == 200, r.text
        for row in r.json()["summary"]:
            assert {"total_duration_sec", "total_cost"} <= set(row)
            assert "total_minutes" not in row
        r = await client.get("/v1/cdrs/summary",
                             params={"group_by": "destination", "customer_id": CID_A},
                             headers=h)
        (row,) = r.json()["summary"]
        assert "avg_duration_sec" in row and "total_cost" in row

        r = await client.get(f"/v1/trunks/{TRUNK_A}/stats", headers=h)
        assert r.status_code == 200, r.text
        lh = r.json()["last_hour"]
        assert lh["avg_duration_sec"] == 95.0
        assert lh["total_cost"] == pytest.approx(0.024)
        assert "avg_duration_minutes" not in lh

        r = await client.get(f"/v1/calls/{CDR_ANS_95}", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["duration_seconds"] == 95.0

    _run(go())


# ---------------------------------------------------------------------------
# 4) traffic_grade — internal routing grade, staff only (owner rule 2026-09)
# ---------------------------------------------------------------------------
def assert_no_tenant_customer_keys(obj, path="$"):
    if isinstance(obj, dict):
        hit = tr.FORBIDDEN_TENANT_CUSTOMER_KEYS & set(obj)
        assert not hit, f"forbidden tenant customer keys at {path}: {sorted(hit)}"
        for k, v in obj.items():
            assert_no_tenant_customer_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            assert_no_tenant_customer_keys(v, f"{path}[{i}]")


def test_redact_customer_fields_pure():
    out = tr.redact_customer_fields(
        {"id": 1, "name": "x", "traffic_grade": "premium", "fraud_score": 3,
         "daily_limit": 500, "cpm_limit": 60,
         "customer_name": "x", "forward_to": "+1"})
    assert out == {"id": 1, "name": "x", "customer_name": "x", "forward_to": "+1"}
    assert tr.is_staff({"role": "admin"}) and tr.is_staff({"role": "support"})
    assert not tr.is_staff({"role": "user"}) and not tr.is_staff({"role": "readonly"})
    assert not tr.is_staff({})


#: Operations settings a tenant must never get from a customer record
#: (owner rule; the docs audit found /customers/me returning them).
_OPS_CUSTOMER_KEYS = {"traffic_grade", "daily_limit", "cpm_limit"}
#: The tenant /customers/me top-level keys (allowlist + counts).
#: ucaas_enabled is the customer's own add-on flag and My Account reads it.
_TENANT_ME_KEYS = {"id", "name", "account_type", "status", "ucaas_enabled", "created_at",
                   "counts"}


def test_customer_allowlist_and_denylist_sets():
    assert _OPS_CUSTOMER_KEYS <= tr.FORBIDDEN_TENANT_CUSTOMER_KEYS
    assert not (tr.TENANT_CUSTOMER_FIELDS & tr.FORBIDDEN_TENANT_CUSTOMER_KEYS)
    # the customer's own UCaaS add-on flag stays (My Account reads it)
    assert "ucaas_enabled" in tr.TENANT_CUSTOMER_FIELDS
    assert "ucaas_enabled" not in tr.FORBIDDEN_TENANT_CUSTOMER_KEYS
    assert tr.TENANT_CUSTOMER_FIELDS | {"counts"} == _TENANT_ME_KEYS
    assert tr.TENANT_CUSTOMER_COUNT_KEYS == ("rcf", "api_dids", "trunks", "numbers")


def test_redact_my_customer_pure_is_an_allowlist():
    staff_body = {
        "id": 7, "name": "Acme", "account_type": "hybrid", "status": "active",
        "traffic_grade": "premium", "daily_limit": 500, "cpm_limit": 60,
        "ucaas_enabled": False, "created_at": "2026-01-01T00:00:00+00:00",
        "fraud_score": 9, "balance": 12.5, "some_future_column": "x",
        "counts": {"rcf": 2, "api_dids": 5, "trunks": 1,
                   "numbers": {"total": 3, "by_product": {"rcf": 2, "trunk": 1}},
                   "future_count": 4},
    }
    out = tr.redact_my_customer(staff_body)
    assert set(out) == _TENANT_ME_KEYS
    assert_no_tenant_customer_keys(out)
    assert "some_future_column" not in out             # allowlist, not denylist
    assert out["counts"] == {"rcf": 2, "api_dids": 0, "trunks": 1,
                             "numbers": {"total": 3, "by_product": {"rcf": 2, "trunk": 1}}}
    assert tr.redact_my_customer({"id": 1, "counts": {}})["counts"] == {"api_dids": 0}
    assert out["ucaas_enabled"] is False
    row = tr.redact_customer_row({"id": 1, "name": "x", "traffic_grade": "a", "cpm_limit": 1,
                                  "ucaas_enabled": True, "new_col": 1})
    assert row == {"id": 1, "name": "x", "ucaas_enabled": True}


def test_tenant_customer_endpoints_hide_traffic_grade(client, tokens):
    async def go():
        for who in TENANTS:
            h = _h(tokens, who)
            r = await client.get("/v1/customers", headers=h)
            assert r.status_code == 200, r.text
            rows = r.json()
            assert [c["id"] for c in rows] == [CID_A]
            assert_no_tenant_customer_keys(rows)
            assert rows[0]["name"] == "Tenant A"      # rest of the shape intact
            assert set(rows[0]) == tr.TENANT_CUSTOMER_FIELDS      # the allowlist

            r = await client.get("/v1/customers/me", headers=h)
            assert r.status_code == 200, r.text
            me = r.json()
            assert_no_tenant_customer_keys(me)
            assert me["id"] == CID_A and me["counts"]["rcf"] == 1
            # product-agnostic numbers (number_routing): no internals
            assert me["counts"]["numbers"] == {"total": 1, "by_product": {"rcf": 1}}
            assert "product_ref_id" not in r.text and "customer_status" not in r.text
            # allowlisted shape: no traffic_grade / daily_limit / cpm_limit;
            # ucaas_enabled kept (the UI reads it); api_dids kept, always 0
            assert set(me) == _TENANT_ME_KEYS
            assert not (_OPS_CUSTOMER_KEYS & set(me))
            assert me["ucaas_enabled"] is False
            assert set(me["counts"]) == {"rcf", "api_dids", "trunks", "numbers"}
            assert me["counts"]["api_dids"] == 0

            r = await client.get(f"/v1/rcf/{RCF_DID_A}", headers=h)
            assert r.status_code == 200, r.text
            row = r.json()
            assert_no_tenant_customer_keys(row)
            assert row["did"] == RCF_DID_A and row["customer_name"] == "Tenant A"

    _run(go())


def test_staff_customer_endpoints_keep_traffic_grade(client, tokens):
    async def go():
        for who in ("admin", "support"):
            r = await client.get("/v1/customers", headers=_h(tokens, who))
            assert r.status_code == 200, r.text
            grades = {c["id"]: c["traffic_grade"] for c in r.json()}
            assert grades == {CID_A: "premium", CID_B: "economy"}

        # Admin "View as Customer" (role=admin + customer_id) keeps the full
        # staff shape on /me (ops settings included).
        r = await client.get("/v1/customers/me", headers=_h(tokens, "admin_a"))
        assert r.status_code == 200, r.text
        me = r.json()
        assert me["traffic_grade"] == "premium"
        assert float(me["daily_limit"]) == 500.0 and me["cpm_limit"] == 60
        assert me["ucaas_enabled"] is False
        assert set(me) == _TENANT_ME_KEYS | _OPS_CUSTOMER_KEYS

        r = await client.get(f"/v1/rcf/{RCF_DID_A}", headers=_h(tokens, "admin"))
        assert r.status_code == 200, r.text
        assert r.json()["traffic_grade"] == "premium"

    _run(go())


# ---------------------------------------------------------------------------
# Call-quality accuracy (migration 50, docs/CALL_QUALITY_ACCURACY_PLAN.md §E.3)
# ---------------------------------------------------------------------------
_Q50_ALLOWED = {"quality_status", "quality_grade", "call_quality_status",
                "call_quality_grade", "call_mos", "burst_ratio", "loss_bursts",
                "inbound_media_ratio"}
_Q50_FORBIDDEN = {"packets_expected", "rtp_audio_in_skip_packet_count", "packets_reordered",
                  "ssrc_changes", "fs_mos", "fs_quality_pct", "fs_jitter_max_std_ms",
                  "quality_source", "call_quality_leg"}


def test_quality_allowlist_and_denylist_sets():
    assert _Q50_ALLOWED <= set(tr.TENANT_CDR_SELECT_COLUMNS)
    assert _Q50_ALLOWED | {"quality_by_direction"} <= tr.TENANT_CDR_FIELDS
    assert _Q50_FORBIDDEN <= tr.FORBIDDEN_TENANT_CDR_KEYS
    assert not (_Q50_FORBIDDEN & tr.TENANT_CDR_FIELDS)
    # existing customer field names kept (none renamed)
    for k in ("mos", "r_factor", "packet_loss_pct", "packet_loss_count", "jitter_avg_ms",
              "jitter_max_ms", "jitter_min_ms", "quality_pct"):
        assert k in tr.TENANT_CDR_FIELDS
    # the per-direction block is built from allowlisted columns only
    assert set(tr.TENANT_QUALITY_DIRECTION_KEYS) <= set(tr.TENANT_CDR_SELECT_COLUMNS)
    assert set(tr.TENANT_QUALITY_DIRECTION_KEYS) == {
        "quality_status", "quality_grade", "mos", "r_factor", "packet_loss_pct",
        "packet_loss_count", "jitter_avg_ms", "jitter_max_ms", "burst_ratio",
        "inbound_media_ratio"}
    # the misleading skip counter never rides a "loss" key for tenants
    assert "rtp_audio_in_skip_packet_count" not in tr.TENANT_CDR_FIELDS


def test_neutralize_legacy_quality_pure():
    legacy = {"quality_legacy_row": True, "packet_loss_count": 900, "packet_loss_pct": 3.0,
              "mos": 4.5}
    out = tr.neutralize_legacy_quality(legacy)
    assert out["packet_loss_count"] is None and out["packet_loss_pct"] is None
    assert out["mos"] == 4.5 and legacy["packet_loss_count"] == 900   # input untouched
    new = {"quality_legacy_row": False, "packet_loss_count": 5, "packet_loss_pct": 0.2}
    assert tr.neutralize_legacy_quality(new) == new
    red = tr.redact_cdr_row({"uuid": "u", **legacy})
    assert red["packet_loss_count"] is None and "quality_legacy_row" not in red


def test_tenant_detail_quality_by_direction_is_allowlisted(redact_db, client, tokens):
    db = redact_db["db"]

    async def go():
        # CDR_ANS_95 rated great (new API); its answered B attempt 2 rated fair.
        await db.execute(
            """UPDATE cdrs SET quality_source='fs_patch_v1', quality_status='rated',
                   quality_grade='great', mos=4.41, r_factor=93.2, packet_loss_pct=0,
                   packet_loss_count=0, jitter_avg_ms=1.9, jitter_max_ms=4.2,
                   burst_ratio=1, inbound_media_ratio=1.01, packets_expected=4750,
                   packets_reordered=3, ssrc_changes=0, fs_mos=4.5,
                   rtp_audio_in_skip_packet_count=41, call_quality_status='rated',
                   call_quality_grade='fair', call_mos=3.92, call_quality_leg='B'
             WHERE uuid = $1""", CDR_ANS_95)
        await db.execute(
            """UPDATE cdrs SET quality_source='fs_patch_v1', quality_status='rated',
                   quality_grade='fair', mos=3.92, r_factor=77.42, packet_loss_pct=5,
                   packet_loss_count=250, burst_ratio=1, inbound_media_ratio=1,
                   packets_expected=5000, fs_mos=4.5, rtp_audio_in_skip_packet_count=7
             WHERE uuid = $1""", f"{CDR_B_LEG_PREFIX}2")
        r = await client.get(f"/v1/cdrs/{CDR_ANS_95}", headers=_h(tokens, "user_a"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert_no_forbidden(body)                           # recursive, incl. nested
        assert set(body) <= tr.TENANT_CDR_FIELDS
        assert (body["call_quality_grade"], body["call_mos"]) == ("fair", 3.92)
        assert body["quality_grade"] == "great" and body["quality_pct"] is None
        qbd = body["quality_by_direction"]
        assert set(qbd) == {"caller_audio", "callee_audio"}
        for block in qbd.values():
            assert set(block) == set(tr.TENANT_QUALITY_DIRECTION_KEYS)
        assert qbd["caller_audio"]["mos"] == 4.41
        assert (qbd["callee_audio"]["quality_grade"], qbd["callee_audio"]["mos"],
                qbd["callee_audio"]["packet_loss_count"]) == ("fair", 3.92, 250)
        # the list rows carry the grades but never the staff-only internals
        r = await client.get("/v1/cdrs", headers=_h(tokens, "user_a"))
        rows = {c["uuid"]: c for c in r.json()["cdrs"]}
        assert rows[CDR_ANS_95]["call_quality_grade"] == "fair"
        assert "quality_by_direction" not in rows[CDR_ANS_95]
        assert_no_forbidden(r.json())

        # staff: same block + staff extras, and the staff-only columns
        r = await client.get(f"/v1/cdrs/{CDR_ANS_95}", headers=_h(tokens, "admin"))
        d = r.json()
        assert d["call_quality_leg"] == "B" and d["rtp_audio_in_skip_packet_count"] == 41
        callee = d["quality_by_direction"]["callee_audio"]
        assert callee["uuid"] == f"{CDR_B_LEG_PREFIX}2" and callee["packets_expected"] == 5000
        assert callee["fs_mos"] == 4.5 and callee["quality_source"] == "fs_patch_v1"

    _run(go())


def test_tenant_never_sees_old_skip_counter_on_unbackfilled_rows(redact_db, client, tokens):
    """A row the pre-50 API wrote (quality_source NULL) still holds the skip
    counter in packet_loss_count until the backfill runs: tenants get NULL."""
    db = redact_db["db"]

    async def go():
        await db.execute("UPDATE cdrs SET packet_loss_count = 900, packet_loss_pct = 3.1, "
                         "quality_source = NULL WHERE uuid = $1", CDR_ANS_20)
        r = await client.get(f"/v1/cdrs/{CDR_ANS_20}", headers=_h(tokens, "user_a"))
        body = r.json()
        assert body["packet_loss_count"] is None and body["packet_loss_pct"] is None
        assert body["quality_by_direction"]["caller_audio"]["packet_loss_count"] is None
        r = await client.get("/v1/cdrs", headers=_h(tokens, "user_a"))
        rows = {c["uuid"]: c for c in r.json()["cdrs"]}
        assert rows[CDR_ANS_20]["packet_loss_count"] is None
        # staff still see the stored value
        r = await client.get(f"/v1/cdrs/{CDR_ANS_20}", headers=_h(tokens, "admin"))
        assert r.json()["packet_loss_count"] == 900

    _run(go())
