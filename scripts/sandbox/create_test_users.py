"""Create the sandbox tenants' test users. SANDBOX ONLY — never production.

No init script creates a login (an init script is public, so its password
would be too). This script creates the sandbox tenants and one user per
tenant, with a password YOU supply on stdin. It never prints the password.

Run it INSIDE the API container (it needs DATABASE_URL, asyncpg and bcrypt,
which the container has). The password is read from stdin, so the program is
passed with -c:

    read -rsp 'Password for the sandbox test users: ' PW; echo
    printf '%s\\n' "$PW" | docker exec -i voip-api \\
        python -c "$(cat scripts/sandbox/create_test_users.py)"
    unset PW

Options (environment of the `docker exec`, e.g. `docker exec -e NAME=value`):

    TEST_USERS_DOMAIN        email domain of the users (default: sandbox.example)
    TEST_USERS_DRY_RUN       "true" = show what would change, change nothing
    TEST_USERS_ENABLE_BOTS   "true" = also switch Build-a-Bot on (customers.bots_enabled)
                             for the customers that have softphones (Granite Telephony and
                             Test UCaaS Customer), so a bot can be tried with its *268<id>
                             test code. Off unless set; it never switches it off.

What it does (idempotent — safe to run again, e.g. to change the password):

  customer (created if missing)   type     user                      role
  ------------------------------  -------  ------------------------  --------
  Sandbox RCF                     rcf      rcf@<domain>              user
  Sandbox Trunk                   trunk    trunk@<domain>            user
  Sandbox API                     api      api@<domain>              user
  Granite Telephony (seeded)      hybrid   hybrid@<domain>           user
                                           readonly@<domain>         readonly
  Test UCaaS Customer (seeded)    ucaas    ucaas1@<domain>           user
                                           ucaas2@<domain>           user

  * The password must be at least 12 characters.
  * An existing user with one of these emails gets the new password, role and
    customer. No other user is touched. It never creates or changes an admin
    (the first admin comes from BOOTSTRAP_ADMIN_EMAIL / BOOTSTRAP_ADMIN_PASSWORD).
  * The UCaaS test customer's extensions 2001 and 2002 (seeded without a user)
    are linked to ucaas1 / ucaas2. They are created if missing. An extension
    without a SIP password gets a random one; one without a voicemail PIN gets
    a random 6-digit PIN.
  * Customers this script creates get a small credit limit so the API product
    can place test calls (sandbox money only). Existing customers are not
    changed.
"""
import asyncio
import os
import re
import secrets
import sys
from urllib.parse import unquote, urlsplit

MIN_PASSWORD_CHARS = 12
UCAAS_CUSTOMER = "Test UCaaS Customer"

# (customer name, account_type, ucaas_enabled, [(email local part, role, display name)])
TENANTS = [
    ("Sandbox RCF", "rcf", False, [("rcf", "user", "Sandbox RCF User")]),
    ("Sandbox Trunk", "trunk", False, [("trunk", "user", "Sandbox Trunk User")]),
    ("Sandbox API", "api", False, [("api", "user", "Sandbox API User")]),
    ("Granite Telephony", "hybrid", True, [
        ("hybrid", "user", "Sandbox Hybrid User"),
        ("readonly", "readonly", "Sandbox Read-only User"),
    ]),
    (UCAAS_CUSTOMER, "ucaas", True, [
        ("ucaas1", "user", "UCaaS User 1"),
        ("ucaas2", "user", "UCaaS User 2"),
    ]),
]

# extension -> email local part of the user it is linked to
UCAAS_EXTENSIONS = {"2001": "ucaas1", "2002": "ucaas2"}

# Customers Build-a-Bot is switched on for with TEST_USERS_ENABLE_BOTS=true:
# the ones whose users have softphones (the bot test code is dialled from one).
BOT_TEST_CUSTOMERS = ("Granite Telephony", UCAAS_CUSTOMER)

_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$")


def _fail(message: str) -> "None":
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(2)


def _read_password() -> str:
    if sys.stdin is None or sys.stdin.isatty():
        _fail("pipe the password on stdin (see the header of this script)")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < MIN_PASSWORD_CHARS:
        _fail(f"the password must be at least {MIN_PASSWORD_CHARS} characters")
    return password


def _connect_kwargs() -> dict:
    url = (os.getenv("DATABASE_URL") or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres") or not parts.hostname:
        _fail("DATABASE_URL is not set to a postgresql:// URL (run this inside the API container)")
    return dict(
        user=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        host=parts.hostname,
        port=parts.port or 5432,
        database=unquote((parts.path or "").lstrip("/")),
        statement_cache_size=0,   # PgBouncer transaction pooling
    )


async def _column_exists(conn, table: str, column: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = $1::text AND column_name = $2::text",
        table, column,
    ))


async def _ensure_customer(conn, name: str, account_type: str, ucaas: bool,
                           dry_run: bool) -> tuple:
    row = await conn.fetchrow(
        "SELECT id FROM customers WHERE name = $1::text ORDER BY id LIMIT 1", name
    )
    if row:
        return row["id"], False
    if dry_run:
        return None, True
    cid = await conn.fetchval(
        """INSERT INTO customers (name, account_type, status, credit_limit, ucaas_enabled)
           VALUES ($1::text, $2::text, 'active', 25.0000, $3::bool)
           RETURNING id""",
        name, account_type, ucaas,
    )
    if await _column_exists(conn, "customers", "webhook_signing_secret"):
        await conn.execute(
            "UPDATE customers SET webhook_signing_secret = $1::text "
            "WHERE id = $2::int AND (webhook_signing_secret IS NULL OR webhook_signing_secret = '')",
            secrets.token_hex(32), cid,
        )
    return cid, True


