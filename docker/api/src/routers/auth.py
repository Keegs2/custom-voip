"""Authentication and user management endpoints."""
from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel, field_validator
import hashlib
import re
import logging
from typing import Optional
from datetime import datetime, timezone

from db import database as db
from db import redis_client as cache
from auth.security import (
    verify_password, hash_password, create_access_token, create_typed_token,
    TOKEN_TYPE_WS,
)
from auth.dependencies import get_current_user, require_admin

#: Lifetime of a WebSocket ticket (contract C5).
WS_TICKET_TTL_SECONDS = 60

#: Login throttle: failed attempts per (client address, email) per window.
LOGIN_THROTTLE_MAX = 10
LOGIN_THROTTLE_WINDOW_SECONDS = 300

_INVALID_LOGIN = "Invalid email or password"

# A real bcrypt hash of a random value: verified against when the email is
# unknown so a missing account costs the same time as a wrong password.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-credential")


def _client_address(request: Request) -> str:
    """The caller's address for throttling. nginx overwrites X-Real-IP with the
    TCP peer, and the API itself is published on loopback only, so the header
    is trustworthy; fall back to the socket peer."""
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip[:64]
    return request.client.host if request.client else "unknown"


def _throttle_key(request: Request, email: str) -> str:
    digest = hashlib.sha256(
        f"{_client_address(request)}|{(email or '').strip().lower()}".encode()
    ).hexdigest()[:32]
    return f"auth:login_fail:{digest}"


async def _login_attempts(key: str) -> int:
    """Failed attempts in the current window (0 when Redis is unavailable —
    the throttle then fails open rather than locking everyone out)."""
    try:
        raw = await cache.cache_get(key)
        return int(raw) if raw else 0
    except Exception:
        return 0


async def _record_login_failure(key: str) -> None:
    try:
        await cache.incr_with_ttl(key, LOGIN_THROTTLE_WINDOW_SECONDS)
    except Exception:
        logging.getLogger(__name__).debug("login throttle update failed", exc_info=True)

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str
    # NOTE: role defaults to "user" but admins may set "admin" here.
    # This is intentional — only authenticated admins (require_admin
    # dependency on the /register endpoint) can create users, so allowing
    # admin-to-admin creation is by design.
    role: str = "user"
    customer_id: Optional[int] = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        if not re.match(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$", v):
            raise ValueError("Invalid email address")
        return v.lower()


class UpdateMeRequest(BaseModel):
    name: Optional[str] = None
    current_password: Optional[str] = None
    new_password: Optional[str] = None

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) < 8:
            raise ValueError("New password must be at least 8 characters")
        return v


class UserUpdate(BaseModel):
    email: Optional[str] = None
    password: Optional[str] = None
    name: Optional[str] = None
    role: Optional[str] = None
    customer_id: Optional[int] = None
    status: Optional[str] = None


class UserOut(BaseModel):
    id: int
    email: str
    name: str
    role: str
    customer_id: Optional[int]
    status: str
    created_at: Optional[datetime]
    last_login: Optional[datetime]


# ---------------------------------------------------------------------------
# Public endpoints
# ---------------------------------------------------------------------------

