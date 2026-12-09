"""Portal user management (contract: docs/PORTAL_USERS_CONTRACT.md U1, U2;
docs/ADMIN_HOME_CUSTOMER_CONTRACT.md H1).

What a platform administrator may do to user accounts through
``/auth/register`` and ``/auth/users``: the field rules, the role / customer
rule, the guards (own account, last administrator) and the audit record.

* Every write runs in ONE transaction that first takes a transaction-scoped
  advisory lock, so user-management writes are serialised: the email
  uniqueness check, the role / customer check on the resulting record and the
  last-administrator count all see a state no other such request can change
  before the commit.
* The audit row is written in the same transaction as the change, so a user
  change without its audit row cannot be committed.
* A password is hashed before the transaction and exists afterwards only as
  the hash bound to the ``password_hash`` column. Neither is ever selected
  back, returned, logged or put in an audit row.

Errors are ``HTTPException`` with ``detail = {"code", "message"}`` plus
``"field"`` when one field is at fault.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any, Mapping, Optional

import asyncpg
from fastapi import HTTPException

from auth.security import hash_password
from db import database as db

logger = logging.getLogger(__name__)

ROLES = ("admin", "user", "readonly")
STATUSES = ("active", "disabled")

EMAIL_MAX_CHARS = 254
NAME_MAX_CHARS = 100
PASSWORD_MIN_CHARS = 6
PASSWORD_MAX_CHARS = 72
#: bcrypt (auth.security.hash_password) refuses more than 72 bytes.
PASSWORD_MAX_BYTES = 72

_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
_INT4_MAX = 2_147_483_647

#: Fields an update may carry. ``customer_id`` is the only one whose JSON
#: ``null`` is a value; for the others ``null`` means "not sent".
UPDATE_FIELDS = ("email", "name", "password", "role", "customer_id", "status")

# Arbitrary constant key of the advisory lock that serialises user-management
# writes (transaction-scoped: safe under PgBouncer transaction pooling).
_USER_ADMIN_LOCK_KEY = 7_203_118_640

_USER_SELECT = """
    SELECT u.id, u.email, u.name, u.role, u.customer_id,
           c.name AS customer_name, c.account_type, u.status,
           u.created_at, u.last_login, c.ucaas_enabled
    FROM users u
    LEFT JOIN customers c ON c.id = u.customer_id