async def _ensure_user(conn, email: str, password_hash: str, customer_id, role: str,
                       name: str, dry_run: bool) -> tuple:
    existing = await conn.fetchrow(
        "SELECT id, role FROM users WHERE lower(email) = $1::text", email
    )
    if existing and existing["role"] == "admin":
        _fail(f"{email} is an admin account; this script never changes an admin")
    if dry_run:
        return (existing["id"] if existing else None), existing is None
    if existing:
        await conn.execute(
            """UPDATE users SET password_hash = $1::text, customer_id = $2::int,
                                role = $3::text, name = $4::text, status = 'active'
               WHERE id = $5::int""",
            password_hash, customer_id, role, name, existing["id"],
        )
        return existing["id"], False
    uid = await conn.fetchval(
        """INSERT INTO users (email, password_hash, customer_id, role, name, status)
           VALUES ($1::text, $2::text, $3::int, $4::text, $5::text, 'active')
           RETURNING id""",
        email, password_hash, customer_id, role, name,
    )
    return uid, True


async def _link_extension(conn, customer_id: int, extension: str, user_id: int,
                          display_name: str, has_sip_password: bool) -> str:
    row = await conn.fetchrow(
        "SELECT id FROM extensions WHERE customer_id = $1::int AND extension = $2::text",
        customer_id, extension,
    )
    if row is None:
        await conn.execute(
            """INSERT INTO extensions (extension, user_id, customer_id, display_name,
                                       voicemail_enabled, status, voicemail_pin)
               VALUES ($1::text, $2::int, $3::int, $4::text, true, 'active', $5::text)""",
            extension, user_id, customer_id, display_name,
            f"{secrets.randbelow(1_000_000):06d}",
        )
        action = "created and linked"
    else:
        # One extension per user: release any other extension of this customer
        # that was linked to the user, then link this one.
        await conn.execute(
            "UPDATE extensions SET user_id = NULL "
            "WHERE customer_id = $1::int AND user_id = $2::int AND extension <> $3::text",
            customer_id, user_id, extension,
        )
        await conn.execute(
            "UPDATE extensions SET user_id = $1::int, status = 'active' WHERE id = $2::int",
            user_id, row["id"],
        )
        action = "linked"
    await conn.execute(
        "UPDATE extensions SET voicemail_pin = $3::text "
        "WHERE customer_id = $1::int AND extension = $2::text "
        "AND (voicemail_pin IS NULL OR voicemail_pin = '' OR voicemail_pin = '1234')",
        customer_id, extension, f"{secrets.randbelow(1_000_000):06d}",
    )
    if has_sip_password:
        await conn.execute(
            "UPDATE extensions SET sip_password = $3::text "
            "WHERE customer_id = $1::int AND extension = $2::text "
            "AND (sip_password IS NULL OR length(sip_password) < 32)",
            customer_id, extension, secrets.token_urlsafe(32),
        )
    return action


async def main() -> int:
    import asyncpg
    import bcrypt

    domain = (os.getenv("TEST_USERS_DOMAIN") or "sandbox.example").strip().lower()
    if not _DOMAIN_RE.match(domain):
        _fail("TEST_USERS_DOMAIN is not a valid domain")
    dry_run = (os.getenv("TEST_USERS_DRY_RUN") or "").strip().lower() in ("1", "true", "yes")
    enable_bots = (os.getenv("TEST_USERS_ENABLE_BOTS") or "").strip().lower() == "true"

    password = _read_password()
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    del password

    conn = await asyncpg.connect(**_connect_kwargs())
    try:
        has_sip_password = await _column_exists(conn, "extensions", "sip_password")
        async with conn.transaction():
            user_ids = {}
            customer_ids = {}
            for name, account_type, ucaas, users in TENANTS:
                cid, created = await _ensure_customer(conn, name, account_type, ucaas, dry_run)
                customer_ids[name] = cid
                print(f"customer {name!r}: {'created' if created else 'exists'}"
                      f"{' (dry run)' if dry_run and created else ''}")
                for local, role, display in users:
                    email = f"{local}@{domain}"
                    uid, was_created = await _ensure_user(
                        conn, email, password_hash, cid, role, display, dry_run
                    )
                    user_ids[local] = uid
                    print(f"  user {email} ({role}): "
                          f"{'created' if was_created else 'password/role updated'}"
                          f"{' (dry run)' if dry_run else ''}")

            ucaas_cid = customer_ids.get(UCAAS_CUSTOMER)
            if not dry_run and ucaas_cid is not None:
                for extension, local in UCAAS_EXTENSIONS.items():
                    action = await _link_extension(
                        conn, ucaas_cid, extension, user_ids[local],
                        f"UCaaS User {extension[-1]}", has_sip_password,
                    )
                    print(f"  extension {extension}: {action} to {local}@{domain}")

            if enable_bots:
                if not await _column_exists(conn, "customers", "bots_enabled"):
                    _fail("customers.bots_enabled is missing: apply "
                          "docker/postgres/init/48_build_a_bot.sql first")
                for name in BOT_TEST_CUSTOMERS:
                    cid = customer_ids.get(name)
                    if cid is None:
                        continue
                    if not dry_run:
                        await conn.execute(
                            "UPDATE customers SET bots_enabled = true WHERE id = $1::int", cid)
                    print(f"customer {name!r}: Build-a-Bot switched on"
                          f"{' (dry run)' if dry_run else ''}")
    finally:
        await conn.close()

    print("Done." if not dry_run else "Dry run: nothing was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
