"""Throwaway PostgreSQL for DB-backed tests — built from the REAL init scripts.

Boots a private PostgreSQL cluster (unix socket only, in a temp dir) with the
local ``initdb`` / ``pg_ctl`` binaries and applies every file in
``docker/postgres/init/`` in name order with ``psql -f`` — the same way the
container's first-boot entrypoint does. A test therefore runs against the
schema a fresh sandbox database really gets, not a hand-written copy.

TimescaleDB is not available on a stock PostgreSQL, and only two init files
use it (01: the extension; 05: hypertable / compression / continuous
aggregate). :func:`_portable_sql` removes exactly those statements and
:data:`TIMESCALE_SHIM` provides no-op stand-ins, so everything else in the
files runs unmodified.

Skips (never fails) when the PostgreSQL binaries are missing. Set
``TEST_PG_BIN`` to the bin directory when ``pg_ctl`` is not on PATH.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[1]
INIT_DIR = REPO / "docker" / "postgres" / "init"

#: First init script added by the 2026-12 remediation; everything from here on
#: must be idempotent (it is applied by hand on the existing sandbox database).
FIRST_RERUNNABLE = 34


def find_pg_bin() -> Optional[str]:
    """A PostgreSQL bin dir containing initdb + pg_ctl + psql, or None."""
    candidates = []
    override = os.getenv("TEST_PG_BIN")
    if override:
        candidates.append(override)
    pgctl = shutil.which("pg_ctl")
    if pgctl:
        candidates.append(str(Path(pgctl).parent))
    candidates += [
        "/opt/homebrew/opt/postgresql@16/bin",
        "/usr/local/opt/postgresql@16/bin",
        "/usr/lib/postgresql/16/bin",
    ]
    for d in candidates:
        if d and all(Path(d, b).exists() for b in ("initdb", "pg_ctl", "psql")):
            return d
    return None


PG_BIN = find_pg_bin()

TIMESCALE_SHIM = """
CREATE OR REPLACE FUNCTION create_hypertable(regclass, name,
        chunk_time_interval interval DEFAULT NULL, if_not_exists boolean DEFAULT false)
    RETURNS void LANGUAGE sql AS 'SELECT';
CREATE OR REPLACE FUNCTION add_compression_policy(regclass, interval,
        if_not_exists boolean DEFAULT false)
    RETURNS void LANGUAGE sql AS 'SELECT';
CREATE OR REPLACE FUNCTION add_retention_policy(regclass, interval,
        if_not_exists boolean DEFAULT false)
    RETURNS void LANGUAGE sql AS 'SELECT';
CREATE OR REPLACE FUNCTION add_continuous_aggregate_policy(regclass,
        start_offset interval, end_offset interval, schedule_interval interval,
        if_not_exists boolean DEFAULT false)
    RETURNS void LANGUAGE sql AS 'SELECT';
CREATE OR REPLACE FUNCTION time_bucket(interval, timestamptz)
    RETURNS timestamptz LANGUAGE sql IMMUTABLE
    AS $$ SELECT date_bin($1, $2, TIMESTAMPTZ '2000-01-03 00:00:00+00') $$;