"""


def _in_int4(value: int) -> bool:
    return 1 <= value <= _INT4_MAX


def problem(status_code: int, code: str, message: str,
            field: Optional[str] = None) -> HTTPException:
    detail = {"code": code, "message": message}
    if field is not None:
        detail["field"] = field
    return HTTPException(status_code=status_code, detail=detail)


def _user_not_found() -> HTTPException:
    return problem(404, "user_not_found", "This user does not exist.")


# ---------------------------------------------------------------------------
# Field rules (pure)
# ---------------------------------------------------------------------------

def clean_email(value: Any) -> str:
    if isinstance(value, str):
        email = value.strip().lower()
        if len(email) <= EMAIL_MAX_CHARS and _EMAIL_RE.fullmatch(email):
            return email
    raise problem(422, "invalid_email", "Enter a valid email address.", "email")


def clean_name(value: Any) -> str:
    if isinstance(value, str):
        name = value.strip()
        if (1 <= len(name) <= NAME_MAX_CHARS
                and not any(unicodedata.category(ch) == "Cc" for ch in name)):
            return name
    raise problem(
        422, "invalid_name",
        f"Enter a name of 1 to {NAME_MAX_CHARS} characters, without control characters.",
        "name",
    )


def check_password(value: Any) -> str:
    if not isinstance(value, str) or not (
            PASSWORD_MIN_CHARS <= len(value) <= PASSWORD_MAX_CHARS):
        raise problem(
            422, "weak_password",
            f"Use a password of {PASSWORD_MIN_CHARS} to {PASSWORD_MAX_CHARS} characters.",
            "password",
        )
    if len(value.encode("utf-8")) > PASSWORD_MAX_BYTES:
        raise problem(
            422, "weak_password",
            f"This password is too long to store: use at most {PASSWORD_MAX_BYTES} bytes "
            f"({PASSWORD_MAX_BYTES} plain characters).",
            "password",
        )
    return value


def check_role(value: Any) -> str:
    if isinstance(value, str) and value in ROLES:
        return value
    raise problem(422, "invalid_role", "Role must be admin, user or readonly.", "role")


def check_status(value: Any) -> str:
    if isinstance(value, str) and value in STATUSES:
        return value
    raise problem(422, "invalid_status", "Status must be active or disabled.", "status")


async def _check_role_and_customer(conn, role: str, customer_id: Any) -> None:
    """The role / customer rule for the record as it will be stored.

    ``user`` / ``readonly`` need an existing customer. ``admin`` may have none,
    or an existing customer as their home customer: where their own softphone,
    chat and meetings live. It gives them no less power over other customers.
    """
    is_id = isinstance(customer_id, int) and not isinstance(customer_id, bool)
    if role == "admin":
        if customer_id is None:
            return
    elif not is_id:
        raise problem(
            422, "customer_required",
            "Choose the customer this user belongs to.", "customer_id",
        )
    exists = is_id and _in_int4(customer_id) and await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM customers WHERE id = $1::int)", customer_id
    )
    if not exists:
        raise _customer_not_found()


async def _unlink_foreign_extensions(conn, user_id: int, customer_id: int) -> int:
    """Unlink the user from extensions of any customer but ``customer_id``.

    An extension is linked only to a user of its own customer (or an
    administrator whose home customer it is), so a user who moves to another
    customer leaves the old customer's extensions behind. Returns the count.
    """
    status = await conn.execute(
        "UPDATE extensions SET user_id = NULL "
        "WHERE user_id = $1::int AND customer_id <> $2::int",
        user_id, customer_id,
    )
    return int(status.rsplit(" ", 1)[-1])


def _customer_not_found() -> HTTPException:
    return problem(404, "customer_not_found", "This customer does not exist.", "customer_id")


def _email_taken() -> HTTPException:
    return problem(409, "email_taken", "A user with this email already exists.", "email")


async def _check_email_free(conn, email: str, *, except_user_id: Optional[int] = None) -> None:
    taken = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM users WHERE lower(email) = $1::text "
        "AND id IS DISTINCT FROM $2::int)",
        email, except_user_id,
    )
    if taken:
        raise _email_taken()


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------

def _has_ucaas(account_type: Optional[str], ucaas_enabled: Any) -> bool:
    return account_type == "ucaas" or (
        account_type in ("api", "trunk", "hybrid") and bool(ucaas_enabled)
    )


def _user_out(row: Mapping) -> dict:
    """The contract's user shape (exactly these keys)."""
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
        "customer_id": row["customer_id"],
        "customer_name": row["customer_name"],
        "account_type": row["account_type"],
        "status": row["status"],
        "created_at": row["created_at"],
        "last_login": row["last_login"],
    }


def _user_listed(row: Mapping) -> dict:
    """The list shape: the user plus the two fields the list always carried."""
    return {
        **_user_out(row),
        "ucaas_enabled": row["ucaas_enabled"],
        "has_ucaas": _has_ucaas(row["account_type"], row["ucaas_enabled"]),
    }


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

async def _audit(conn, action: str, *, actor: Mapping, user_id: int,
                 detail: dict, ip: Optional[str]) -> None:
    """The ``admin_audit_log`` row, in the caller's transaction."""
    actor_sub = actor.get("sub")
    await conn.execute(
        """
        INSERT INTO admin_audit_log
            (actor_user_id, actor_email, action, target_type, target_id, detail, ip_address)
        VALUES ($1::int, $2::text, $3::text, 'user', $4::text, $5::jsonb, $6::text)
        """,
        int(actor_sub) if actor_sub is not None else None,
        actor.get("email"), action, str(user_id), json.dumps(detail), ip,
    )


