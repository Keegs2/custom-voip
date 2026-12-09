"""WebRTC credential endpoints for UCaaS.

Returns Verto login credentials and ICE server configuration so the
browser-based softphone can connect to FreeSWITCH.
"""
import os
import time
import hmac
import base64
import hashlib
import logging
from fastapi import APIRouter, HTTPException, Depends, Request

from db import database as db
from auth.dependencies import get_current_user, get_comms_customer, customer_has_ucaas
from services import sip_credentials

logger = logging.getLogger(__name__)

router = APIRouter()

# Configuration from environment with sensible defaults
VERTO_WS_URL = os.getenv("VERTO_WS_URL", "ws://localhost:8082")

# TURN / STUN — coturn `use-auth-secret` (REST) scheme. The coturn server is
# configured with the SAME TURN_SECRET (telephony agent), so it can verify the
# time-limited credentials we mint here without any shared user database.
TURN_HOST = os.getenv("TURN_HOST", "")
TURN_PORT = os.getenv("TURN_PORT", "3478")
TURN_TLS_PORT = os.getenv("TURN_TLS_PORT", "5349")
TURN_SECRET = os.getenv("TURN_SECRET", "")
TURN_REALM = os.getenv("TURN_REALM", "")
# Lifetime of a minted TURN credential (seconds). Default 12h covers a long
# softphone session; the browser re-fetches /credentials to refresh.
TURN_TTL = int(os.getenv("TURN_TTL", str(12 * 3600)))


def _build_ice_servers(user_id: int) -> list[dict]:
    """Build the ICE servers list using coturn time-limited REST credentials.

    coturn `use-auth-secret` scheme:
      username   = "<unix_expiry>:<user_id>"
      credential = base64( HMAC_SHA1(TURN_SECRET, username) )

    STUN is always advertised (works for cone NATs); TURN/TURNS are added only
    when TURN_HOST + TURN_SECRET are configured — STUN-only fails behind
    symmetric NAT, so production MUST set these.
    """
    servers: list[dict] = []

    if TURN_HOST:
        servers.append({"urls": f"stun:{TURN_HOST}:{TURN_PORT}"})

    if TURN_HOST and TURN_SECRET:
        expiry = int(time.time()) + TURN_TTL
        username = f"{expiry}:{user_id}"
        credential = base64.b64encode(
            hmac.new(
                TURN_SECRET.encode("utf-8"),
                username.encode("utf-8"),
                hashlib.sha1,
            ).digest()
        ).decode("ascii")

        turn_entry: dict = {
            "urls": [
                f"turn:{TURN_HOST}:{TURN_PORT}?transport=udp",
                f"turns:{TURN_HOST}:{TURN_TLS_PORT}?transport=tcp",
            ],
            "username": username,
            "credential": credential,
        }
        servers.append(turn_entry)
    elif TURN_HOST:
        logger.warning(
            "TURN_HOST set but TURN_SECRET missing — serving STUN only; "
            "calls behind symmetric NAT will fail"
        )

    return servers


@router.get("/credentials")
async def get_webrtc_credentials(
    request: Request,
    user: dict = Depends(get_current_user),
    comms_customer: int | None = Depends(get_comms_customer),
):
    """Return Verto / WebRTC login credentials for the authenticated user.

    Contract C1. The response contains everything the browser softphone needs:
    - login: ``<ext>@customer_<id>.voiceplatform.local``
    - password: the extension's dedicated SIP password (``extensions.sip_password``,
      a random secret — NEVER the voicemail PIN)
    - extension, display_name
    - ws_url: the FreeSWITCH Verto WebSocket endpoint
    - ice_servers: STUN and optional TURN servers for NAT traversal

    Only the user the extension is linked to receives its credentials, and
    only for an extension of the customer their softphone belongs to: a
    tenant's customer, or a platform administrator's home customer. An
    administrator without a home customer gets the one extension linked to
    them (``POST /extensions/staff-extension``).

    Status codes:
    - 200: credentials returned successfully
    - 403: customer does not have UCaaS access at all (hide everything)
    - 404: user has no active extension (chat-only user; show chat, not softphone)
    """
    user_id = int(user["sub"])
    is_admin = user.get("role") == "admin"

    # --- Step 1: UCaaS entitlement at the customer level FIRST ---
    # 403 = no UCaaS, frontend hides the entire Communications sidebar. (The
    # router is also mounted behind the require_ucaas gate; this keeps the
    # handler safe on its own.)
    if not is_admin and not await customer_has_ucaas(comms_customer):
        raise HTTPException(status_code=403, detail="product_not_enabled")

    # --- Step 2: Look up the active extension LINKED TO THIS USER ---
    # 404 = user has UCaaS but no extension yet (chat-only user).
    row = await db.fetch_one(
        """SELECT e.id, e.extension, e.customer_id, e.display_name, e.status
           FROM extensions e
           JOIN customers c ON c.id = e.customer_id
           WHERE e.user_id = $1::int AND e.status = 'active'
             AND c.status = 'active'
             AND ($2::int IS NULL OR e.customer_id = $2::int)
           ORDER BY e.id
           LIMIT 1""",
        user_id, comms_customer,
    )
    if not row:
        raise HTTPException(
            status_code=404,
            detail="No active extension assigned to your account",
        )

    ext = dict(row)

    # Multi-tenant domain: customer_{id}.voiceplatform.local — FreeSWITCH
    # resolves the extension in the customer's namespace via the mod_xml_curl
    # directory (routers/freeswitch.py).
    customer_domain = sip_credentials.sip_domain(ext["customer_id"])
    login = f"{ext['extension']}@{customer_domain}"

    # The dedicated SIP password (generated for rows that predate the column).
    password = await sip_credentials.ensure_sip_password(ext["id"])
    if not password:
        raise HTTPException(status_code=503, detail="Softphone credentials are not available")

    # When the frontend is on HTTPS, browsers block insecure ws:// connections
    # (mixed content). Detect this via X-Forwarded-Proto (set by nginx) and
    # return the WSS URL proxied through nginx instead of direct ws:// to FS.
    # Nginx passes $http_host (includes port) so host header has host:port.
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    if proto == "https":
        host = request.headers.get("host", "localhost")
        ws_url = f"wss://{host}/ws/verto/"
    else:
        ws_url = VERTO_WS_URL

    ice_servers = _build_ice_servers(user_id)

    return {
        "ws_url": ws_url,
        "login": login,
        "password": password,
        "display_name": ext["display_name"] or ext["extension"],
        "extension": ext["extension"],
        "extension_id": ext["id"],
        "customer_domain": customer_domain,
        # Both keys returned: snake_case for existing clients, camelCase
        # `iceServers` for the standard RTCPeerConnection config shape.
        "ice_servers": ice_servers,
        "iceServers": ice_servers,
    }
