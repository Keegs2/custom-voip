"""Postgres init "hard-won lessons" regression guard.

These encode init-time failures found by LIVE `docker compose` verification
during the UCaaS unification (Phase 1). Each would abort `initdb` and leave a
half-built database. Static review missed them; only a real fresh init caught
them — so we pin them here.

Run:
    python3 -m pytest tests/lessons/test_db_lessons.py -v
"""
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
INIT_DIR = REPO / "docker" / "postgres" / "init"


def _create_index_statements(sql):
    """Yield each 'CREATE INDEX ... ;' statement (whitespace-normalized)."""
    for m in re.finditer(r"CREATE\s+(?:UNIQUE\s+)?INDEX.*?;", sql, re.I | re.S):
        yield m.group(0)


def test_no_volatile_function_in_index_predicate():
    """Postgres rejects STABLE/VOLATILE funcs (NOW(), CURRENT_*) in an index
    predicate: 'functions in index predicate must be marked IMMUTABLE', which
    ABORTS initdb. Found live in 13_schema_conferencing.sql
    (`CREATE INDEX ... WHERE start_time > NOW()`). A plain index serves the same
    range queries. Guard every init script."""
    offenders = []
    for f in sorted(INIT_DIR.glob("*.sql")):
        for stmt in _create_index_statements(f.read_text()):
            # NB: no trailing \b — NOW() ends in ')', a non-word char, so a
            # trailing word-boundary would never match and the guard would be vacuous.
            if re.search(r"\bWHERE\b", stmt, re.I) and re.search(
                r"\b(NOW\s*\(\)|CURRENT_DATE|CURRENT_TIMESTAMP|CURRENT_TIME)", stmt, re.I
            ):
                offenders.append(f"{f.name}: {' '.join(stmt.split())[:90]}")
    assert not offenders, (
        "volatile function in a partial-index predicate aborts initdb:\n  "
        + "\n  ".join(offenders)
    )


def test_destructive_demo_reset_not_in_autorun_init():
    """`21_account_cleanup.sql` was a DESTRUCTIVE dev/demo reset (replaced test
    customers 1-5, rewrote their RCF numbers). It must never be in
    docker/postgres/init/ (which auto-runs on initdb).

    2026-12 remediation: the script was DELETED rather than kept under
    dev-seed/ — it errored mid-script on the current base and it created demo
    users with a password hash committed to the repository. Sandbox users now
    come from scripts/sandbox/create_test_users.py (password read from stdin).
    The old assertion that the file is "preserved under dev-seed/" is replaced
    by the stronger guard below."""
    assert not (INIT_DIR / "21_account_cleanup.sql").exists(), (
        "account_cleanup demo-reset must NOT be in the auto-run init/ dir"
    )
    assert not (REPO / "docker" / "postgres" / "dev-seed" / "21_account_cleanup.sql").exists(), (
        "the destructive demo reset was removed; do not bring it back"
    )
    assert (REPO / "scripts" / "sandbox" / "create_test_users.py").exists()


def test_no_sql_file_carries_a_credential():
    """No SQL under docker/postgres/ may create a login with a known password:
    no bcrypt hash literal, no `PASSWORD '<literal>'` role password, no default
    PIN. The repository is public — a credential in SQL is a public credential.
    The first admin comes from BOOTSTRAP_ADMIN_*, DB role passwords from the
    environment (docker/postgres/entrypoint.sh)."""
    offenders = []
    pg_dir = REPO / "docker" / "postgres"
    for f in sorted(pg_dir.rglob("*.sql")):
        text = f.read_text()
        code = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("--")
        )
        if re.search(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{20,}", code):
            offenders.append(f"{f.relative_to(REPO)}: bcrypt hash literal")
        if re.search(r"\bPASSWORD\s+'[^']+'", code, re.I):
            offenders.append(f"{f.relative_to(REPO)}: role password literal")
        if re.search(r"voicemail_pin[^,\n]*DEFAULT\s+'\d+'", code, re.I):
            offenders.append(f"{f.relative_to(REPO)}: default voicemail PIN")
    assert not offenders, "credentials in SQL:\n  " + "\n  ".join(offenders)


def test_sequences_resynced_after_explicit_id_seeds():
    """Seed scripts INSERT explicit ids (Granite customer 1, UCaaS customer 5, admin
    user) without advancing the owning sequence, so nextval() would collide with
    seeded rows (found live in Phase 5). A final init script must setval() every
    sequence to MAX(owning column). It must sort LAST in init/ (run after all seeds)."""
    setval_scripts = [f for f in INIT_DIR.glob("*.sql") if "setval" in f.read_text()]
    assert setval_scripts, "no init script resyncs sequences (setval) — fresh init will collide"
    # Must run after the highest-numbered seed script (alphabetical init order).
    last_init = max(INIT_DIR.glob("*.sql"), key=lambda p: p.name)
    assert "setval" in last_init.read_text(), (
        f"the sequence resync must be the LAST init script; last is {last_init.name}"
    )