@router.post("/login")
async def login(body: LoginRequest, request: Request):
    """Authenticate a user and return a JWT access token.

    * 401 for every credential failure — unknown email, wrong password and a
      disabled account are indistinguishable (same status, same message), and
      the password is checked BEFORE the account status so a disabled account
      is not revealed to someone who does not know its password either.
    * 429 after ``LOGIN_THROTTLE_MAX`` failed attempts for the same client
      address + email within ``LOGIN_THROTTLE_WINDOW_SECONDS``.
    """
    email = (body.email or "").strip().lower()
    throttle_key = _throttle_key(request, email)
    if await _login_attempts(throttle_key) >= LOGIN_THROTTLE_MAX:
        raise HTTPException(
            status_code=429,
            detail="Too many sign-in attempts. Try again in a few minutes.",
            headers={"Retry-After": str(LOGIN_THROTTLE_WINDOW_SECONDS)},
        )

    row = await db.fetch_one(
        """SELECT u.id, u.email, u.password_hash, u.role, u.customer_id, u.name, u.status,
                  c.name AS customer_name, c.account_type, c.ucaas_enabled,
                  c.voicemail_enabled, c.bots_enabled
           FROM users u
           LEFT JOIN customers c ON u.customer_id = c.id
           WHERE lower(u.email) = $1::text""",
        email,
    )
    user = dict(row) if row else None

    # Password first (always one bcrypt verify, even for an unknown email).
    password_ok = verify_password(
        body.password or "", user["password_hash"] if user else _DUMMY_HASH
    )
    if not user or not password_ok or user["status"] != "active":
        await _record_login_failure(throttle_key)
        raise HTTPException(status_code=401, detail=_INVALID_LOGIN)

    try:
        await cache.cache_delete(throttle_key)
    except Exception:
        pass

    # Update last_login timestamp
    await db.execute(
        "UPDATE users SET last_login = $1 WHERE id = $2",
        datetime.now(timezone.utc),
        user["id"],
    )

    token = create_access_token({
        "sub": str(user["id"]),
        "email": user["email"],
        "role": user["role"],
        "customer_id": user["customer_id"],
    })

    # Compute effective UCaaS access from account_type + ucaas_enabled flag
    account_type = user.get("account_type")
    has_ucaas = (
        account_type == "ucaas"
        or (account_type in ("api", "trunk", "hybrid") and user.get("ucaas_enabled"))
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
            "customer_id": user["customer_id"],
            "customer_name": user.get("customer_name"),
            "account_type": account_type,
            "ucaas_enabled": bool(user.get("ucaas_enabled")),
            "voicemail_enabled": bool(user.get("voicemail_enabled")),
            "bots_enabled": bool(user.get("bots_enabled")),
            "has_ucaas": has_ucaas,
        },
    }


# ---------------------------------------------------------------------------
# Protected endpoints
# ---------------------------------------------------------------------------

@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    """Return fresh user info from the database (not cached JWT claims)."""
    row = await db.fetch_one(
        """SELECT u.id, u.email, u.name, u.role, u.customer_id, u.status,
                  u.created_at, u.last_login, c.name AS customer_name,
                  c.account_type, c.ucaas_enabled, c.voicemail_enabled, c.bots_enabled
           FROM users u
           LEFT JOIN customers c ON u.customer_id = c.id
           WHERE u.id = $1""",
        int(user["sub"]),
    )
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    result = dict(row)
    # Compute effective UCaaS access from account_type + ucaas_enabled flag
    account_type = result.get("account_type")
    result["has_ucaas"] = (
        account_type == "ucaas"
        or (account_type in ("api", "trunk", "hybrid") and result.get("ucaas_enabled"))
    )
    # Voicemail is a standalone entitlement (any account type). Default false
    # when the user has no customer. Mirrors how ucaas_enabled is surfaced.
    result["voicemail_enabled"] = bool(result.get("voicemail_enabled"))
    # Build-a-Bot entitlement (B1); false when the user has no customer.
    result["bots_enabled"] = bool(result.get("bots_enabled"))
    return result


@router.put("/me")
async def update_me(body: UpdateMeRequest, user: dict = Depends(get_current_user)):
    """Allow authenticated users to update their own name and/or password."""
    user_id = int(user["sub"])

    # Validate password-change requirements
    if body.new_password and not body.current_password:
        raise HTTPException(status_code=400, detail="current_password is required to set a new password")
    if body.current_password and not body.new_password:
        raise HTTPException(status_code=400, detail="new_password is required when current_password is provided")

    # Nothing to update
    if not body.name and not body.new_password:
        raise HTTPException(status_code=400, detail="No fields to update")

    # If changing password, verify the current one first
    if body.new_password:
        row = await db.fetch_one("SELECT password_hash FROM users WHERE id = $1", user_id)
        if not row:
            raise HTTPException(status_code=404, detail="User not found")
        if not verify_password(body.current_password, row["password_hash"]):
            # 400, not 401: a 401 means "no valid session" and makes the UI
            # sign the user out (contract C5).
            raise HTTPException(status_code=400, detail="Current password is incorrect")

    # Build dynamic UPDATE
    updates = []
    values = []
    idx = 1
    if body.name is not None:
        updates.append(f"name = ${idx}")
        values.append(body.name)
        idx += 1
    if body.new_password:
        updates.append(f"password_hash = ${idx}")
        values.append(hash_password(body.new_password))
        idx += 1

    values.append(user_id)
    query = f"""
        UPDATE users SET {', '.join(updates)}
        WHERE id = ${idx}
        RETURNING id, email, name, role, customer_id, status, created_at, last_login
    """
    updated = await db.fetch_one(query, *values)
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")

    # Return the same enriched shape as GET /me
    result = dict(updated)
    if result.get("customer_id"):
        cust = await db.fetch_one(
            "SELECT name, account_type, ucaas_enabled, voicemail_enabled, bots_enabled "
            "FROM customers WHERE id = $1",
            result["customer_id"],
        )
        if cust:
            result["customer_name"] = cust["name"]
            account_type = cust["account_type"]
            result["account_type"] = account_type
            result["ucaas_enabled"] = cust["ucaas_enabled"]
            result["voicemail_enabled"] = bool(cust.get("voicemail_enabled"))
            result["bots_enabled"] = bool(cust.get("bots_enabled"))
            result["has_ucaas"] = (
                account_type == "ucaas"
                or (account_type in ("api", "trunk", "hybrid") and bool(cust.get("ucaas_enabled")))
            )
    return result