"""


def _portable_sql(name: str, text: str) -> str:
    """Strip the TimescaleDB-only statements from an init script."""
    if name.startswith("01_"):
        text = re.sub(r"(?im)^CREATE EXTENSION IF NOT EXISTS timescaledb[^;]*;", "", text)
    if name.startswith("05_"):
        text = re.sub(r"(?is)ALTER TABLE cdrs SET \(\s*timescaledb\.compress.*?\);", "", text)
        text = text.replace("WITH (timescaledb.continuous) AS", "AS")
    return text


class EphemeralPG:
    """A throwaway PostgreSQL cluster over a unix socket."""

    def __init__(self, pg_bin: str, port: int = 55461):
        self.pg_bin = pg_bin
        self.tmp = tempfile.mkdtemp(prefix="crag_pg.")
        self.data = os.path.join(self.tmp, "data")
        self.sock = os.path.join(self.tmp, "s")
        os.makedirs(self.sock, exist_ok=True)
        self.port = port

    def start(self) -> None:
        subprocess.run(
            [f"{self.pg_bin}/initdb", "-D", self.data, "-U", "postgres",
             "--auth=trust", "-E", "UTF8"],
            check=True, capture_output=True,
        )
        subprocess.run(
            [f"{self.pg_bin}/pg_ctl", "-D", self.data,
             "-o", f"-p {self.port} -k {self.sock} -c listen_addresses=''",
             "-w", "-l", os.path.join(self.tmp, "log"), "start"],
            check=True, capture_output=True,
        )

    def stop(self) -> None:
        subprocess.run([f"{self.pg_bin}/pg_ctl", "-D", self.data, "-m", "immediate",
                        "-w", "stop"], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def psql(self, sql_text: str, *, check: bool = True) -> subprocess.CompletedProcess:
        """Run SQL with ``psql -f`` (each statement autocommits, like initdb)."""
        path = os.path.join(self.tmp, "stmt.sql")
        with open(path, "w") as fh:
            fh.write(sql_text)
        proc = subprocess.run(
            [f"{self.pg_bin}/psql", "-h", self.sock, "-p", str(self.port),
             "-U", "postgres", "-d", "postgres", "-X", "-q",
             "-v", "ON_ERROR_STOP=1", "-f", path],
            capture_output=True, text=True,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(f"psql failed:\n{proc.stderr[-2000:]}")
        return proc

    def apply_init_file(self, path: Path, *, check: bool = True) -> subprocess.CompletedProcess:
        return self.psql(_portable_sql(path.name, path.read_text()), check=check)

    def apply_all_init(self) -> list[str]:
        """Fresh init: the shim, then every init/*.sql in name order."""
        self.psql(TIMESCALE_SHIM)
        applied = []
        for path in init_files():
            try:
                self.apply_init_file(path)
            except RuntimeError as exc:
                raise RuntimeError(f"{path.name}: {exc}") from None
            applied.append(path.name)
        return applied


def init_files() -> list[Path]:
    return sorted(INIT_DIR.glob("*.sql"), key=lambda p: p.name)


def rerunnable_init_files() -> list[Path]:
    """The remediation's init scripts (numbered FIRST_RERUNNABLE..98)."""
    out = []
    for p in init_files():
        m = re.match(r"^(\d+)", p.name)
        if m and FIRST_RERUNNABLE <= int(m.group(1)) < 99:
            out.append(p)
    return out


class PgEnv:
    """A started cluster + an asyncpg pool wired into ``db.database``.

    One event loop owns the pool; run coroutines with :meth:`run`."""

    def __init__(self):
        self.pg: Optional[EphemeralPG] = None
        self.pool = None
        self.loop = asyncio.new_event_loop()

    def start(self, port: int) -> "PgEnv":
        import asyncpg
        self.pg = EphemeralPG(PG_BIN, port=port)
        self.pg.start()
        try:
            self.pg.apply_all_init()

            async def _pool():
                return await asyncpg.create_pool(
                    host=self.pg.sock, port=self.pg.port, user="postgres",
                    database="postgres", min_size=1, max_size=5, statement_cache_size=0,
                )
            self.pool = self.run(_pool())
        except Exception:
            self.pg.stop()
            raise
        self.attach()
        return self

    def attach(self) -> None:
        """Point ``db.database`` at this cluster (another test module may have
        re-pointed or cleared the module-level pool)."""
        from db import database as db
        db.pool = self.pool
        db.inventory_pool = self.pool
        db._inventory_is_separate = False

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def stop(self) -> None:
        from db import database as db

        async def _close():
            if self.pool is not None:
                await self.pool.close()
        try:
            self.run(_close())
        finally:
            if db.pool is self.pool:
                db.pool = None
                db.inventory_pool = None
            if self.pg is not None:
                self.pg.stop()
            self.loop.close()
