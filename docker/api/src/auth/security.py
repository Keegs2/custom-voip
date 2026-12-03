"""
Core JWT security functions.
Uses python-jose for JWT and bcrypt directly for password hashing.

Token families (contract C5, docs/UNIFIED_REMEDIATION_CONTRACTS.md):

* ``typ: "session"`` — the login session token. The ONLY family the Bearer
  middleware / ``decode_access_token`` accepts. A token with no ``typ`` (issued
  before the claim existed) is rejected: users sign in again.
* auxiliary families — ``vm_play``, ``rec_play``, ``cal_state``, ``ws``. Each is
  minted with :func:`create_typed_token` and accepted ONLY by its own endpoint
  through :func:`decode_typed_token`. None of them is ever a session.
"""
import os
import bcrypt
from datetime import datetime, timedelta, timezone
from jose import jwt, JWTError

JWT_SECRET = os.getenv("JWT_SECRET_KEY")
if not JWT_SECRET:
    raise RuntimeError("JWT_SECRET_KEY environment variable is required")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "480"))  # 8 hours

#: ``typ`` claim of a login session token.
SESSION_TOKEN_TYPE = "session"

#: Auxiliary token families. Each is valid at exactly one endpoint.
TOKEN_TYPE_VM_PLAY = "vm_play"
TOKEN_TYPE_REC_PLAY = "rec_play"
TOKEN_TYPE_CAL_STATE = "cal_state"
TOKEN_TYPE_WS = "ws"
AUX_TOKEN_TYPES = frozenset({
    TOKEN_TYPE_VM_PLAY, TOKEN_TYPE_REC_PLAY, TOKEN_TYPE_CAL_STATE, TOKEN_TYPE_WS,
})


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against a bcrypt hash.

    Never raises: a malformed/empty stored hash is a clean mismatch."""
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except (ValueError, TypeError, AttributeError):
        return False


def hash_password(plain: str) -> str:
    """Hash a plaintext password with bcrypt."""
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def create_access_token(data: dict) -> str:
    """Create a session JWT (``typ: "session"`` + ``exp``). The caller cannot
    override ``typ``."""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES)
    to_encode["exp"] = expire
    to_encode["typ"] = SESSION_TOKEN_TYPE
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Decode and validate a SESSION JWT. Raises JWTError on failure.

    The ``typ`` claim must be exactly ``"session"``. A token of any other
    family (playback, calendar state, WebSocket ticket) and a token with no
    ``typ`` at all are rejected, so an auxiliary token can never be replayed
    as a Bearer session.
    """
    claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    if claims.get("typ") != SESSION_TOKEN_TYPE:
        raise JWTError("not a session token")
    return claims


def create_typed_token(typ: str, data: dict, ttl_seconds: int) -> str:
    """Mint a short-lived auxiliary token of family ``typ``.

    ``typ`` must be one of :data:`AUX_TOKEN_TYPES` (never ``"session"``); the
    caller cannot override ``typ`` or ``exp`` through ``data``."""
    if typ not in AUX_TOKEN_TYPES:
        raise ValueError(f"unknown auxiliary token type: {typ!r}")
    to_encode = dict(data)
    to_encode["typ"] = typ
    to_encode["exp"] = datetime.now(timezone.utc) + timedelta(seconds=int(ttl_seconds))
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_typed_token(token: str, typ: str) -> dict:
    """Decode an auxiliary token and require its family to be exactly ``typ``.

    Raises JWTError when the signature/expiry is bad or the family differs
    (a session token, or another auxiliary family, is never accepted)."""
    if typ not in AUX_TOKEN_TYPES:
        raise JWTError("unknown token type")
    claims = jwt.decode(token or "", JWT_SECRET, algorithms=[JWT_ALGORITHM])
    if claims.get("typ") != typ:
        raise JWTError("wrong token type")
    return claims
