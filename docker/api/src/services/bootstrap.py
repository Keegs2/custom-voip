"""First-administrator bootstrap (contract C5 — "Seeded logins are gone").

No init script creates a user with a known password. Instead the API creates
the FIRST admin at startup, once, when:

  * the ``users`` table has no user with role ``admin``, AND
  * ``BOOTSTRAP_ADMIN_EMAIL`` and ``BOOTSTRAP_ADMIN_PASSWORD`` are set, and the
    password is at least :data:`MIN_BOOTSTRAP_PASSWORD_CHARS` characters.

The email (never the password) is logged. When an admin already exists the
variables are ignored — the bootstrap never changes an existing account, so
leaving them set is harmless and changing them later does nothing.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Optional

from auth.security import hash_password
from db import database as db

logger = logging.getLogger(__name__)

#: Minimum length of BOOTSTRAP_ADMIN_PASSWORD.
MIN_BOOTSTRAP_PASSWORD_CHARS = 12

_EMAIL_RE = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")

# Arbitrary constant key for the transaction-scoped advisory lock that makes
# the "no admin yet -> create one" step single-flight across uvicorn workers.
_BOOTSTRAP_LOCK_KEY = 4_815_162_342


async def ensure_bootstrap_admin() -> Optional[str]:
    """Create the first admin if (and only if) there is none.

    Returns the created admin's email, or None when nothing was created (an
    admin exists, the variables are unset, or they are unusable). Never raises
    for a configuration problem — it logs and returns None."""
    email = (os.getenv("BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower()
    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD") or ""

    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Transaction-scoped lock: safe under PgBouncer transaction pooling.
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _BOOTSTRAP_LOCK_KEY)
            has_admin = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM users WHERE role = 'admin')"
            )
            if has_admin:
                return None

            if not email or not password:
                logger.warning(
                    "No admin user exists and BOOTSTRAP_ADMIN_EMAIL / "
                    "BOOTSTRAP_ADMIN_PASSWORD are not both set — nobody can sign in. "
                    "Set them and restart the API."
                )
                return None
            if not _EMAIL_RE.match(email):
                logger.error("BOOTSTRAP_ADMIN_EMAIL is not a valid email address; no admin created")
                return None
            if len(password) < MIN_BOOTSTRAP_PASSWORD_CHARS:
                logger.error(
                    "BOOTSTRAP_ADMIN_PASSWORD must be at least %d characters; no admin created",
                    MIN_BOOTSTRAP_PASSWORD_CHARS,
                )
                return None

            created = await conn.fetchval(
                """
                INSERT INTO users (email, password_hash, customer_id, role, name, status)
                VALUES ($1::text, $2::text, NULL, 'admin', 'Platform Admin', 'active')
                ON CONFLICT (email) DO NOTHING
                RETURNING email
                """,
                email, hash_password(password),
            )
            if created is None:
                logger.error(
                    "BOOTSTRAP_ADMIN_EMAIL already belongs to a non-admin user; no admin "
                    "created. Use a different email."
                )
                return None

    logger.info("Bootstrap: created the first admin user %s", created)
    return created
