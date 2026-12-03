"""Unified remediation — tests against a REAL database built from init/.

Every test here runs the API's real routers and SQL against a throwaway
PostgreSQL built by applying docker/postgres/init/*.sql in order
(tests/pg_harness.py). Contract text: docs/UNIFIED_REMEDIATION_CONTRACTS.md.

They SKIP when no PostgreSQL binaries are available (set TEST_PG_BIN).

Run:  TEST_PG_BIN=/path/to/pg/bin python3 -m pytest tests/test_remediation_db.py -q
"""
import base64
import itertools
import json
import re
import xml.etree.ElementTree as ET

import pytest

import api_harness as h
import pg_harness
from api_harness import INGEST_SECRET, admin_headers, bearer

_seq = itertools.count(1000)


def did() -> str:
    """A fresh public-looking E.164 test number (+1 617 555 xxxx)."""
    return f"+1617555{next(_seq):04d}"


async def q(sql, *args):
    from db import database as db
    return await db.fetch_all(sql, *args)


async def q1(sql, *args):
    from db import database as db
    return await db.fetch_one(sql, *args)


async def ex(sql, *args):
    from db import database as db
    return await db.execute(sql, *args)


async def mk_customer(account_type="hybrid", **cols) -> int:
    base = {"name": f"T {account_type} {next(_seq)}", "account_type": account_type,
            "status": "active", "balance": 0, "credit_limit": 0}
    base.update(cols)
    keys = list(base)
    row = await q1(
        f"INSERT INTO customers ({', '.join(keys)}) "
        f"VALUES ({', '.join(f'${i + 1}' for i in range(len(keys)))}) RETURNING id",
        *[base[k] for k in keys],
    )
    return row["id"]


async def mk_user(customer_id, role="user") -> int:
    n = next(_seq)
    row = await q1(
        "INSERT INTO users (email, password_hash, customer_id, role, name) "
        "VALUES ($1, 'x', $2, $3, $4) RETURNING id",
        f"u{n}@test.example", customer_id, role, f"User {n}",
    )
    return row["id"]


async def mk_inventory(number, customer_id=None, status="available", product=None):
    await ex(
        "INSERT INTO did_inventory (did, customer_id, status, product_type) "
        "VALUES ($1, $2, $3, $4)", number, customer_id, status, product,
    )
    return number