@router.post("/ws-ticket")
async def ws_ticket(user: dict = Depends(get_current_user)):
    """Mint a WebSocket ticket (contract C5).

    ``/ws/chat`` and ``/ws/presence`` accept ONLY ``?ticket=<this>``: a
    60-second token of type ``ws``. The session token is never put in a URL
    (where it would end up in access logs and browser history), and a ticket
    is not a session — the Bearer middleware rejects it."""
    claims = {
        "sub": str(user["sub"]),
        "customer_id": user.get("customer_id"),
        "role": user.get("role"),
    }
    return {
        "ticket": create_typed_token(TOKEN_TYPE_WS, claims, WS_TICKET_TTL_SECONDS),
        "expires_in": WS_TICKET_TTL_SECONDS,
    }


@router.post("/register")
async def register_user(body: RegisterRequest, admin: dict = Depends(require_admin)):
    """Create a new user (admin only)."""
    # Check for duplicate email
    existing = await db.fetch_one("SELECT id FROM users WHERE email = $1", body.email)
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    # Validate role
    if body.role not in ("admin", "user", "readonly"):
        raise HTTPException(status_code=400, detail="Invalid role. Must be admin, user, or readonly")

    hashed = hash_password(body.password)
    row = await db.fetch_one(
        """INSERT INTO users (email, password_hash, name, role, customer_id)
           VALUES ($1, $2, $3, $4, $5)
           RETURNING id, email, name, role, customer_id, status, created_at, last_login""",
        body.email, hashed, body.name, body.role, body.customer_id,
    )
    return dict(row)


@router.get("/users")
async def list_users(admin: dict = Depends(require_admin)):
    """List all users with their associated customer name (admin only)."""
    rows = await db.fetch_all(
        """SELECT u.id, u.email, u.name, u.role, u.customer_id, u.status,
                  u.created_at, u.last_login, c.name AS customer_name,
                  c.account_type, c.ucaas_enabled
           FROM users u
           LEFT JOIN customers c ON u.customer_id = c.id
           ORDER BY u.created_at DESC"""
    )
    results = []
    for r in rows:
        d = dict(r)
        account_type = d.get("account_type")
        d["has_ucaas"] = (
            account_type == "ucaas"
            or (account_type in ("api", "trunk", "hybrid") and d.get("ucaas_enabled"))
        )
        results.append(d)
    return results


@router.put("/users/{user_id}")
async def update_user(user_id: int, body: UserUpdate, admin: dict = Depends(require_admin)):
    """Update a user's details (admin only). If password is provided it will be re-hashed."""
    updates = []
    values = []
    idx = 1

    for field, value in body.model_dump(exclude_none=True).items():
        if field == "password":
            updates.append(f"password_hash = ${idx}")
            values.append(hash_password(value))
        else:
            if field == "role" and value not in ("admin", "user", "readonly"):
                raise HTTPException(status_code=400, detail="Invalid role")
            if field == "status" and value not in ("active", "disabled"):
                raise HTTPException(status_code=400, detail="Invalid status")
            updates.append(f"{field} = ${idx}")
            values.append(value)
        idx += 1

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    values.append(user_id)
    query = f"""
        UPDATE users SET {', '.join(updates)}
        WHERE id = ${idx}
        RETURNING id, email, name, role, customer_id, status, created_at, last_login
    """
    row = await db.fetch_one(query, *values)
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    return dict(row)


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, admin: dict = Depends(require_admin)):
    """Delete a user (admin only). Cannot delete yourself."""
    if str(user_id) == admin["sub"]:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")

    result = await db.execute("DELETE FROM users WHERE id = $1", user_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="User not found")
    return {"status": "deleted", "user_id": user_id}