def _log_audit(action: str, actor: Mapping, user_id: int, detail: dict) -> None:
    logger.info(
        "ADMIN_AUDIT action=%s actor_user=%s actor_email=%s target_user=%s detail=%s",
        action, actor.get("sub"), actor.get("email"), user_id, detail,
    )


async def _lock(conn) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _USER_ADMIN_LOCK_KEY)


async def _other_active_admin_exists(conn, user_id: int) -> bool:
    return await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM users WHERE role = 'admin' AND status = 'active' "
        "AND id <> $1::int)",
        user_id,
    )


def _is_active_admin(role: str, status: str) -> bool:
    return role == "admin" and status == "active"


def _last_admin() -> HTTPException:
    return problem(
        409, "last_admin",
        "This is the last active platform administrator. Add another administrator first.",
    )


def _is_actor(actor: Mapping, user_id: int) -> bool:
    return str(actor.get("sub")) == str(user_id)


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

async def create_user(fields: Mapping[str, Any], *, actor: Mapping, ip: Optional[str]) -> dict:
    email = clean_email(fields.get("email"))
    name = clean_name(fields.get("name"))
    password_hash = hash_password(check_password(fields.get("password")))
    role = check_role(fields.get("role"))
    customer_id = fields.get("customer_id")

    pool = await db.get_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await _lock(conn)
                await _check_role_and_customer(conn, role, customer_id)
                await _check_email_free(conn, email)
                user_id = await conn.fetchval(
                    """
                    INSERT INTO users (email, password_hash, name, role, customer_id, status)
                    VALUES ($1::text, $2::text, $3::text, $4::text, $5::int, 'active')
                    RETURNING id
                    """,
                    email, password_hash, name, role, customer_id,
                )
                detail = {"email": email, "name": name, "role": role,
                          "customer_id": customer_id}
                await _audit(conn, "user_create", actor=actor, user_id=user_id,
                             detail=detail, ip=ip)
                row = await conn.fetchrow(_USER_SELECT + " WHERE u.id = $1::int", user_id)
    except asyncpg.UniqueViolationError:
        raise _email_taken() from None
    except asyncpg.ForeignKeyViolationError:
        raise _customer_not_found() from None
    _log_audit("user_create", actor, user_id, detail)
    return _user_out(row)


async def list_users(customer_id: Optional[int] = None) -> list[dict]:
    query, args = _USER_SELECT, []
    if customer_id is not None:
        query += " WHERE u.customer_id = $1::int"
        args.append(customer_id)
    rows = await db.fetch_all(query + " ORDER BY u.created_at DESC, u.id DESC", *args)
    return [_user_listed(r) for r in rows]


async def get_user(user_id: int) -> dict:
    row = None
    if _in_int4(user_id):
        row = await db.fetch_one(_USER_SELECT + " WHERE u.id = $1::int", user_id)
    if not row:
        raise _user_not_found()
    return _user_out(row)