async def call(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


# ===========================================================================
# 27 / 28 — fresh database: complete, no credentials, re-runnable scripts
# ===========================================================================
def test_fresh_init_creates_every_migration_object(pg):
    async def go():
        tables = {r["tablename"] for r in await q(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        for t in ("ai_agents", "ai_agent_sessions", "envelope_keys", "admin_audit_log",
                  "carrier_rate_decks", "customer_carrier_policy", "tfn_import_batches",
                  "toll_free_numbers", "ledger_entries", "payment_methods",
                  "payment_transactions", "auto_recharge_settings", "invoices",
                  "mpp_sessions", "demo_scenarios"):
            assert t in tables, f"{t} missing on a fresh database"
        cols = {(r["table_name"], r["column_name"]) for r in await q(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'")}
        for tc in (("customers", "international_calling_enabled"),
                   ("customers", "max_concurrent_calls"), ("customers", "is_demo"),
                   ("recordings", "wrapped_dek"), ("chat_messages", "content_ciphertext"),
                   ("extensions", "sip_password"), ("did_inventory", "release_requested_at")):
            assert tc in cols, f"{tc} missing on a fresh database"
        idx = {r["indexname"] for r in await q(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")}
        assert {"uq_vm_binding_attached", "uq_trunk_auth_ip_global",
                "idx_rates_table_prefix"} <= idx
        fns = {r["proname"] for r in await q(
            "SELECT proname FROM pg_proc WHERE proname IN "
            "('lco_decide', 'reset_demo_ledger', 'rate_cdr')")}
        assert fns == {"lco_decide", "reset_demo_ledger", "rate_cdr"}
    pg.run(go())


def test_every_migration_has_an_init_twin():
    mig_dir = pg_harness.REPO / "docker" / "postgres" / "migrations"
    init_names = {p.name for p in pg_harness.init_files()}
    for mig in sorted(mig_dir.glob("*.sql")):
        head = mig.read_text().splitlines()[0]
        m = re.match(r"^-- INIT TWIN: docker/postgres/init/(\S+)$", head)
        assert m, f"{mig.name} has no INIT TWIN header"
        assert m.group(1) in init_names, f"{mig.name} points at a missing init script"


def test_new_init_scripts_are_idempotent(pg):
    """Each remediation init script is applied AGAIN, twice, on the already
    initialised database — as the owner will do by hand on the sandbox."""
    files = pg_harness.rerunnable_init_files()
    assert len(files) >= 13
    for path in files:
        for _ in range(2):
            proc = pg.pg.apply_init_file(path, check=False)
            assert proc.returncode == 0, f"{path.name} is not re-runnable:\n{proc.stderr[-600:]}"


def test_fresh_init_seeds_no_login_and_no_credential(pg):
    async def go():
        # database roles exist but have NO password (set from the environment
        # by the container entrypoint)
        roles = {r["rolname"]: r["rolpassword"] for r in await q(
            "SELECT rolname, rolpassword FROM pg_authid WHERE rolname IN ('api', 'freeswitch')")}
        assert roles == {"api": None, "freeswitch": None}
        # no shared default PIN
        default = await q1(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name = 'extensions' AND column_name = 'voicemail_pin'")
        assert default["column_default"] is None
        # the seeded extensions got a real SIP password and a random PIN
        for r in await q("SELECT extension, sip_password, voicemail_pin FROM extensions "
                         "WHERE customer_id = 5 AND extension IN ('2001', '2002')"):
            assert len(r["sip_password"]) >= 32
            assert re.fullmatch(r"[A-Za-z0-9_\-]+", r["sip_password"])
            assert re.fullmatch(r"[0-9]{6}", r["voicemail_pin"]) and r["voicemail_pin"] != "1234"
            assert r["voicemail_pin"] not in r["sip_password"]
    pg.run(go())


def test_init_scripts_seed_no_user():
    """Checked on the SQL text (other tests add users to the shared database)."""
    for path in pg_harness.init_files():
        code = "\n".join(l for l in path.read_text().splitlines()
                         if not l.lstrip().startswith("--"))
        assert not re.search(r"INSERT\s+INTO\s+users\b", code, re.I), \
            f"{path.name} seeds a user"


def test_sip_password_backfill_only_touches_rows_without_a_secret(pg):
    async def go():
        cid = await mk_customer("ucaas")
        good = "G" * 40
        await ex("INSERT INTO extensions (extension, customer_id, sip_password, voicemail_pin) "
                 "VALUES ('301', $1, $2, '482915'), ('302', $1, NULL, '1234'), "
                 "('303', $1, 'short', NULL)", cid, good)
        return cid, good
    cid, good = pg.run(go())
    script = pg_harness.INIT_DIR / "42_extension_sip_password.sql"
    assert pg.pg.apply_init_file(script, check=False).returncode == 0

    async def check():
        rows = {r["extension"]: r for r in await q(
            "SELECT extension, sip_password, voicemail_pin FROM extensions WHERE customer_id = $1",
            cid)}
        assert rows["301"]["sip_password"] == good and rows["301"]["voicemail_pin"] == "482915"
        for ext in ("302", "303"):
            assert len(rows[ext]["sip_password"]) >= 32
            assert re.fullmatch(r"[0-9]{6}", rows[ext]["voicemail_pin"])
        assert rows["302"]["sip_password"] != rows["303"]["sip_password"]
    pg.run(check())


def test_unique_index_scripts_dedupe_safely(pg):
    """Duplicates that predate the unique indexes: the OLDEST row is kept, the
    later ones are moved to the *_duplicates_removed table (not lost)."""
    async def setup():
        a, b = await mk_customer("trunk"), await mk_customer("trunk")
        ta = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", a))["id"]
        tb = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", b))["id"]
        ma = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        mb = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", b))["id"]
        await ex("DROP INDEX uq_trunk_auth_ip_global")
        await ex("DROP INDEX uq_vm_binding_attached")
        first_ip = (await q1("INSERT INTO trunk_auth_ips (trunk_id, ip_address) VALUES ($1, '52.44.0.9') RETURNING id", ta))["id"]
        dup_ip = (await q1("INSERT INTO trunk_auth_ips (trunk_id, ip_address) VALUES ($1, '52.44.0.9') RETURNING id", tb))["id"]
        number = did()
        first_b = (await q1("INSERT INTO voicemail_box_bindings (mailbox_id, binding_type, attach_product, attach_ref) VALUES ($1, 'attached', 'rcf', $2) RETURNING id", ma, number))["id"]
        dup_b = (await q1("INSERT INTO voicemail_box_bindings (mailbox_id, binding_type, attach_product, attach_ref) VALUES ($1, 'attached', 'rcf', $2) RETURNING id", mb, number))["id"]
        return b, first_ip, dup_ip, first_b, dup_b
    b, first_ip, dup_ip, first_b, dup_b = pg.run(setup())
    for name in ("43_voicemail_binding_unique.sql", "44_trunk_auth_ip_unique.sql"):
        proc = pg.pg.apply_init_file(pg_harness.INIT_DIR / name, check=False)
        assert proc.returncode == 0, proc.stderr[-500:]

    async def check():
        assert [r["id"] for r in await q("SELECT id FROM trunk_auth_ips WHERE ip_address = '52.44.0.9'")] == [first_ip]
        moved = await q1("SELECT * FROM trunk_auth_ip_duplicates_removed WHERE id = $1", dup_ip)
        assert moved["kept_row_id"] == first_ip and moved["customer_id"] == b
        assert await q1("SELECT 1 FROM voicemail_box_bindings WHERE id = $1", first_b)
        assert not await q1("SELECT 1 FROM voicemail_box_bindings WHERE id = $1", dup_b)
        assert (await q1("SELECT kept_binding_id FROM voicemail_binding_duplicates_removed WHERE id = $1", dup_b))["kept_binding_id"] == first_b
        idx = {r["indexname"] for r in await q("SELECT indexname FROM pg_indexes")}
        assert {"uq_vm_binding_attached", "uq_trunk_auth_ip_global"} <= idx
    pg.run(check())


# ===========================================================================
# 28 — bootstrap admin
# ===========================================================================
def test_bootstrap_admin(pg, monkeypatch, caplog):
    from services import bootstrap
    from auth.security import verify_password

    async def admins():
        return [r["email"] for r in await q("SELECT email FROM users WHERE role = 'admin'")]

    async def go():
        # (other tests in this shared database may have created admins)
        await ex("UPDATE did_inventory SET assigned_by = NULL WHERE assigned_by IN "
                 "(SELECT id FROM users WHERE role = 'admin')")
        await ex("DELETE FROM users WHERE role = 'admin'")
        # nothing configured -> nobody is created
        monkeypatch.delenv("BOOTSTRAP_ADMIN_EMAIL", raising=False)
        monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD", raising=False)
        assert await bootstrap.ensure_bootstrap_admin() is None and await admins() == []
        # password too short -> nobody
        monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "First.Admin@Test.Example")
        monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "elevenchars")
        assert await bootstrap.ensure_bootstrap_admin() is None and await admins() == []
        # bad email -> nobody
        monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "a-long-enough-passphrase")
        monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "not-an-email")
        assert await bootstrap.ensure_bootstrap_admin() is None and await admins() == []
        # valid -> created once
        monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "First.Admin@Test.Example")
        with caplog.at_level("INFO"):
            assert await bootstrap.ensure_bootstrap_admin() == "first.admin@test.example"
        row = await q1("SELECT * FROM users WHERE email = 'first.admin@test.example'")
        assert row["role"] == "admin" and row["status"] == "active" and row["customer_id"] is None
        assert verify_password("a-long-enough-passphrase", row["password_hash"])
        assert "a-long-enough-passphrase" not in caplog.text          # email only is logged
        assert "first.admin@test.example" in caplog.text
        # an admin exists -> the variables are ignored from now on
        monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "second@test.example")
        monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "another-long-passphrase")
        assert await bootstrap.ensure_bootstrap_admin() is None
        assert await admins() == ["first.admin@test.example"]
        # the created admin can sign in
        r = await call("POST", "/v1/auth/login", json={
            "email": "first.admin@test.example", "password": "a-long-enough-passphrase"})
        assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    pg.run(go())


# ===========================================================================
# C1 — directory, extensions, softphone credentials
# ===========================================================================
def _basic():
    return {"Authorization": "Basic " + base64.b64encode(
        f"freeswitch:{INGEST_SECRET}".encode()).decode()}


async def _directory(user, domain, **extra):
    form = {"section": "directory", "action": "sip_auth", "domain": domain, **extra}
    if user is not None:
        form["user"] = user
    return await call("POST", "/freeswitch/directory", data=form, headers=_basic())


def test_directory_serves_the_contract_document(pg):
    from routers.freeswitch import FS_NOT_FOUND_XML

    async def go():
        cid = await mk_customer("ucaas")
        other = await mk_customer("ucaas")
        number = await mk_inventory(did(), cid, "assigned", "ucaas")
        reserved = await mk_inventory(did(), cid, "reserved", "ucaas")
        pw = "S" * 43
        ext_id = (await q1(
            "INSERT INTO extensions (extension, customer_id, display_name, assigned_did, "
            "sip_password, voicemail_pin) VALUES ('2101', $1, 'Ann <Ops> & \"Co\"', $2, $3, '482915') "
            "RETURNING id", cid, number, pw))["id"]
        await ex("INSERT INTO extensions (extension, customer_id, assigned_did, sip_password, "
                 "voicemail_pin, status) VALUES ('2102', $1, $2, $3, '111222', 'active'), "
                 "('2103', $1, NULL, $3, '333444', 'disabled')", cid, reserved, pw)
        domain = f"customer_{cid}.voiceplatform.local"

        r = await _directory("2101", domain)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/xml")
        root = ET.fromstring(r.text)
        assert root.tag == "document" and root.get("type") == "freeswitch/xml"
        section = root.find("section")
        assert section.get("name") == "directory"
        dom = section.find("domain")
        assert dom.get("name") == domain
        users = dom.findall("user")
        assert len(users) == 1 and users[0].get("id") == "2101"
        params = {p.get("name"): p.get("value") for p in users[0].find("params")}
        assert params == {
            "password": pw, "vm-password": "482915",
            # mod_verto refuses every verto.invite without this (it grants
            # "login" alone); no jsapi / fsapi permission may ever appear.
            "jsonrpc-allowed-methods": "verto",
            "jsonrpc-allowed-event-channels": "conference,presence",
        }
        variables = {v.get("name"): v.get("value") for v in users[0].find("variables")}
        assert variables == {
            "user_context": "default", "customer_id": str(cid), "customer_domain": domain,
            "extension_id": str(ext_id), "effective_caller_id_name": 'Ann <Ops> & "Co"',
            "effective_caller_id_number": "2101", "outbound_caller_id_number": number,
            "toll_allow": "domestic",
        }

        # caller ID is presented only while the number is ASSIGNED in inventory
        r = await _directory("2102", domain)
        variables = {v.get("name"): v.get("value") for v in ET.fromstring(r.text).iter("variable")}
        assert variables["outbound_caller_id_number"] == ""

        # domain-only lookup: the domain element with no users
        r = await _directory(None, domain)
        dom = ET.fromstring(r.text).find("section").find("domain")
        assert dom.get("name") == domain and dom.findall("user") == []
        r = await call("POST", "/freeswitch/directory", headers=_basic(), data={
            "section": "directory", "tag_name": "domain", "key_name": "name", "key_value": domain})
        assert ET.fromstring(r.text).find("section").find("domain").get("name") == domain

        # everything else: HTTP 200 + not found
        for user, dom_name in (
                ("9999", domain),                                        # unknown user
                ("2103", domain),                                        # disabled extension
                ("2101", f"customer_{other}.voiceplatform.local"),       # another customer's domain
                ("2101", "customer_999999.voiceplatform.local"),         # unknown domain
                ("2101", "voiceplatform.local"), ("2101", f"customer_{cid}.evil.example"),
                ("2101'; DROP TABLE x;--", domain), ("2101\n", domain),
                (None, "customer_999999.voiceplatform.local")):
            r = await _directory(user, dom_name)
            assert r.status_code == 200 and r.text == FS_NOT_FOUND_XML, (user, dom_name)
        r = await call("POST", "/freeswitch/directory", headers=_basic(),
                       data={"section": "dialplan", "user": "2101", "domain": domain})
        assert r.text == FS_NOT_FOUND_XML

        # suspended customer -> not found (user and domain)
        await ex("UPDATE customers SET status = 'suspended' WHERE id = $1", cid)
        assert (await _directory("2101", domain)).text == FS_NOT_FOUND_XML
        assert (await _directory(None, domain)).text == FS_NOT_FOUND_XML
    pg.run(go())


def test_directory_gives_a_legacy_row_a_real_password_never_the_pin(pg):
    async def go():
        cid = await mk_customer("ucaas")
        await ex("INSERT INTO extensions (extension, customer_id, sip_password, voicemail_pin) "
                 "VALUES ('2201', $1, NULL, '774411')", cid)
        r = await _directory("2201", f"customer_{cid}.voiceplatform.local")
        params = {p.get("name"): p.get("value") for p in ET.fromstring(r.text).iter("param")}
        assert len(params["password"]) >= 32 and params["password"] != "774411"
        stored = await q1("SELECT sip_password FROM extensions WHERE customer_id = $1", cid)
        assert stored["sip_password"] == params["password"]
    pg.run(go())


def _no_credentials(payload):
    text = json.dumps(payload, default=str)
    assert "sip_password" not in text and "voicemail_pin" not in text, text


def test_extension_reads_never_return_credentials(pg):
    async def go():
        cid = await mk_customer("ucaas")
        uid = await mk_user(cid)
        r = await call("POST", "/v1/extensions", headers=admin_headers(),
                       json={"extension": "3001", "customer_id": cid, "user_id": uid})
        assert r.status_code == 201, r.text
        created = r.json()
        assert "sip_password" not in created and "voicemail_pin" not in created
        assert re.fullmatch(r"[0-9]{6}", created["initial_voicemail_pin"])
        stored = await q1("SELECT sip_password, voicemail_pin FROM extensions WHERE id = $1",
                          created["id"])
        assert len(stored["sip_password"]) >= 32 and stored["voicemail_pin"] != "1234"
        assert stored["voicemail_pin"] == created["initial_voicemail_pin"]

        for headers in (admin_headers(), bearer(uid, "user", cid)):
            for path in ("/v1/extensions", f"/v1/extensions?customer_id={cid}",
                         "/v1/extensions/directory", f"/v1/extensions/{created['id']}"):
                r = await call("GET", path, headers=headers)
                assert r.status_code == 200, (path, r.text)
                _no_credentials(r.json())
                assert stored["sip_password"] not in r.text
        r = await call("PUT", f"/v1/extensions/{created['id']}", headers=admin_headers(),
                       json={"display_name": "Renamed"})
        assert r.status_code == 200
        _no_credentials(r.json())
    pg.run(go())


def test_extension_update_rules(pg):
    async def go():
        cid, other = await mk_customer("ucaas"), await mk_customer("ucaas")
        owner, colleague, stranger = await mk_user(cid), await mk_user(cid), await mk_user(other)
        ext = (await q1("INSERT INTO extensions (extension, customer_id, user_id, sip_password, "
                        "voicemail_pin) VALUES ('3101', $1, $2, $3, '555666') RETURNING id",
                        cid, owner, "P" * 43))["id"]
        url = f"/v1/extensions/{ext}"

        # the owner may change the self-service fields, including their PIN
        r = await call("PUT", url, headers=bearer(owner, "user", cid),
                       json={"display_name": "Me", "dnd": True, "forward_on_busy": "+16175550123",
                             "voicemail_pin": "908172"})
        assert r.status_code == 200, r.text
        row = await q1("SELECT * FROM extensions WHERE id = $1", ext)
        assert row["display_name"] == "Me" and row["dnd"] and row["voicemail_pin"] == "908172"
        assert row["sip_password"] == "P" * 43                      # untouched

        # ... but not administration fields
        for body in ({"user_id": colleague}, {"assigned_did": "+16175550199"},
                     {"status": "disabled"}):
            r = await call("PUT", url, headers=bearer(owner, "user", cid), json=body)
            assert r.status_code == 403, (body, r.text)
        # sip_password is not settable through PUT by anyone
        r = await call("PUT", url, headers=admin_headers(), json={"sip_password": "x" * 40})
        assert r.status_code == 400                                  # unknown field -> nothing to update
        assert (await q1("SELECT sip_password FROM extensions WHERE id = $1", ext))["sip_password"] == "P" * 43

        # a colleague cannot edit someone else's extension (PIN included)
        r = await call("PUT", url, headers=bearer(colleague, "user", cid), json={"voicemail_pin": "111222"})
        assert r.status_code == 403
        # another customer's user gets 404 (no existence leak)
        r = await call("PUT", url, headers=bearer(stranger, "user", other), json={"dnd": False})
        assert r.status_code == 404
        # a readonly login cannot write at all
        r = await call("PUT", url, headers=bearer(owner, "readonly", cid), json={"dnd": False})
        assert r.status_code == 403

        # admin: user_id must be a user of the extension's customer
        r = await call("PUT", url, headers=admin_headers(), json={"user_id": stranger})
        assert r.status_code == 400
        # admin: assigned_did must be an ASSIGNED inventory number of that customer
        assigned = await mk_inventory(did(), cid, "assigned", "ucaas")
        reserved = await mk_inventory(did(), cid, "reserved", "ucaas")
        theirs = await mk_inventory(did(), other, "assigned", "ucaas")
        free = await mk_inventory(did())
        for number, code in ((reserved, 409), (theirs, 403), (free, 403), (did(), 403)):
            r = await call("PUT", url, headers=admin_headers(), json={"assigned_did": number})
            assert r.status_code == code, (number, r.text)
        r = await call("PUT", url, headers=admin_headers(), json={"assigned_did": assigned})
        assert r.status_code == 200 and r.json()["assigned_did"] == assigned

        # rotate: admin only, returns nothing but {"rotated": true}
        r = await call("POST", f"{url}/rotate-sip-password", headers=bearer(owner, "user", cid))
        assert r.status_code == 403
        r = await call("POST", f"{url}/rotate-sip-password", headers=admin_headers())
        assert r.status_code == 200 and r.json() == {"rotated": True}
        new = (await q1("SELECT sip_password FROM extensions WHERE id = $1", ext))["sip_password"]
        assert new != "P" * 43 and len(new) >= 32
        r = await call("POST", "/v1/extensions/99999999/rotate-sip-password", headers=admin_headers())
        assert r.status_code == 404
    pg.run(go())


def test_auto_provision_generates_random_credentials(pg):
    async def go():
        cid = await mk_customer("ucaas")
        for _ in range(4):
            await mk_user(cid)
        r = await call("POST", "/v1/extensions/auto-provision", headers=admin_headers(),
                       json={"customer_id": cid})
        assert r.status_code == 201 and r.json()["count"] == 4
        rows = await q("SELECT sip_password, voicemail_pin FROM extensions WHERE customer_id = $1", cid)
        assert len({r["sip_password"] for r in rows}) == 4
        assert all(len(r["sip_password"]) >= 32 for r in rows)
        assert all(re.fullmatch(r"[0-9]{6}", r["voicemail_pin"]) for r in rows)
        assert not all(r["voicemail_pin"] == "1234" for r in rows)
        assert len({r["voicemail_pin"] for r in rows}) > 1
        assert "sip_password" not in r.text
    pg.run(go())


def test_api_role_can_use_every_sequence(pg):
    """The API role needs USAGE on every sequence, or inserts into the table
    that owns it fail (the live symptom: every CDR refused with "permission
    denied for sequence cdrs_id_seq" while ingest answered 200)."""
    async def go():
        rows = await q(
            "SELECT sequence_name FROM information_schema.sequences "
            "WHERE sequence_schema = 'public' AND NOT has_sequence_privilege("
            "'api', quote_ident(sequence_schema) || '.' || quote_ident(sequence_name), 'USAGE') "
            "ORDER BY 1"
        )
        assert [r["sequence_name"] for r in rows] == []
    pg.run(go())


def test_staff_extension_for_a_platform_admin(pg):
    """An administrator (no customer) can give THEMSELVES one softphone
    extension in a UCaaS customer; it moves when they pick another customer."""
    async def go():
        a = await mk_customer("ucaas")
        b = await mk_customer("hybrid")
        rcf = await mk_customer("rcf")
        admin = await mk_user(None, role="admin")
        tenant = await mk_user(a)
        hdr = admin_headers(admin)

        # tenants and non-UCaaS customers are refused
        r = await call("POST", "/v1/extensions/staff-extension",
                       headers=bearer(tenant, "user", a), json={"customer_id": a})
        assert r.status_code == 403
        r = await call("POST", "/v1/extensions/staff-extension", headers=hdr,
                       json={"customer_id": rcf})
        assert r.status_code == 400
        r = await call("POST", "/v1/extensions/staff-extension", headers=hdr,
                       json={"customer_id": 99999999})
        assert r.status_code == 404

        r = await call("POST", "/v1/extensions/staff-extension", headers=hdr,
                       json={"customer_id": a})
        assert r.status_code == 200, r.text
        first = r.json()
        assert first["created"] is True and first["customer_id"] == a
        assert first["user_id"] == admin
        assert re.fullmatch(r"[0-9]{6}", first["initial_voicemail_pin"])
        assert "sip_password" not in r.text

        # idempotent for the same customer
        r = await call("POST", "/v1/extensions/staff-extension", headers=hdr,
                       json={"customer_id": a})
        assert r.status_code == 200 and r.json()["created"] is False
        assert r.json()["extension"] == first["extension"]

        # the softphone credentials are that extension's
        r = await call("GET", "/v1/webrtc/credentials", headers=hdr)
        assert r.status_code == 200, r.text
        assert r.json()["login"] == f"{first['extension']}@customer_{a}.voiceplatform.local"

        # choosing another customer MOVES it: exactly one row, in b
        r = await call("POST", "/v1/extensions/staff-extension", headers=hdr,
                       json={"customer_id": b})
        assert r.status_code == 200 and r.json()["created"] is True
        rows = await q("SELECT customer_id FROM extensions WHERE user_id = $1", admin)
        assert [x["customer_id"] for x in rows] == [b]

        r = await call("DELETE", "/v1/extensions/staff-extension", headers=hdr)
        assert r.status_code == 204
        assert await q("SELECT 1 FROM extensions WHERE user_id = $1", admin) == []
    pg.run(go())


def test_webrtc_credentials_use_the_sip_password(pg):
    async def go():
        cid = await mk_customer("ucaas")
        owner, colleague = await mk_user(cid), await mk_user(cid)
        ext = (await q1("INSERT INTO extensions (extension, customer_id, user_id, display_name, "
                        "sip_password, voicemail_pin) VALUES ('3201', $1, $2, 'Owner', $3, '246810') "
                        "RETURNING id", cid, owner, "W" * 43))["id"]
        r = await call("GET", "/v1/webrtc/credentials", headers=bearer(owner, "user", cid))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["login"] == f"3201@customer_{cid}.voiceplatform.local"
        assert body["password"] == "W" * 43 and body["password"] != "246810"
        assert body["extension"] == "3201" and body["display_name"] == "Owner"
        assert body["extension_id"] == ext and "ws_url" in body
        assert isinstance(body["ice_servers"], list)
        # a user with no extension linked to them gets none (never a colleague's)
        r = await call("GET", "/v1/webrtc/credentials", headers=bearer(colleague, "user", cid))
        assert r.status_code == 404
        # a customer without UCaaS is refused
        rcf = await mk_customer("rcf")
        r = await call("GET", "/v1/webrtc/credentials", headers=bearer(await mk_user(rcf), "user", rcf))
        assert r.status_code == 403 and r.json()["detail"] == "product_not_enabled"
    pg.run(go())


def test_product_gate_follows_the_customer_record(pg):
    async def go():
        from auth import dependencies
        cid = await mk_customer("rcf")
        uid = await mk_user(cid)
        r = await call("GET", "/v1/extensions", headers=bearer(uid, "user", cid))
        assert r.status_code == 403 and r.json() == {"detail": "product_not_enabled"}
        r = await call("PUT", f"/v1/customers/{cid}", headers=admin_headers(), json={"ucaas_enabled": True})
        assert r.status_code == 200
        r = await call("GET", "/v1/extensions", headers=bearer(uid, "user", cid))
        assert r.status_code == 200
        # admins are exempt from product gates
        r = await call("GET", "/v1/api-dids", headers=admin_headers())
        assert r.status_code == 200
        dependencies.clear_entitlement_cache()
    pg.run(go())


# ===========================================================================
# Voicemail — binding ownership, per-user mailboxes, inventory release
# ===========================================================================
def test_voicemail_attached_binding_requires_ownership(pg):
    async def go():
        a = await mk_customer("rcf", voicemail_enabled=True)
        b = await mk_customer("rcf", voicemail_enabled=True)
        ua = await mk_user(a)
        mine, theirs = did(), did()
        await ex("INSERT INTO rcf_numbers (did, customer_id, forward_to) VALUES ($1, $2, '+16175550001'), "
                 "($3, $4, '+16175550002')", mine, a, theirs, b)
        box = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        box2 = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        url = f"/v1/voicemail/mailboxes/{box}/bindings"
        H = bearer(ua, "user", a)

        # another customer's line -> 403, and no row is written
        r = await call("POST", url, headers=H, json={
            "binding_type": "attached", "attach_product": "rcf", "attach_ref": theirs})
        assert r.status_code == 403, r.text
        # a number that is no product line at all -> 403
        r = await call("POST", url, headers=H, json={
            "binding_type": "attached", "attach_product": "trunk", "attach_ref": mine})
        assert r.status_code == 403
        assert not await q("SELECT 1 FROM voicemail_box_bindings WHERE mailbox_id = $1", box)

        # own line -> created
        r = await call("POST", url, headers=H, json={
            "binding_type": "attached", "attach_product": "rcf", "attach_ref": mine})
        assert r.status_code == 200, r.text
        # the same line on a second mailbox -> 409 (unique index)
        r = await call("POST", f"/v1/voicemail/mailboxes/{box2}/bindings", headers=H, json={
            "binding_type": "attached", "attach_product": "rcf", "attach_ref": mine})
        assert r.status_code == 409
        # even an admin cannot attach customer B's line to customer A's mailbox
        r = await call("POST", url, headers=admin_headers(), json={
            "binding_type": "attached", "attach_product": "rcf", "attach_ref": theirs})
        assert r.status_code == 403
    pg.run(go())


def test_voicemail_dedicated_binding_needs_an_assigned_number_and_release_frees_it(pg):
    async def go():
        a = await mk_customer("rcf", voicemail_enabled=True)
        ua = await mk_user(a)
        admin_id = await mk_user(None, "admin")
        H, A = bearer(ua, "user", a), bearer(admin_id, "admin", None)
        box = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        url = f"/v1/voicemail/mailboxes/{box}/bindings"

        # a number already reserved for the customer: pending, not bindable
        reserved = await mk_inventory(did(), a, "reserved", "voicemail")
        r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": reserved})
        assert r.status_code == 409 and r.json() == {"detail": "number_pending_approval"}

        # TENANT claim of an AVAILABLE number: it is RESERVED (pending an
        # admin), no binding is created, and the answer says so.
        number = await mk_inventory(did())
        r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": number})
        assert r.status_code == 409 and r.json() == {"detail": "number_pending_approval"}, r.text
        inv = await q1("SELECT * FROM did_inventory WHERE did = $1", number)
        assert (inv["status"], inv["customer_id"], inv["product_type"]) == ("reserved", a, "voicemail")
        assert inv["assigned_by"] == ua and str(box) in inv["notes"]
        assert not await q("SELECT 1 FROM voicemail_box_bindings WHERE did = $1", number)
        # FS routing resolves a mailbox only through a binding: there is none
        from routers.voicemail import _resolve_mailbox_for_ingest
        assert await _resolve_mailbox_for_ingest({"to_did": number}) is None

        # asking again is idempotent: same answer, nothing more reserved
        r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": number})
        assert r.status_code == 409 and r.json() == {"detail": "number_pending_approval"}
        assert (await q1("SELECT COUNT(*) AS n FROM did_inventory WHERE customer_id = $1 AND status = 'reserved'", a))["n"] == 2

        # another customer cannot take the pending number
        b = await mk_customer("rcf", voicemail_enabled=True)
        ub = await mk_user(b)
        box_b = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", b))["id"]
        r = await call("POST", f"/v1/voicemail/mailboxes/{box_b}/bindings", headers=bearer(ub, "user", b),
                       json={"binding_type": "dedicated_did", "did": number})
        assert r.status_code == 403

        # an administrator approves -> the SAME request now creates the binding
        r = await call("POST", f"/v1/numbers/{number}/assign", headers=A,
                       json={"customer_id": a, "product_type": "voicemail"})
        assert r.status_code == 200, r.text
        r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": number})
        assert r.status_code == 200, r.text
        binding = r.json()["id"]
        assert (await _resolve_mailbox_for_ingest({"to_did": number}))["id"] == box

        # deleting the binding gives the number back, in the same transaction
        r = await call("DELETE", f"{url}/{binding}", headers=H)
        assert r.status_code == 200
        inv = await q1("SELECT * FROM did_inventory WHERE did = $1", number)
        assert (inv["status"], inv["customer_id"], inv["product_type"], inv["product_ref_id"]) == \
            ("available", None, None, None)
        assert not await q("SELECT 1 FROM voicemail_box_bindings WHERE id = $1", binding)

        # a platform ADMIN keeps immediate assignment + bind
        number2 = await mk_inventory(did())
        r = await call("POST", url, headers=A, json={"binding_type": "dedicated_did", "did": number2})
        assert r.status_code == 200, r.text
        inv = await q1("SELECT * FROM did_inventory WHERE did = $1", number2)
        assert (inv["status"], inv["customer_id"], inv["product_type"], inv["product_ref_id"]) == \
            ("assigned", a, "voicemail", r.json()["id"])

        # deleting the MAILBOX releases its numbers too
        r = await call("DELETE", f"/v1/voicemail/mailboxes/{box}", headers=H)
        assert r.status_code == 200
        inv = await q1("SELECT status, customer_id FROM did_inventory WHERE did = $1", number2)
        assert (inv["status"], inv["customer_id"]) == ("available", None)
        assert not await q("SELECT 1 FROM voicemail_box_bindings WHERE mailbox_id = $1", box)
        assert (await q1("SELECT status FROM voicemail_boxes WHERE id = $1", box))["status"] == "deleted"

        # a number another product of the customer holds is NOT released by a binding delete
        box2 = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        rcf_number = await mk_inventory(did(), a, "assigned", "rcf")
        r = await call("POST", f"/v1/voicemail/mailboxes/{box2}/bindings", headers=H,
                       json={"binding_type": "dedicated_did", "did": rcf_number})
        assert r.status_code == 200
        await call("DELETE", f"/v1/voicemail/mailboxes/{box2}/bindings/{r.json()['id']}", headers=H)
        inv = await q1("SELECT status, customer_id, product_type FROM did_inventory WHERE did = $1", rcf_number)
        assert (inv["status"], inv["customer_id"], inv["product_type"]) == ("assigned", a, "rcf")
    pg.run(go())


def test_voicemail_number_claim_counts_toward_the_request_cap(pg):
    """A tenant's voicemail claim and POST /numbers/{did}/request share ONE
    cap of 5 pending numbers per customer."""
    async def go():
        a = await mk_customer("rcf", voicemail_enabled=True)
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        box = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", a))["id"]
        url = f"/v1/voicemail/mailboxes/{box}/bindings"
        numbers = [await mk_inventory(did()) for _ in range(7)]
        for n in numbers[:3]:
            r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": n})
            assert r.status_code == 409 and r.json()["detail"] == "number_pending_approval"
        for n in numbers[3:5]:
            r = await call("POST", f"/v1/numbers/{n}/request", headers=H, json={"product_type": "rcf"})
            assert r.status_code == 200
        # the 6th, by either route: 429, and the number stays available
        r = await call("POST", url, headers=H, json={"binding_type": "dedicated_did", "did": numbers[5]})
        assert r.status_code == 429, r.text
        r = await call("POST", f"/v1/numbers/{numbers[6]}/request", headers=H, json={"product_type": "voicemail"})
        assert r.status_code == 429
        rows = await q("SELECT status FROM did_inventory WHERE did = ANY($1::text[])", numbers[5:])
        assert {r["status"] for r in rows} == {"available"}
        assert not await q("SELECT 1 FROM voicemail_box_bindings WHERE mailbox_id = $1", box)
        # a customer without the voicemail entitlement cannot reserve this way
        c = await mk_customer("rcf")
        uc = await mk_user(c)
        box_c = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", c))["id"]
        free = await mk_inventory(did())
        r = await call("POST", f"/v1/voicemail/mailboxes/{box_c}/bindings", headers=bearer(uc, "user", c),
                       json={"binding_type": "dedicated_did", "did": free})
        assert r.status_code == 403
        assert (await q1("SELECT status FROM did_inventory WHERE did = $1", free))["status"] == "available"
        # a readonly login cannot reserve
        v = await mk_customer("rcf", voicemail_enabled=True)
        uv = await mk_user(v)
        box_v = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", v))["id"]
        r = await call("POST", f"/v1/voicemail/mailboxes/{box_v}/bindings", headers=bearer(uv, "readonly", v),
                       json={"binding_type": "dedicated_did", "did": free})
        assert r.status_code == 403
        assert (await q1("SELECT status FROM did_inventory WHERE did = $1", free))["status"] == "available"
    pg.run(go())


def test_my_numbers_reports_release_requests_with_and_without_the_column(pg):
    from routers import number_inventory as ni

    def reset_probe():
        ni._release_columns.update(present=False, checked_at=0.0)

    async def setup():
        a = await mk_customer("rcf")
        ua = await mk_user(a)
        inv_number = await mk_inventory(did(), a, "assigned", "rcf")
        legacy = did()                                  # product row with no inventory row
        await ex("INSERT INTO rcf_numbers (did, customer_id, forward_to) VALUES ($1, $2, '+16175550001'), "
                 "($3, $2, '+16175550002')", inv_number, a, legacy)
        return a, ua, inv_number, legacy
    a, ua, inv_number, legacy = pg.run(setup())
    H = bearer(ua, "user", a)

    async def my():
        r = await call("GET", "/v1/numbers/my", headers=H)
        assert r.status_code == 200, r.text
        rows = {n["did"]: n for n in r.json()}
        assert set(rows) == {inv_number, legacy}
        assert all("release_requested_at" in n for n in rows.values())      # stable shape
        return rows

    reset_probe()
    rows = pg.run(my())
    assert rows[inv_number]["release_requested_at"] is None and rows[legacy]["release_requested_at"] is None

    async def request_release():
        r = await call("POST", f"/v1/numbers/{inv_number}/release-request", headers=H)
        assert r.status_code == 202
        return r.json()["release_requested_at"]
    stamp = pg.run(request_release())
    rows = pg.run(my())
    assert rows[inv_number]["release_requested_at"] == stamp and stamp is not None
    assert rows[legacy]["release_requested_at"] is None
    # the admin view of "my numbers" carries it too
    async def admin_my():
        r = await call("GET", "/v1/numbers/my", headers=admin_headers())
        assert r.status_code == 200
        return {n["did"]: n for n in r.json()}
    assert pg.run(admin_my())[inv_number]["release_requested_at"] == stamp

    # a database WITHOUT init/46: /my keeps working, the key is null
    pg.pg.psql("DROP INDEX IF EXISTS idx_did_inv_release_requested; "
               "ALTER TABLE did_inventory DROP COLUMN release_requested_at, "
               "DROP COLUMN release_requested_by;")
    try:
        reset_probe()
        rows = pg.run(my())
        assert rows[inv_number]["release_requested_at"] is None
        assert pg.run(admin_my())[inv_number]["release_requested_at"] is None

        async def release_unavailable():
            return (await call("POST", f"/v1/numbers/{inv_number}/release-request", headers=H)).status_code
        assert pg.run(release_unavailable()) == 503
    finally:
        # the owner applies the script by hand; no API restart is needed
        pg.pg.apply_init_file(pg_harness.INIT_DIR / "46_did_release_request.sql")
        reset_probe()
    assert pg.run(request_release()) is not None
    assert pg.run(my())[inv_number]["release_requested_at"] is not None


def test_mailbox_user_and_extension_must_belong_to_the_customer(pg, monkeypatch):
    async def go():
        from services import voicemail_crypto as vmc

        class FakeKms:
            name = "local"

            def configured(self):
                return True

            async def create_customer_kek(self, customer_id, mailbox_id=None):
                return f"kek-{customer_id}-{mailbox_id}"
        monkeypatch.setattr(vmc, "get_kms_provider", lambda *a, **k: FakeKms())

        a = await mk_customer("ucaas", voicemail_enabled=True)
        b = await mk_customer("ucaas", voicemail_enabled=True)
        ua, ub = await mk_user(a), await mk_user(b)
        ext_b = (await q1("INSERT INTO extensions (extension, customer_id) VALUES ('4001', $1) RETURNING id", b))["id"]
        ext_a = (await q1("INSERT INTO extensions (extension, customer_id) VALUES ('4001', $1) RETURNING id", a))["id"]
        H = bearer(ua, "user", a)
        r = await call("POST", "/v1/voicemail/mailboxes", headers=H, json={"user_id": ub})
        assert r.status_code == 400, r.text
        r = await call("POST", "/v1/voicemail/mailboxes", headers=H, json={"extension_id": ext_b})
        assert r.status_code == 400
        r = await call("POST", "/v1/voicemail/mailboxes", headers=H,
                       json={"user_id": ua, "extension_id": ext_a, "label": "Mine"})
        assert r.status_code == 200, r.text
        box = r.json()["id"]
        r = await call("PUT", f"/v1/voicemail/mailboxes/{box}", headers=H, json={"user_id": ub})
        assert r.status_code == 400
        r = await call("PUT", f"/v1/voicemail/mailboxes/{box}", headers=H, json={"extension_id": ext_b})
        assert r.status_code == 400
        assert (await q1("SELECT user_id FROM voicemail_boxes WHERE id = $1", box))["user_id"] == ua
    pg.run(go())


def test_personal_mailbox_is_private_from_colleagues(pg):
    async def go():
        cid = await mk_customer("ucaas", voicemail_enabled=True)
        other = await mk_customer("ucaas", voicemail_enabled=True)
        alice, bob, eve = await mk_user(cid), await mk_user(cid), await mk_user(other)
        personal = (await q1("INSERT INTO voicemail_boxes (customer_id, user_id) VALUES ($1, $2) RETURNING id", cid, alice))["id"]
        shared = (await q1("INSERT INTO voicemail_boxes (customer_id) VALUES ($1) RETURNING id", cid))["id"]
        m_personal = (await q1("INSERT INTO voicemails (mailbox_id, caller_id, deleted_at) VALUES ($1, '+16175550001', NOW()) RETURNING id", personal))["id"]
        m_shared = (await q1("INSERT INTO voicemails (mailbox_id, caller_id) VALUES ($1, '+16175550002') RETURNING id", shared))["id"]
        A, B, E = bearer(alice, "user", cid), bearer(bob, "user", cid), bearer(eve, "user", other)

        # the owner and a platform admin can read the personal mailbox's message
        for headers in (A, admin_headers()):
            assert (await call("GET", f"/v1/voicemail/messages/{m_personal}", headers=headers)).status_code == 200
        # a colleague (and another customer) cannot: 404 on every message action
        for headers in (B, E):
            for method, path in (
                    ("GET", f"/v1/voicemail/messages/{m_personal}"),
                    ("PUT", f"/v1/voicemail/messages/{m_personal}/read"),
                    ("PUT", f"/v1/voicemail/messages/{m_personal}/save"),
                    ("POST", f"/v1/voicemail/messages/{m_personal}/playback-token"),
                    ("PUT", f"/v1/voicemail/messages/{m_personal}/restore"),
                    ("DELETE", f"/v1/voicemail/messages/{m_personal}"),
                    ("DELETE", f"/v1/voicemail/messages/{m_personal}/purge"),
                    ("GET", f"/v1/voicemail/mailboxes/{personal}/messages"),
                    ("GET", f"/v1/voicemail/mailboxes/{personal}/messages/count")):
                r = await call(method, path, headers=headers)
                assert r.status_code == 404, (method, path, r.status_code)
            r = await call("PUT", f"/v1/voicemail/mailboxes/{personal}/pin", headers=headers,
                           json={"pin": "123456"})
            assert r.status_code == 404
        assert await q1("SELECT 1 FROM voicemails WHERE id = $1", m_personal)       # not purged
        assert (await q1("SELECT pin_hash FROM voicemail_boxes WHERE id = $1", personal))["pin_hash"] is None

        # a SHARED mailbox is open to the whole customer (not to another customer)
        assert (await call("GET", f"/v1/voicemail/messages/{m_shared}", headers=B)).status_code == 200
        assert (await call("GET", f"/v1/voicemail/messages/{m_shared}", headers=E)).status_code == 404
        r = await call("PUT", f"/v1/voicemail/mailboxes/{shared}/pin", headers=B, json={"pin": "123456"})
        assert r.status_code == 200
        # the owner resets their own PIN; a readonly login cannot
        r = await call("PUT", f"/v1/voicemail/mailboxes/{personal}/pin", headers=A, json={"pin": "654321"})
        assert r.status_code == 200
        r = await call("PUT", f"/v1/voicemail/mailboxes/{personal}/pin",
                       headers=bearer(alice, "readonly", cid), json={"pin": "654321"})
        assert r.status_code == 403
        # playback token: typed vm_play, minted only for an accessible message
        r = await call("POST", f"/v1/voicemail/messages/{m_personal}/playback-token", headers=A)
        assert r.status_code == 200
        token = r.json()["stream_url"].split("?t=")[1]
        from auth.security import decode_typed_token
        assert decode_typed_token(token, "vm_play")["id"] == m_personal
        assert (await call("GET", "/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401
    pg.run(go())


# ===========================================================================
# IVR / hosted flows
# ===========================================================================
_FLOW = {"nodes": [{"type": "say", "config": {"text": "Hello"}}]}


def test_ivr_update_repeats_the_did_ownership_check(pg):
    async def go():
        a, b = await mk_customer("api"), await mk_customer("api")
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        mine, mine2, theirs = did(), did(), did()
        await ex("INSERT INTO api_dids (customer_id, did, voice_url) VALUES "
                 "($1, $2, 'https://a.example/v'), ($1, $3, 'https://a.example/v2'), "
                 "($4, $5, 'https://b.example/v')", a, mine, mine2, b, theirs)

        r = await call("POST", "/v1/ivr", headers=H, json={
            "customer_id": b, "did": mine, "name": "Main", "flow_config": _FLOW})
        assert r.status_code == 200, r.text
        flow = r.json()
        assert flow["customer_id"] == a                                # body customer_id ignored
        hook = f"http://127.0.0.1:8088/ivr/webhook/{flow['id']}"
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", mine))["voice_url"] == hook

        # create with someone else's DID: refused
        r = await call("POST", "/v1/ivr", headers=H, json={
            "customer_id": a, "did": theirs, "name": "X", "flow_config": _FLOW})
        assert r.status_code == 403

        # UPDATE with someone else's DID: refused, and their number is untouched
        r = await call("PUT", f"/v1/ivr/{flow['id']}", headers=H, json={"did": theirs})
        assert r.status_code == 403, r.text
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", theirs))["voice_url"] == "https://b.example/v"
        assert (await q1("SELECT did FROM ivr_flows WHERE id = $1", flow["id"]))["did"] == mine

        # moving the flow to another own number repoints it and releases the old one
        r = await call("PUT", f"/v1/ivr/{flow['id']}", headers=H, json={"did": mine2})
        assert r.status_code == 200
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", mine2))["voice_url"] == hook
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", mine))["voice_url"] == ""

        # the helper itself is scoped to the flow's customer
        from routers.ivr import _update_did_voice_url
        await _update_did_voice_url(theirs, flow["id"], a)
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", theirs))["voice_url"] == "https://b.example/v"

        # another tenant cannot update or delete the flow
        ub = await mk_user(b)
        assert (await call("PUT", f"/v1/ivr/{flow['id']}", headers=bearer(ub, "user", b),
                           json={"name": "pwn"})).status_code == 404
        assert (await call("DELETE", f"/v1/ivr/{flow['id']}", headers=bearer(ub, "user", b))).status_code == 404

        # delete clears only this flow's webhook from the customer's own number
        assert (await call("DELETE", f"/v1/ivr/{flow['id']}", headers=H)).status_code == 200
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", mine2))["voice_url"] == ""
    pg.run(go())


def test_ivr_flow_validation_at_write_and_at_render(pg):
    async def go():
        a = await mk_customer("api")
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        owned = did()
        await mk_inventory(owned, a, "assigned", "api")
        bad = {"nodes": [{"type": "say", "config": {"text": "x ${destroy}"}}]}
        r = await call("POST", "/v1/ivr", headers=H, json={"customer_id": a, "name": "B", "flow_config": bad})
        assert r.status_code == 422 and "Invalid flow" in r.json()["detail"]
        spoof = {"nodes": [{"type": "dial", "config": {"number": "+16175550101", "callerId": "+19005550100"}}]}
        r = await call("POST", "/v1/ivr", headers=H, json={"customer_id": a, "name": "S", "flow_config": spoof})
        assert r.status_code == 422 and "assigned to this account" in r.json()["detail"]
        good = {"nodes": [{"type": "dial", "config": {"number": "+16175550101", "callerId": owned}}]}
        r = await call("POST", "/v1/ivr", headers=H, json={"customer_id": a, "name": "G", "flow_config": good})
        assert r.status_code == 200, r.text
        fid = r.json()["id"]
        r = await call("PUT", f"/v1/ivr/{fid}", headers=H, json={"flow_config": bad})
        assert r.status_code == 422

        fs = {"X-Ingest-Secret": INGEST_SECRET}
        r = await call("POST", f"/v1/ivr/webhook/{fid}", headers=fs)
        assert r.status_code == 200 and f'callerId="{owned}"' in r.text

        # the number is taken away later: the stored callerId is dropped at render
        await ex("UPDATE did_inventory SET customer_id = NULL, status = 'available' WHERE did = $1", owned)
        r = await call("POST", f"/v1/ivr/webhook/{fid}", headers=fs)
        assert r.status_code == 200 and "callerId" not in r.text and "<Number>" in r.text

        # a stored flow that predates validation is NOT rendered
        await ex("UPDATE ivr_flows SET flow_config = $1::jsonb WHERE id = $2", json.dumps(bad), fid)
        for method in ("POST", "GET"):
            r = await call(method, f"/v1/ivr/webhook/{fid}", headers=fs)
            assert r.status_code == 200 and "<Hangup" in r.text and "destroy" not in r.text
        r = await call("GET", f"/v1/ivr/{fid}/xml", headers=H)
        assert r.status_code == 422
    pg.run(go())


def test_legacy_webhook_urls_are_rewritten_once(pg, monkeypatch):
    async def go():
        from services import hosted_flows
        monkeypatch.setenv("FS_API_BASE_URL", "http://127.0.0.1:9911")
        a = await mk_customer("api")
        n1, n2, n3 = did(), did(), did()
        await ex("INSERT INTO api_dids (customer_id, did, voice_url) VALUES "
                 "($1, $2, 'http://api:8000/ivr/webhook/41'), "
                 "($1, $3, 'http://api:8000/ivr/webhook/42'), "
                 "($1, $4, 'https://customer.example/api:8000/ivr/webhook/1')", a, n1, n2, n3)
        assert await hosted_flows.rewrite_legacy_webhook_urls() == 2
        rows = {r["did"]: r["voice_url"] for r in await q(
            "SELECT did, voice_url FROM api_dids WHERE customer_id = $1", a)}
        assert rows[n1] == "http://127.0.0.1:9911/ivr/webhook/41"
        assert rows[n2] == "http://127.0.0.1:9911/ivr/webhook/42"
        assert rows[n3] == "https://customer.example/api:8000/ivr/webhook/1"     # a customer URL is untouched
        assert await hosted_flows.rewrite_legacy_webhook_urls() == 0             # idempotent
    pg.run(go())


def test_ai_agent_twiml_secret_only_on_the_fs_route(pg):
    async def go():
        a, b = await mk_customer("api"), await mk_customer("api")
        ua = await mk_user(a)
        aid = (await q1("INSERT INTO ai_agents (customer_id, name) VALUES ($1, 'Bot') RETURNING id", a))["id"]

        # REST: a tenant-readable body never contains the secret
        r = await call("GET", f"/v1/ai-agents/{aid}/runtime-config", headers=bearer(ua, "user", a))
        assert r.status_code == 200, r.text
        assert INGEST_SECRET not in r.text and "k=" not in r.json()["connect_twiml_template"]
        assert r.json()["voice_url"] == f"http://127.0.0.1:8088/ivr/webhook/ai-agent/{aid}"
        assert INGEST_SECRET not in (await call("GET", f"/v1/ai-agents/{aid}", headers=bearer(ua, "user", a))).text

        # FS-facing render (fetched with the ingest secret): embeds it
        fs = {"X-Ingest-Secret": INGEST_SECRET}
        r = await call("POST", f"/v1/ivr/webhook/ai-agent/{aid}", headers=fs,
                       data={"CallSid": "0f8fad5b-d9cb-469f-a165-70867728950e", "AccountSid": str(a)})
        assert r.status_code == 200 and f"k={INGEST_SECRET}" in r.text and "<Stream" in r.text
        # ... only for the agent's own customer, and never without the secret
        r = await call("POST", f"/v1/ivr/webhook/ai-agent/{aid}", headers=fs,
                       data={"CallSid": "0f8fad5b-d9cb-469f-a165-70867728950e", "AccountSid": str(b)})
        assert INGEST_SECRET not in r.text and "<Hangup" in r.text
        r = await call("POST", f"/v1/ivr/webhook/ai-agent/{aid}",
                       data={"CallSid": "x", "AccountSid": str(a)})
        assert r.status_code == 401 and INGEST_SECRET not in r.text

        # provider endpoints / key references: admin-only to set, hidden from tenants
        r = await call("PATCH", f"/v1/ai-agents/{aid}", headers=bearer(ua, "user", a),
                       json={"llm_base_url": "https://attacker.example/v1", "llm_api_key_ref": "OPENAI_API_KEY"})
        assert r.status_code == 403
        r = await call("PATCH", f"/v1/ai-agents/{aid}", headers=admin_headers(),
                       json={"llm_base_url": "http://llm.internal:8000/v1"})
        assert r.status_code == 200 and r.json()["llm_base_url"] == "http://llm.internal:8000/v1"
        r = await call("GET", f"/v1/ai-agents/{aid}", headers=bearer(ua, "user", a))
        assert r.json()["llm_base_url"] is None
    pg.run(go())


# ===========================================================================
# Numbers — request, reserved gate, release request, replica mode
# ===========================================================================
def test_number_request_reserves_and_reserved_numbers_cannot_be_used(pg):
    async def go():
        a = await mk_customer("hybrid", voicemail_enabled=True)
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        number = await mk_inventory(did())

        r = await call("POST", f"/v1/numbers/{number}/request", headers=H, json={"product_type": "api"})
        assert r.status_code == 200 and r.json()["status"] == "reserved"
        inv = await q1("SELECT status, customer_id FROM did_inventory WHERE did = $1", number)
        assert (inv["status"], inv["customer_id"]) == ("reserved", a)

        # a RESERVED number cannot be used by any product
        r = await call("POST", "/v1/api-dids", headers=H, json={
            "customer_id": a, "did": number, "voice_url": "https://example.com/v"})
        assert r.status_code == 409 and "pending approval" in r.json()["detail"]
        r = await call("POST", "/v1/rcf", headers=admin_headers(), json={
            "customer_id": a, "did": number, "forward_to": "+16175550001"})
        assert r.status_code == 409
        trunk = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", a))["id"]
        r = await call("POST", f"/v1/trunks/{trunk}/dids", headers=admin_headers(), json={"did": number})
        assert r.status_code == 409
        from services.number_ownership import customer_owns_number
        assert not await customer_owns_number(a, number)
        assert not await q("SELECT 1 FROM api_dids WHERE did = $1", number)
        assert not await q("SELECT 1 FROM rcf_numbers WHERE did = $1", number)

        # requesting it again / by someone else: not available (no owner leak)
        r = await call("POST", f"/v1/numbers/{number}/request", headers=H, json={"product_type": "api"})
        assert r.status_code == 409 and str(a) not in r.json()["detail"]

        # an administrator assigns it -> now it can be used
        admin_id = await mk_user(None, "admin")
        r = await call("POST", f"/v1/numbers/{number}/assign", headers=bearer(admin_id, "admin", None),
                       json={"customer_id": a, "product_type": "api"})
        assert r.status_code == 200, r.text
        r = await call("POST", "/v1/api-dids", headers=H, json={
            "customer_id": a, "did": number, "voice_url": "https://example.com/v"})
        assert r.status_code == 200, r.text
        assert await customer_owns_number(a, number)

        # another customer's assigned number / an unassigned one: refused
        b = await mk_customer("api")
        theirs = await mk_inventory(did(), b, "assigned", "api")
        free = await mk_inventory(did())
        for n in (theirs, free, did()):
            r = await call("POST", "/v1/api-dids", headers=H, json={
                "customer_id": a, "did": n, "voice_url": "https://example.com/v"})
            assert r.status_code == 403, (n, r.text)
    pg.run(go())


def test_number_request_cap_and_product_entitlement(pg):
    async def go():
        a = await mk_customer("rcf")
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        numbers = [await mk_inventory(did()) for _ in range(7)]
        # product the customer does not have -> 403
        for product in ("api", "trunk", "voicemail"):
            r = await call("POST", f"/v1/numbers/{numbers[0]}/request", headers=H, json={"product_type": product})
            assert r.status_code == 403 and r.json() == {"detail": "product_not_enabled"}, product
        r = await call("POST", f"/v1/numbers/{numbers[0]}/request", headers=H, json={"product_type": "ucaas"})
        assert r.status_code == 422
        for n in numbers[:5]:
            r = await call("POST", f"/v1/numbers/{n}/request", headers=H, json={"product_type": "rcf"})
            assert r.status_code == 200, r.text
        r = await call("POST", f"/v1/numbers/{numbers[5]}/request", headers=H, json={"product_type": "rcf"})
        assert r.status_code == 429
        assert (await q1("SELECT status FROM did_inventory WHERE did = $1", numbers[5]))["status"] == "available"
        # a readonly login cannot request
        r = await call("POST", f"/v1/numbers/{numbers[6]}/request",
                       headers=bearer(ua, "readonly", a), json={"product_type": "rcf"})
        assert r.status_code == 403
        # voicemail is requestable by a customer that has voicemail
        v = await mk_customer("rcf", voicemail_enabled=True)
        r = await call("POST", f"/v1/numbers/{numbers[6]}/request",
                       headers=bearer(await mk_user(v), "user", v), json={"product_type": "voicemail"})
        assert r.status_code == 200
    pg.run(go())


def test_number_release_request(pg):
    async def go():
        a, b = await mk_customer("rcf"), await mk_customer("rcf")
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        mine = await mk_inventory(did(), a, "assigned", "rcf")
        await ex("INSERT INTO rcf_numbers (did, customer_id, forward_to) VALUES ($1, $2, '+16175550001')", mine, a)
        theirs = await mk_inventory(did(), b, "assigned", "rcf")
        pending = await mk_inventory(did(), a, "reserved", "rcf")

        r = await call("POST", f"/v1/numbers/{mine}/release-request", headers=H)
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["status"] == "release_requested" and body["did"] == mine
        first = body["release_requested_at"]
        inv = await q1("SELECT * FROM did_inventory WHERE did = $1", mine)
        assert inv["status"] == "assigned" and inv["customer_id"] == a          # NOT unassigned
        assert inv["release_requested_by"] == ua and inv["release_requested_at"] is not None
        assert await q1("SELECT 1 FROM rcf_numbers WHERE did = $1", mine)       # still routes

        r = await call("POST", f"/v1/numbers/{mine}/release-request", headers=H)   # idempotent
        assert r.status_code == 202 and r.json()["release_requested_at"] == first

        for n in (theirs, pending, did()):
            assert (await call("POST", f"/v1/numbers/{n}/release-request", headers=H)).status_code == 404
        r = await call("POST", f"/v1/numbers/{mine}/release-request", headers=bearer(ua, "readonly", a))
        assert r.status_code == 403
        # the tenant still cannot unassign; the admin does, which clears the request
        assert (await call("POST", f"/v1/numbers/{mine}/unassign", headers=H)).status_code == 403
        r = await call("POST", f"/v1/numbers/{mine}/unassign", headers=admin_headers())
        assert r.status_code == 200
        inv = await q1("SELECT status, release_requested_at FROM did_inventory WHERE did = $1", mine)
        assert inv["status"] == "available" and inv["release_requested_at"] is None
    pg.run(go())


def test_replica_mode_reads_only_inventory_and_fails_closed(pg, monkeypatch):
    async def go():
        from db import database as db
        from routers import rcf as rcf_router
        a = await mk_customer("rcf")
        ua = await mk_user(a)
        mine = await mk_inventory(did(), a, "assigned", "rcf")
        await ex("INSERT INTO rcf_numbers (did, customer_id, forward_to) VALUES ($1, $2, '+16175550001')", mine, a)

        seen = []

        async def spy_all(query, *args):
            seen.append(query)
            async with db.pool.acquire() as conn:
                return await conn.fetch(query, *args)

        async def boom(query, *args):
            raise ConnectionError("replica unreachable")

        monkeypatch.setattr(db, "_inventory_is_separate", True)
        monkeypatch.setattr(db, "fetch_all_inventory", spy_all)

        # "my numbers" never goes to the replica (tenant tables live on the primary)
        r = await call("GET", "/v1/numbers/my", headers=bearer(ua, "user", a))
        assert r.status_code == 200 and [n["did"] for n in r.json()] == [mine]
        assert seen == []

        # the admin inventory reads did_inventory ONLY from the replica
        r = await call("GET", "/v1/numbers/inventory?limit=5", headers=admin_headers())
        assert r.status_code == 200 and all(i["customer_name"] is None for i in r.json()["items"])
        r = await call("GET", "/v1/numbers/available", headers=bearer(ua, "user", a))
        assert r.status_code == 200
        assert len(seen) == 2
        for query in seen:
            tables = set(re.findall(r"(?:FROM|JOIN)\s+([a-z_]+)", query, re.I))
            assert tables == {"did_inventory"}, tables

        # allocation guard: an unreachable inventory BLOCKS provisioning (503)
        monkeypatch.setattr(db, "fetch_one_inventory", boom)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            await rcf_router._enforce_allocation_guard(mine)
        assert exc.value.status_code == 503
        r = await call("POST", "/v1/rcf", headers=admin_headers(), json={
            "customer_id": a, "did": did(), "forward_to": "+16175550001"})
        assert r.status_code == 503
    pg.run(go())


# ===========================================================================
# Trunks
# ===========================================================================
def test_trunk_ip_global_uniqueness_and_delete_routes(pg):
    async def go():
        a, b = await mk_customer("trunk"), await mk_customer("trunk")
        ua, ub = await mk_user(a), await mk_user(b)
        HA, HB = bearer(ua, "user", a), bearer(ub, "user", b)
        ta = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", a))["id"]
        ta2 = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", a))["id"]
        tb = (await q1("INSERT INTO sip_trunks (customer_id, max_channels) VALUES ($1, 5) RETURNING id", b))["id"]

        r = await call("POST", f"/v1/trunks/{ta}/ips", headers=HA, json={"ip_address": "52.20.30.40"})
        assert r.status_code == 200, r.text
        for bad in ("10.0.0.9", "192.168.5.5", "127.0.0.1", "52.20.0.0/16", "nope"):
            r = await call("POST", f"/v1/trunks/{ta}/ips", headers=HA, json={"ip_address": bad})
            assert r.status_code == 422, (bad, r.text)
        # the same address on another customer's trunk -> 409, nothing leaked
        r = await call("POST", f"/v1/trunks/{tb}/ips", headers=HB, json={"ip_address": "52.20.30.40"})
        assert r.status_code == 409 and str(a) not in r.text and "customer" not in r.text.lower()
        # a range that CONTAINS another customer's address -> 409 too
        r = await call("POST", f"/v1/trunks/{tb}/ips", headers=HB, json={"ip_address": "52.20.30.0/24"})
        assert r.status_code == 409
        # the same address on the customer's own other trunk -> 409 (one trunk per address)
        r = await call("POST", f"/v1/trunks/{ta2}/ips", headers=HA, json={"ip_address": "52.20.30.40"})
        assert r.status_code == 409
        assert len(await q("SELECT 1 FROM trunk_auth_ips WHERE ip_address = '52.20.30.40'")) == 1
        # a carrier's signaling address is a platform range
        await ex("INSERT INTO carrier_gateways (gateway_name, display_name, sip_proxy) "
                 "VALUES ($1, 'Carrier X', '54.77.1.9')", f"cx{next(_seq)}")
        for value in ("54.77.1.9", "54.77.1.0/24"):
            r = await call("POST", f"/v1/trunks/{tb}/ips", headers=HB, json={"ip_address": value})
            assert r.status_code == 422, value
        # cross-tenant add -> 404
        r = await call("POST", f"/v1/trunks/{ta}/ips", headers=HB, json={"ip_address": "52.99.1.1"})
        assert r.status_code == 404

        # DID links: admin adds (assigned gate), owner or admin removes
        number = await mk_inventory(did(), a, "assigned", "trunk")
        r = await call("POST", f"/v1/trunks/{ta}/dids", headers=admin_headers(), json={"did": number})
        assert r.status_code == 200, r.text
        did_id = r.json()["id"]
        r = await call("POST", f"/v1/trunks/{ta}/dids", headers=admin_headers(),
                       json={"did": await mk_inventory(did(), b, "assigned", "trunk")})
        assert r.status_code == 403
        assert (await call("DELETE", f"/v1/trunks/{ta}/dids/{did_id}", headers=HB)).status_code == 404
        assert (await call("DELETE", f"/v1/trunks/{ta}/dids/{did_id}",
                           headers=bearer(ua, "readonly", a))).status_code == 403
        r = await call("DELETE", f"/v1/trunks/{ta}/dids/{did_id}", headers=HA)
        assert r.status_code == 204 and r.content == b""
        assert (await call("DELETE", f"/v1/trunks/{ta}/dids/{did_id}", headers=HA)).status_code == 404
        inv = await q1("SELECT status, customer_id FROM did_inventory WHERE did = $1", number)
        assert (inv["status"], inv["customer_id"]) == ("assigned", a)       # the number stays theirs

        # delete trunk: owner (writer) or admin; IPs + DID links go in one transaction
        await ex("INSERT INTO trunk_dids (trunk_id, did) VALUES ($1, $2)", ta, number)
        assert (await call("DELETE", f"/v1/trunks/{ta}", headers=HB)).status_code == 404
        assert (await call("DELETE", f"/v1/trunks/{ta}", headers=bearer(ua, "readonly", a))).status_code == 403
        r = await call("DELETE", f"/v1/trunks/{ta}", headers=HA)
        assert r.status_code == 204 and r.content == b""
        assert not await q("SELECT 1 FROM sip_trunks WHERE id = $1", ta)
        assert not await q("SELECT 1 FROM trunk_auth_ips WHERE trunk_id = $1", ta)
        assert not await q("SELECT 1 FROM trunk_dids WHERE trunk_id = $1", ta)
        assert (await call("DELETE", f"/v1/trunks/{ta}", headers=HA)).status_code == 404
        assert (await call("DELETE", f"/v1/trunks/{tb}", headers=admin_headers())).status_code == 204
        # the freed address can be used again
        r = await call("POST", f"/v1/trunks/{ta2}/ips", headers=HA, json={"ip_address": "52.20.30.40"})
        assert r.status_code == 200
    pg.run(go())


# ===========================================================================
# Customer CPS tier
# ===========================================================================
def test_customer_tier_routes(pg):
    async def go():
        cid = await mk_customer("hybrid")
        tiers = {r["name"]: r["id"] for r in await q("SELECT id, name FROM cps_tiers")}
        A = admin_headers()
        r = await call("GET", f"/v1/customers/{cid}/tier", headers=A)
        assert r.status_code == 200 and set(r.json()) == {"trunk_tier", "api_tier"}
        ref = (await call("GET", f"/v1/tiers/{tiers['api_premium']}", headers=A)).json()

        before = (await q1("SELECT COUNT(*) AS n FROM cps_tier_changes WHERE customer_id = $1", cid))["n"]
        r = await call("PUT", f"/v1/customers/{cid}/tier", headers=A,
                       json={"tier_type": "api", "tier_id": tiers["api_premium"]})
        assert r.status_code == 200, r.text
        assert r.json()["api_tier"] == ref                       # the object GET /tiers/{id} returns
        assert set(r.json()) == {"trunk_tier", "api_tier"}
        changes = await q("SELECT * FROM cps_tier_changes WHERE customer_id = $1 ORDER BY id", cid)
        assert len(changes) == before + 1                        # exactly one row for the change
        assert changes[-1]["tier_type"] == "api" and changes[-1]["new_tier_id"] == tiers["api_premium"]
        # same value again: no new row
        await call("PUT", f"/v1/customers/{cid}/tier", headers=A,
                   json={"tier_type": "api", "tier_id": tiers["api_premium"]})
        assert (await q1("SELECT COUNT(*) AS n FROM cps_tier_changes WHERE customer_id = $1", cid))["n"] == before + 1

        # wrong kind of tier / unknown tier / bad type
        r = await call("PUT", f"/v1/customers/{cid}/tier", headers=A,
                       json={"tier_type": "trunk", "tier_id": tiers["api_basic"]})
        assert r.status_code == 422
        r = await call("PUT", f"/v1/customers/{cid}/tier", headers=A, json={"tier_type": "api", "tier_id": 999999})
        assert r.status_code == 404
        r = await call("PUT", f"/v1/customers/{cid}/tier", headers=A, json={"tier_type": "rcf", "tier_id": 1})
        assert r.status_code == 422

        # DELETE -> 204, the tier is null, and the removal is logged
        r = await call("DELETE", f"/v1/customers/{cid}/tier?tier_type=api", headers=A)
        assert r.status_code == 204 and r.content == b""
        assert (await call("GET", f"/v1/customers/{cid}/tier", headers=A)).json()["api_tier"] is None
        last = (await q("SELECT * FROM cps_tier_changes WHERE customer_id = $1 ORDER BY id", cid))[-1]
        assert last["new_tier_id"] is None and last["old_tier_id"] == tiers["api_premium"]
        assert (await call("DELETE", f"/v1/customers/{cid}/tier?tier_type=bogus", headers=A)).status_code == 422
        assert (await call("GET", "/v1/customers/99999999/tier", headers=A)).status_code == 404

        # admin-only
        uid = await mk_user(cid)
        for method, path, body in (("GET", f"/v1/customers/{cid}/tier", None),
                                   ("PUT", f"/v1/customers/{cid}/tier", {"tier_type": "api", "tier_id": 2}),
                                   ("DELETE", f"/v1/customers/{cid}/tier?tier_type=api", None)):
            r = await call(method, path, headers=bearer(uid, "user", cid), json=body)
            assert r.status_code == 403, (method, r.text)
    pg.run(go())


# ===========================================================================
# Calls — checks before originate
# ===========================================================================
def test_call_origination_gates(pg, monkeypatch):
    from routers import calls as calls_router
    originated = []

    async def fake_originate(**kw):
        originated.append(kw)
        return True
    monkeypatch.setattr(calls_router, "originate_call", fake_originate)

    async def go():
        a = await mk_customer("api", balance=0, credit_limit=0)
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        src, second = did(), did()
        await mk_inventory(src, a, "assigned", "api")
        await mk_inventory(second, a, "assigned", "api")
        await ex("INSERT INTO api_dids (customer_id, did, voice_url) VALUES ($1, $2, 'https://a.example/voice')", a, src)
        body = {"from_did": src, "to": "+16175550101"}

        # no balance, no credit -> 402 BEFORE originate
        r = await call("POST", "/v1/calls", headers=H, json=body)
        assert r.status_code == 402 and originated == []
        await ex("UPDATE customers SET credit_limit = 5 WHERE id = $1", a)

        # international without the flag -> 403 BEFORE originate
        r = await call("POST", "/v1/calls", headers=H, json={**body, "to": "+442071234567"})
        assert r.status_code == 403 and originated == []

        # caller_id must be a number assigned to the customer
        b = await mk_customer("api")
        theirs = await mk_inventory(did(), b, "assigned", "api")
        r = await call("POST", "/v1/calls", headers=H, json={**body, "caller_id": theirs})
        assert r.status_code == 403 and originated == []
        r = await call("POST", "/v1/calls", headers=H, json={**body, "caller_id": "+19005550100"})
        assert r.status_code == 403 and originated == []

        # a tenant webhook_url may not point at the platform or a private host
        for bad in ("http://127.0.0.1:8088/voicemail/pin/verify", "http://10.0.0.8/x"):
            r = await call("POST", "/v1/calls", headers=H, json={**body, "webhook_url": bad})
            assert r.status_code == 422 and originated == [], bad

        # a stored voice_url that predates validation is refused at use time
        await ex("UPDATE api_dids SET voice_url = 'https://a.example/v,x=1' WHERE did = $1", src)
        r = await call("POST", "/v1/calls", headers=H, json=body)
        assert r.status_code == 422 and originated == []
        await ex("UPDATE api_dids SET voice_url = 'https://a.example/voice' WHERE did = $1", src)

        # all gates pass
        r = await call("POST", "/v1/calls", headers=H, json={**body, "caller_id": second})
        assert r.status_code == 200, r.text
        assert len(originated) == 1
        assert originated[0]["from_did"] == second and originated[0]["webhook_url"] == "https://a.example/voice"
        assert r.json()["from"] == second

        # international with the flag
        await ex("UPDATE customers SET international_calling_enabled = true WHERE id = $1", a)
        r = await call("POST", "/v1/calls", headers=H, json={**body, "to": "+442071234567"})
        assert r.status_code == 200 and len(originated) == 2

        # another tenant cannot originate from this DID; readonly cannot at all
        ub = await mk_user(b)
        assert (await call("POST", "/v1/calls", headers=bearer(ub, "user", b), json=body)).status_code == 404
        assert (await call("POST", "/v1/calls", headers=bearer(ua, "readonly", a), json=body)).status_code == 403
    pg.run(go())


# ===========================================================================
# Conferences
# ===========================================================================
def test_conference_customer_scope_and_pins(pg):
    async def go():
        a, b = await mk_customer("ucaas"), await mk_customer("ucaas")
        creator, member = await mk_user(a), await mk_user(a)
        HC, HM = bearer(creator, "user", a), bearer(member, "user", a)

        r = await call("POST", "/v1/conferences", headers=HC, json={
            "name": "Standup", "customer_id": b, "pin": "4321", "moderator_pin": "987654"})
        assert r.status_code == 201, r.text
        conf = r.json()
        assert conf["customer_id"] == a                           # body customer_id ignored
        assert "pin" not in conf and conf["has_pin"] is True
        # a non-admin whose token has no customer cannot borrow one from the body
        r = await call("POST", "/v1/conferences", headers=bearer(creator, "user", None),
                       json={"name": "X", "customer_id": b})
        assert r.status_code == 403
        assert not await q("SELECT 1 FROM conferences WHERE customer_id = $1", b)

        url = f"/v1/conferences/{conf['id']}"
        mod_view = (await call("GET", url, headers=HC)).json()
        assert mod_view["pin"] == "4321" and mod_view["moderator_pin"] == "987654"
        plain = await call("GET", url, headers=HM)
        assert plain.status_code == 200
        assert "pin" not in plain.json() and "moderator_pin" not in plain.json()
        assert plain.json()["has_pin"] is True and plain.json()["has_moderator_pin"] is True
        assert "4321" not in plain.text and "987654" not in plain.text
        join = await call("GET", f"{url}/join", headers=HM)
        assert "4321" not in join.text and "987654" not in join.text
        listing = await call("GET", "/v1/conferences", headers=HM)
        assert "987654" not in listing.text

        # a non-moderator cannot change the PINs; a moderator-role participant can read them
        r = await call("PUT", url, headers=HM, json={"moderator_pin": "111111"})
        assert r.status_code == 403
        await ex("INSERT INTO conference_participants (conference_id, user_id, role) VALUES ($1, $2, 'moderator')",
                 conf["id"], member)
        assert (await call("GET", url, headers=HM)).json()["moderator_pin"] == "987654"

        # member ids are digits only (no ESL argument injection)
        for bad in ("1%20all", "all", "1;x"):
            r = await call("POST", f"{url}/kick/{bad}", headers=HC)
            assert r.status_code == 400, bad
            r = await call("POST", f"{url}/mute/{bad}", headers=HC, json={"mute": True})
            assert r.status_code == 400, bad
        # the live view reports the real recording state (none here)
        live = (await call("GET", f"{url}/live", headers=HC)).json()
        assert live["recording"] is False
    pg.run(go())


# ===========================================================================
# CDR redaction, end to end
# ===========================================================================
def test_tenant_cdr_responses_are_redacted(pg):
    forbidden = {"carrier_cost", "margin", "rate_per_min", "total_cost", "carrier_used",
                 "network_addr", "freeswitch_node", "fraud_score"}

    async def go():
        a = await mk_customer("api")
        ua = await mk_user(a)
        uuid = f"cdr-{next(_seq)}"
        await ex(
            """INSERT INTO cdrs (uuid, customer_id, product_type, direction, caller_id, destination,
                                 start_time, end_time, duration_ms, billable_ms, rate_per_min,
                                 total_cost, carrier_cost, margin, carrier_used, network_addr,
                                 freeswitch_node, fraud_score, traffic_grade, sbc_id)
               VALUES ($1, $2, 'api', 'outbound', '+16175550100', '+16175550101',
                       NOW() - INTERVAL '5 minutes', NOW(), 60000, 60000, 0.0123,
                       0.0456, 0.0111, 0.0345, 'carrier-secret-name', '203.0.113.77',
                       'fs-node-secret', 7, 'premium', 'sbc-secret')""",
            uuid, a)
        T, A = bearer(ua, "user", a), admin_headers()

        for path, pick in ((f"/v1/cdrs?customer_id={a}", lambda j: j["cdrs"][0]),
                           (f"/v1/cdrs/{uuid}", lambda j: j)):
            tenant = await call("GET", path, headers=T)
            assert tenant.status_code == 200, tenant.text
            row = pick(tenant.json())
            assert not (set(row) & forbidden), set(row) & forbidden
            assert row["uuid"] == uuid and row["duration_seconds"] == 60.0
            for secret in ("carrier-secret-name", "203.0.113.77", "fs-node-secret", "sbc-secret", "premium"):
                assert secret not in tenant.text
            admin = pick((await call("GET", path, headers=A)).json())
            assert admin["carrier_used"] == "carrier-secret-name" and admin["network_addr"] == "203.0.113.77"
            assert float(admin["total_cost"]) == pytest.approx(0.0456)

        for group in ("day", "hour", "destination"):
            t = await call("GET", f"/v1/cdrs/summary?group_by={group}", headers=T)
            assert t.status_code == 200 and t.json()["summary"]
            assert all("total_cost" not in r for r in t.json()["summary"])
            adm = await call("GET", f"/v1/cdrs/summary?group_by={group}&customer_id={a}", headers=A)
            assert all("total_cost" in r for r in adm.json()["summary"])

        # customer-joined rows: no internal routing grade for tenants
        number = did()
        await mk_inventory(number, a, "assigned", "api")
        await ex("INSERT INTO api_dids (customer_id, did, voice_url) VALUES ($1, $2, 'https://a.example/v')", a, number)
        t = await call("GET", f"/v1/api-dids/{number}", headers=T)
        assert t.status_code == 200 and "traffic_grade" not in t.json()
        assert "traffic_grade" in (await call("GET", f"/v1/api-dids/{number}", headers=A)).json()
    pg.run(go())


# ===========================================================================
# Recordings playback token
# ===========================================================================
def test_recording_playback_token_flow(pg, monkeypatch):
    from services import storage
    audio = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64
    monkeypatch.setattr(storage, "get_bytes", lambda bucket, key: audio)

    async def go():
        a, b = await mk_customer("ucaas"), await mk_customer("ucaas")
        ua, ub = await mk_user(a), await mk_user(b)
        ra = (await q1("INSERT INTO recordings (customer_id, recording_uuid, object_key, bucket) "
                       "VALUES ($1, $2, 'c/rec/a.wav', 'voip-recordings') RETURNING id", a, f"r{next(_seq)}"))["id"]
        rb = (await q1("INSERT INTO recordings (customer_id, recording_uuid, object_key, bucket) "
                       "VALUES ($1, $2, 'c/rec/b.wav', 'voip-recordings') RETURNING id", b, f"r{next(_seq)}"))["id"]

        r = await call("POST", f"/v1/recordings/{ra}/playback-token", headers=bearer(ua, "user", a))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["expires_in"] == 120
        assert body["stream_url"].startswith(f"/recordings/{ra}/stream?t=")
        token = body["stream_url"].split("?t=")[1]

        # the <audio src> request carries NO Authorization header
        s = await call("GET", body["stream_url"])
        assert s.status_code == 200 and s.content == audio
        assert s.headers["content-type"] == "audio/wav" and s.headers["cache-control"] == "no-store"
        s = await call("GET", f"/v1/recordings/{ra}/stream?t={token}", headers={"Range": "bytes=0-3"})
        assert s.status_code == 206 and s.content == b"RIFF"

        # the token is for ONE recording of ONE customer, and is not a session
        assert (await call("GET", f"/recordings/{rb}/stream?t={token}")).status_code == 401
        assert (await call("GET", "/v1/recordings", headers={"Authorization": f"Bearer {token}"})).status_code == 401
        await ex("UPDATE recordings SET customer_id = $1 WHERE id = $2", b, ra)     # moved to another customer
        assert (await call("GET", body["stream_url"])).status_code == 401
        await ex("UPDATE recordings SET customer_id = $1 WHERE id = $2", a, ra)

        # a token can only be minted for a recording the caller may see
        assert (await call("POST", f"/v1/recordings/{rb}/playback-token",
                           headers=bearer(ua, "user", a))).status_code == 404
        # a readonly login may PLAY (read-like POST) but not erase
        ro = bearer(ua, "readonly", a)
        assert (await call("POST", f"/v1/recordings/{ra}/playback-token", headers=ro)).status_code == 200
        assert (await call("DELETE", f"/v1/recordings/{ra}", headers=ro)).status_code == 403
        assert (await call("GET", f"/v1/recordings/{rb}/stream", headers=bearer(ub, "user", b))).status_code == 200
    pg.run(go())


# ===========================================================================
# Payments demo, chat upload
# ===========================================================================
def test_payment_mutations_are_admin_or_demo_customer_only(pg, monkeypatch):
    monkeypatch.setenv("PAYMENTS_DEMO_MODE", "true")

    async def go():
        real = await mk_customer("api")
        demo = await mk_customer("api", is_demo=True)
        ur, ud = await mk_user(real), await mk_user(demo)
        R, D = bearer(ur, "user", real), bearer(ud, "user", demo)
        assert (await call("GET", "/v1/payments/status", headers=R)).json() == {"demo_mode": True, "can_mutate": False}
        assert (await call("GET", "/v1/payments/status", headers=D)).json() == {"demo_mode": True, "can_mutate": True}

        for method, path, body in (
                ("POST", "/v1/payments/setup-intent", {}),
                ("POST", "/v1/payments/methods", {}),
                ("DELETE", "/v1/payments/methods/1", None),
                ("POST", "/v1/payments/topup", {"amount": 50, "rail": "card"}),
                ("PUT", "/v1/payments/auto-recharge", {"enabled": True}),
                ("GET", "/v1/payments/demo/metered", None),
                ("POST", "/v1/payments/mpp/sessions", {"spend_limit": 5}),
                ("POST", "/v1/payments/mpp/sessions/1/charge", {"amount": 1})):
            r = await call(method, path, headers=R, json=body)
            assert r.status_code == 403, (method, path, r.status_code, r.text[:120])
        assert float((await q1("SELECT balance FROM customers WHERE id = $1", real))["balance"]) == 0.0
        assert not await q("SELECT 1 FROM ledger_entries WHERE customer_id = $1", real)

        # a demo customer's own login may top up its (simulated) balance
        r = await call("POST", "/v1/payments/topup", headers=D, json={"amount": 50, "rail": "card"})
        assert r.status_code == 200, r.text
        assert float((await q1("SELECT balance FROM customers WHERE id = $1", demo))["balance"]) == 50.0
        # reads stay tenant-scoped and open
        assert (await call("GET", "/v1/payments/methods", headers=R)).status_code == 200
    pg.run(go())


def test_chat_upload_message_must_belong_to_the_conversation(pg):
    async def go():
        a = await mk_customer("ucaas")
        alice, bob = await mk_user(a), await mk_user(a)
        conv1 = (await q1("INSERT INTO chat_conversations (customer_id, type) VALUES ($1, 'direct') RETURNING id", a))["id"]
        conv2 = (await q1("INSERT INTO chat_conversations (customer_id, type) VALUES ($1, 'direct') RETURNING id", a))["id"]
        for conv, users in ((conv1, (alice, bob)), (conv2, (bob,))):
            for u in users:
                await ex("INSERT INTO chat_participants (conversation_id, user_id) VALUES ($1, $2)", conv, u)
        foreign = (await q1("INSERT INTO chat_messages (conversation_id, sender_id, content) VALUES ($1, $2, 'secret') RETURNING id", conv2, bob))["id"]
        bobs = (await q1("INSERT INTO chat_messages (conversation_id, sender_id, content) VALUES ($1, $2, 'hi') RETURNING id", conv1, bob))["id"]
        files = {"file": ("note.txt", b"hello", "text/plain")}
        H = bearer(alice, "user", a)
        # a message of ANOTHER conversation
        r = await call("POST", f"/v1/chat/upload?conversation_id={conv1}&message_id={foreign}", headers=H, files=files)
        assert r.status_code == 404, r.text
        # someone else's message in this conversation
        r = await call("POST", f"/v1/chat/upload?conversation_id={conv1}&message_id={bobs}", headers=H, files=files)
        assert r.status_code == 403
        assert not await q("SELECT 1 FROM chat_attachments WHERE message_id IN ($1, $2)", foreign, bobs)

        # PUT /chat/messages/{id}: sender only; a message the caller cannot see is 404
        r = await call("PUT", f"/v1/chat/messages/{foreign}", headers=H, json={"content": "pwn"})
        assert r.status_code == 404
        r = await call("PUT", f"/v1/chat/messages/{bobs}", headers=H, json={"content": "pwn"})
        assert r.status_code == 403
        r = await call("PUT", f"/v1/chat/messages/{bobs}", headers=bearer(bob, "user", a), json={"content": "edited"})
        assert r.status_code == 200 and r.json()["content"] == "edited"
        assert (await call("PUT", "/v1/chat/messages/99999999", headers=H, json={"content": "x"})).status_code == 404
    pg.run(go())


def test_chat_upload_stores_off_the_event_loop(pg, monkeypatch):
    """A valid upload succeeds; the (blocking) object-store write runs in a
    worker thread, not on the event loop."""
    import threading
    from services import storage
    calls = []

    def fake_put(bucket, key, data, content_type):
        calls.append((threading.current_thread() is threading.main_thread(), bucket, key, bytes(data)))
    monkeypatch.setattr(storage, "put_file", fake_put)

    async def go():
        a = await mk_customer("ucaas")
        alice = await mk_user(a)
        conv = (await q1("INSERT INTO chat_conversations (customer_id, type) VALUES ($1, 'direct') RETURNING id", a))["id"]
        await ex("INSERT INTO chat_participants (conversation_id, user_id) VALUES ($1, $2)", conv, alice)
        own = (await q1("INSERT INTO chat_messages (conversation_id, sender_id, content) VALUES ($1, $2, 'mine') RETURNING id", conv, alice))["id"]
        r = await call("POST", f"/v1/chat/upload?conversation_id={conv}&message_id={own}",
                       headers=bearer(alice, "user", a),
                       files={"file": ("note.txt", b"hello", "text/plain")})
        assert r.status_code == 201, r.text
        assert r.json()["message_id"] == own and r.json()["file_size"] == 5
    pg.run(go())
    assert len(calls) == 1 and calls[0][3] == b"hello"
    assert calls[0][0] is False, "storage.put_file ran on the event-loop thread"


def test_api_number_url_rules_at_write_time(pg):
    async def go():
        a, b = await mk_customer("api"), await mk_customer("api")
        ua = await mk_user(a)
        H = bearer(ua, "user", a)
        number = did()
        await mk_inventory(number, a, "assigned", "api")
        r = await call("POST", "/v1/api-dids", headers=H, json={
            "customer_id": a, "did": number, "voice_url": "https://a.example/voice"})
        assert r.status_code == 200, r.text
        mine = (await q1("INSERT INTO ivr_flows (customer_id, name, flow_config) VALUES ($1, 'm', '{}'::jsonb) RETURNING id", a))["id"]
        theirs = (await q1("INSERT INTO ivr_flows (customer_id, name, flow_config) VALUES ($1, 't', '{}'::jsonb) RETURNING id", b))["id"]
        url = f"/v1/api-dids/{number}"
        for bad, code in (
                ("https://a.example/v,x=1", 422),                                   # C4 characters
                (f"http://127.0.0.1:8088/ivr/webhook/{theirs}", 422),               # another customer's flow
                ("http://127.0.0.1:8088/voicemail/pin/verify", 422),                # internal API
                ("http://10.2.3.4/hook", 422), ("http://localhost:9000/x", 422)):   # private hosts
            r = await call("PUT", url, headers=H, json={"voice_url": bad})
            assert r.status_code == code, (bad, r.text)
            r = await call("PUT", url, headers=H, json={"status_callback": bad})
            assert r.status_code == code, (bad, r.text)
        assert (await q1("SELECT voice_url FROM api_dids WHERE did = $1", number))["voice_url"] == "https://a.example/voice"
        # the customer's OWN hosted flow is fine
        r = await call("PUT", url, headers=H, json={"voice_url": f"http://127.0.0.1:8088/ivr/webhook/{mine}"})
        assert r.status_code == 200, r.text
        # PUT is the update verb (contract C6); another tenant gets 404
        ub = await mk_user(b)
        r = await call("PUT", url, headers=bearer(ub, "user", b), json={"enabled": False})
        assert r.status_code == 404
        assert (await call("DELETE", url, headers=bearer(ub, "user", b))).status_code == 404
    pg.run(go())


def test_tollfree_cr_submit_is_an_honest_stub(pg):
    async def go():
        await ex("INSERT INTO toll_free_numbers (tfn) VALUES ('+18005550142')")
        r = await call("POST", "/v1/toll-free/+18005550142/cr-submit", headers=admin_headers())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["simulated"] is True and body["submitted"] is False
        assert body["cr_status"] == "pending" and body["cr_last_submitted_at"] is None
        row = await q1("SELECT cr_status, cr_last_submitted_at FROM toll_free_numbers WHERE tfn = '+18005550142'")
        assert row["cr_status"] == "pending" and row["cr_last_submitted_at"] is None
    pg.run(go())


def test_calendar_oauth_state_is_bound_to_the_initiating_user(pg, monkeypatch):
    """The OAuth state nonce is stored server-side, keyed to the user who
    started the flow, single-use, and refused once that session has ended."""
    import time
    from routers import calendar as cal
    from services import calendar_providers as providers, calendar_crypto
    store = {}

    async def put(user_id, nonce, record):
        store[(int(user_id), nonce)] = record
        return True

    async def pop(user_id, nonce):
        return store.pop((int(user_id), nonce), None)

    class Tokens:
        access_token, refresh_token, expires_at = "at", "rt", None

    async def exchange(provider, code, verifier):
        exchanged.append((provider, code, verifier))
        return Tokens()

    async def identity(provider, token):
        return "person@example.com", "acct-1"

    exchanged = []
    monkeypatch.setattr(cal.cache, "cal_state_put", put)
    monkeypatch.setattr(cal.cache, "cal_state_pop", pop)
    monkeypatch.setattr(calendar_crypto, "encryption_configured", lambda: True)
    monkeypatch.setattr(calendar_crypto, "encrypt", lambda v: f"enc:{v}" if v else None)
    monkeypatch.setattr(providers, "provider_configured", lambda p: True)
    monkeypatch.setattr(providers, "build_authorize_url", lambda p, state, ch: f"https://idp.example/auth?state={state}")
    monkeypatch.setattr(providers, "exchange_code", exchange)
    monkeypatch.setattr(providers, "fetch_identity", identity)

    async def start(uid, cid):
        r = await call("GET", "/v1/calendar/connect/google", headers=bearer(uid, "user", cid))
        assert r.status_code == 200, r.text
        return r.json()["authorize_url"].split("state=")[1]

    async def callback(state, provider="google"):
        r = await call("GET", f"/v1/calendar/callback/{provider}?state={state}&code=abc")
        assert r.status_code == 302
        return r.headers["location"]

    async def go():
        cid = await mk_customer("ucaas")
        alice, bob = await mk_user(cid), await mk_user(cid)

        state = await start(alice, cid)
        (key, record), = store.items()
        assert key[0] == alice and record["provider"] == "google" and record["verifier"]
        from auth.security import decode_typed_token
        assert decode_typed_token(state, "cal_state")["sub"] == str(alice)
        # the state is not a session
        assert (await call("GET", "/v1/auth/me", headers={"Authorization": f"Bearer {state}"})).status_code == 401

        # wrong provider on the callback -> refused (and the nonce is burnt)
        assert "calendar_error=state_invalid" in await callback(state, "microsoft")
        assert store == {} and exchanged == []
        assert "calendar_error=state_invalid" in await callback(state)

        # happy path, then replay
        state = await start(alice, cid)
        assert "calendar_connected=google" in await callback(state)
        assert len(exchanged) == 1
        row = await q1("SELECT user_id FROM calendar_connections WHERE account_email = 'person@example.com'")
        assert row["user_id"] == alice
        assert "calendar_error=state_invalid" in await callback(state)          # single use
        assert len(exchanged) == 1

        # a nonce stored for ANOTHER user does not satisfy this user's state
        state = await start(alice, cid)
        (k, rec), = list(store.items())
        store.clear()
        store[(bob, k[1])] = rec
        assert "calendar_error=state_invalid" in await callback(state)
        assert len(exchanged) == 1

        # the session that started the flow has ended -> refused
        store.clear()
        state = await start(alice, cid)
        (k, rec), = list(store.items())
        rec["session_exp"] = time.time() - 5
        assert "calendar_error=state_invalid" in await callback(state)
        # a session token / another token family is not a state
        from api_harness import session_token
        assert "calendar_error=state_invalid" in await callback(session_token(alice, "user", cid))
        assert len(exchanged) == 1
    pg.run(go())


def test_create_test_users_script(pg, monkeypatch, capsys):
    """scripts/sandbox/create_test_users.py: password from stdin (never
    printed), sandbox tenants + users created, extensions 2001/2002 linked,
    idempotent, never touches an admin."""
    import importlib.util
    import io
    from auth.security import verify_password
    path = pg_harness.REPO / "scripts" / "sandbox" / "create_test_users.py"
    spec = importlib.util.spec_from_file_location("create_test_users", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_connect_kwargs", lambda: dict(
        host=pg.pg.sock, port=pg.pg.port, user="postgres", database="postgres",
        statement_cache_size=0))
    monkeypatch.setenv("TEST_USERS_DOMAIN", "sandbox.example")
    monkeypatch.delenv("TEST_USERS_DRY_RUN", raising=False)

    def run_script(password):
        monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
        return pg.run(mod.main())

    # too short -> refused before anything is written
    with pytest.raises(SystemExit):
        run_script("short")
    assert not pg.run(q("SELECT 1 FROM users WHERE email LIKE '%@sandbox.example'"))

    secret = "a-sandbox-passphrase-1"
    assert run_script(secret) == 0
    out = capsys.readouterr()
    assert secret not in out.out and secret not in out.err

    async def check(password):
        users = {r["email"]: r for r in await q(
            "SELECT u.email, u.role, u.password_hash, u.customer_id, c.name, c.account_type "
            "FROM users u JOIN customers c ON c.id = u.customer_id "
            "WHERE u.email LIKE '%@sandbox.example'")}
        assert set(users) == {f"{n}@sandbox.example" for n in
                              ("rcf", "trunk", "api", "hybrid", "readonly", "ucaas1", "ucaas2")}
        assert all(verify_password(password, u["password_hash"]) for u in users.values())
        assert users["readonly@sandbox.example"]["role"] == "readonly"
        assert {u["role"] for e, u in users.items() if not e.startswith("readonly")} == {"user"}
        assert users["rcf@sandbox.example"]["account_type"] == "rcf"
        assert users["hybrid@sandbox.example"]["name"] == "Granite Telephony"
        assert users["ucaas1@sandbox.example"]["customer_id"] == 5
        ext = {r["extension"]: r for r in await q(
            "SELECT e.extension, u.email, e.sip_password, e.voicemail_pin FROM extensions e "
            "JOIN users u ON u.id = e.user_id WHERE e.customer_id = 5 AND e.extension IN ('2001','2002')")}
        assert ext["2001"]["email"] == "ucaas1@sandbox.example"
        assert ext["2002"]["email"] == "ucaas2@sandbox.example"
        assert all(len(e["sip_password"]) >= 32 and e["voicemail_pin"] != "1234" for e in ext.values())
        return len(users)
    assert pg.run(check(secret)) == 7

    # run again with a new password: same rows, new password, nothing duplicated
    customers_before = pg.run(q1("SELECT COUNT(*) AS n FROM customers"))["n"]
    assert run_script("another-sandbox-passphrase") == 0
    assert pg.run(check("another-sandbox-passphrase")) == 7
    assert pg.run(q1("SELECT COUNT(*) AS n FROM customers"))["n"] == customers_before

    # the created user can sign in and gets its softphone credentials
    async def login():
        r = await call("POST", "/v1/auth/login", json={
            "email": "ucaas1@sandbox.example", "password": "another-sandbox-passphrase"})
        assert r.status_code == 200, r.text
        tok = r.json()["access_token"]
        c = await call("GET", "/v1/webrtc/credentials", headers={"Authorization": f"Bearer {tok}"})
        assert c.status_code == 200 and c.json()["login"] == "2001@customer_5.voiceplatform.local"
    pg.run(login())

    # it refuses to touch an admin account
    async def make_admin():
        await ex("UPDATE users SET role = 'admin' WHERE email = 'api@sandbox.example'")
    pg.run(make_admin())
    with pytest.raises(SystemExit):
        run_script("yet-another-passphrase")

    async def cleanup():
        await ex("UPDATE users SET role = 'user' WHERE email = 'api@sandbox.example'")
    pg.run(cleanup())
