"""Shared pytest fixtures for tests/.

``pg`` — a throwaway PostgreSQL built from the REAL init scripts
(tests/pg_harness.py), started once per test session and wired into the API's
``db.database`` for each test that asks for it. Tests that use it SKIP when the
PostgreSQL binaries are not available (set TEST_PG_BIN).
"""
import pytest

import api_harness  # noqa: F401  (import path + test-only secrets)
import pg_harness


@pytest.fixture(scope="session")
def _pg_session():
    if pg_harness.PG_BIN is None:
        pytest.skip("no local PostgreSQL binaries (initdb/pg_ctl/psql); set TEST_PG_BIN")
    pytest.importorskip("asyncpg")
    env = pg_harness.PgEnv()
    try:
        env.start(port=55461)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"could not build the test database from docker/postgres/init: {exc}")
    yield env
    env.stop()


@pytest.fixture()
def pg(_pg_session, monkeypatch):
    """The session database, attached to ``db.database``, with a configured
    ingest secret and a clean entitlement cache."""
    from auth import dependencies
    _pg_session.attach()
    dependencies.clear_entitlement_cache()
    monkeypatch.setenv("INGEST_SHARED_SECRET", api_harness.INGEST_SECRET)
    monkeypatch.setenv("FS_API_BASE_URL", "http://127.0.0.1:8088")
    yield _pg_session
    dependencies.clear_entitlement_cache()