async def update_user(user_id: int, sent: Mapping[str, Any], *, actor: Mapping,
                      ip: Optional[str]) -> dict:
    """Apply the fields in ``sent`` (only keys of :data:`UPDATE_FIELDS` that
    the request carried) and return the user. A request whose values all equal
    the stored ones changes nothing and writes no audit row."""
    if not sent:
        raise problem(422, "nothing_to_change", "Send at least one field to change.")

    wanted: dict[str, Any] = {}
    if "email" in sent:
        wanted["email"] = clean_email(sent["email"])
    if "name" in sent:
        wanted["name"] = clean_name(sent["name"])
    if "role" in sent:
        wanted["role"] = check_role(sent["role"])
    if "status" in sent:
        wanted["status"] = check_status(sent["status"])
    if "customer_id" in sent:
        wanted["customer_id"] = sent["customer_id"]
    password_hash = None
    if "password" in sent:
        password_hash = hash_password(check_password(sent["password"]))
    if not _in_int4(user_id):
        raise _user_not_found()

    pool = await db.get_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await _lock(conn)
                current = await conn.fetchrow(
                    "SELECT email, name, role, customer_id, status FROM users "
                    "WHERE id = $1::int FOR UPDATE",
                    user_id,
                )
                if not current:
                    raise _user_not_found()
                result = {**dict(current), **wanted}

                if _is_actor(actor, user_id) and (
                        result["role"] != current["role"]
                        or result["status"] != current["status"]):
                    raise problem(
                        409, "cannot_change_self",
                        "You cannot change the role or status of your own account.",
                    )
                if (_is_active_admin(current["role"], current["status"])
                        and not _is_active_admin(result["role"], result["status"])
                        and not await _other_active_admin_exists(conn, user_id)):
                    raise _last_admin()
                await _check_role_and_customer(conn, result["role"], result["customer_id"])
                if result["email"] != current["email"]:
                    await _check_email_free(conn, result["email"], except_user_id=user_id)

                changed = {k: v for k, v in wanted.items() if v != current[k]}
                fields = sorted(changed) + (["password"] if password_hash else [])
                if fields:
                    columns = dict(changed)
                    if password_hash:
                        columns["password_hash"] = password_hash
                    assignments = ", ".join(
                        f"{column} = ${i}" for i, column in enumerate(columns, start=2)
                    )
                    await conn.execute(
                        f"UPDATE users SET {assignments} WHERE id = $1::int",
                        user_id, *columns.values(),
                    )
                    detail = {
                        "fields": fields,
                        "changes": {
                            k: {"from": current[k], "to": v} for k, v in sorted(changed.items())
                        },
                    }
                    if changed.get("customer_id") is not None:
                        unlinked = await _unlink_foreign_extensions(
                            conn, user_id, changed["customer_id"])
                        if unlinked:
                            detail["extensions_unlinked"] = unlinked
                    await _audit(conn, "user_update", actor=actor, user_id=user_id,
                                 detail=detail, ip=ip)
                row = await conn.fetchrow(_USER_SELECT + " WHERE u.id = $1::int", user_id)
    except asyncpg.UniqueViolationError:
        raise _email_taken() from None
    except asyncpg.ForeignKeyViolationError:
        raise _customer_not_found() from None
    if fields:
        _log_audit("user_update", actor, user_id, detail)
    return _user_out(row)


async def delete_user(user_id: int, *, actor: Mapping, ip: Optional[str]) -> dict:
    if not _in_int4(user_id):
        raise _user_not_found()
    pool = await db.get_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await _lock(conn)
                current = await conn.fetchrow(
                    "SELECT email, name, role, customer_id, status FROM users "
                    "WHERE id = $1::int FOR UPDATE",
                    user_id,
                )
                if not current:
                    raise _user_not_found()
                if _is_actor(actor, user_id):
                    raise problem(409, "cannot_change_self",
                                  "You cannot delete your own account.")
                if (_is_active_admin(current["role"], current["status"])
                        and not await _other_active_admin_exists(conn, user_id)):
                    raise _last_admin()
                await conn.execute("DELETE FROM users WHERE id = $1::int", user_id)
                detail = dict(current)
                await _audit(conn, "user_delete", actor=actor, user_id=user_id,
                             detail=detail, ip=ip)
    except asyncpg.ForeignKeyViolationError:
        # Records that name this user as their author (number assignments,
        # documents, toll-free requests) keep the account from being deleted.
        raise problem(
            409, "user_in_use",
            "This user is named on existing records and cannot be deleted. "
            "Disable the account instead.",
        ) from None
    _log_audit("user_delete", actor, user_id, detail)
    return {"deleted": True, "id": user_id}
