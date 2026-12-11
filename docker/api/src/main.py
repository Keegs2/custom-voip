"""
RCF Platform API - Production FastAPI Application
Stripped to RCF-only services for RCF-V1 deployment
"""
import os
import re
import time
import asyncio
import orjson
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, ORJSONResponse
from starlette.middleware.cors import CORSMiddleware
import logging

from db.database import init_db, close_db
from db.redis_client import init_redis, close_redis
from routers import (
    rcf, calls, trunks, cdrs, customers, health,
    auth, search, number_inventory,
    carriers, rates, tiers, sipp, sbc, homer,
    onboarding, freeswitch,
    # UCaaS routers (restored on top of the RCF-V1 base — additive)
    ivr, api_dids, extensions, presence, voicemail, webrtc,
    # The caller's own softphone call: add a person (three-way calling)
    softphone_calls,
    # Universal Call Flow Builder — product-agnostic flow store (admin-only)
    call_flows,
    # Phase 6 — media plane: standalone call recording ingest + serve
    recordings,
    # Phase 8 — read-only observability for the UI
    queues, media,
    # Calendar integration (read-only, per-user OAuth: Google + Microsoft)
    calendar,
    # Leapfrog wave: toll-free/RespOrg, least-cost outbound
    tollfree, lco,
    # Build-a-Bot (docs/BUILD_A_BOT_CONTRACT.md) — replaced the retired AI Voice Agents
    bots,
    # Payments/monetary system (Wave 1: read-only ledger + balance)
    billing,
    # Payments DEMO (§9): exec-facing simulation of all rails (PAYMENTS_DEMO_MODE-gated)
    payments,
    # Payphone: admin-only proxy to the x402 demo (docs/PAYPHONE_TAB_CONTRACT.md)
    payphone,
)
from routers.chat import router as chat_router
from routers.conference import router as conference_router
from routers.documents import router as documents_router
from middleware.auth import JWTAuthMiddleware
from middleware.body_limit import BodySizeLimitMiddleware, MULTIPART_OVERHEAD
from auth.dependencies import (
    mutations_require_writer, require_ucaas, require_api_product,
    require_trunk_product, require_rcf_product, require_voicemail,
    require_bots, require_bots_switch, customer_has_ucaas,
)
from auth.ingest import ws_ingest_secret_ok
from services.bots.store import BotIssuesError
from services import payphone as payphone_service

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize and cleanup resources."""
    logger.info("Starting RCF Platform API...")

    # PROD-4: fail-fast in production (loud-warn in dev) if any guarded secret is
    # still a dev sentinel (TURN_SECRET / STORAGE_SECRET_KEY / INGEST_SHARED_SECRET).
    # Mirrors the JWT_SECRET_KEY / ESL ClueCon hard-fail pattern.
    from config_guard import assert_production_secrets
    assert_production_secrets()

    # Initialize database pool
    await init_db()
    logger.info("Database pool initialized")

    # Initialize Redis
    await init_redis()
    logger.info("Redis connection initialized")

    # First-admin bootstrap (contract C5): no init script seeds a login. When
    # the users table has no admin and BOOTSTRAP_ADMIN_EMAIL +
    # BOOTSTRAP_ADMIN_PASSWORD (>= 12 chars) are set, create it. Logs the email
    # only. Never fatal: a schema that is not there yet must not stop the API.
    try:
        from services.bootstrap import ensure_bootstrap_admin
        await ensure_bootstrap_admin()
    except Exception:
        logger.warning("Bootstrap admin check failed", exc_info=True)

    # Hosted call flows (contract C3): voice_url rows written with the old
    # ``http://api:8000`` literal are repointed at FS_API_BASE_URL, once.
    try:
        from services import hosted_flows
        rewritten = await hosted_flows.rewrite_legacy_webhook_urls()
        logger.info(
            "Hosted-flow voice_url rewrite: %d row(s) repointed at FS_API_BASE_URL",
            rewritten,
        )
    except Exception:
        logger.warning("Hosted-flow voice_url rewrite failed", exc_info=True)

    # Programmable Voice flows: the voice URL of a number (or of a call still
    # in the queue) that runs a flow is rebuilt from the flow id, so a changed
    # FS_API_BASE_URL does not strand it.
    try:
        from pv.flows import store as pv_flow_store
        rebuilt = await pv_flow_store.rebuild_voice_urls()
        logger.info("Flow voice URL rebuild: %d row(s) rewritten", rebuilt)
    except Exception:
        logger.warning("Flow voice URL rebuild failed", exc_info=True)

    # Ensure object-storage buckets exist (voicemail / recordings / uploads).
    # Runs in a thread so the blocking boto3 startup retry loop does not stall
    # the event loop. Storage being unavailable degrades media features but must
    # not crash the API, so failures are logged, not fatal.
    try:
        from services import storage
        await asyncio.to_thread(storage.ensure_buckets)
        logger.info("Object storage buckets ensured")
    except Exception:
        logger.warning(
            "Object storage bucket initialization failed — media upload/serve "
            "features will be degraded until storage is reachable",
            exc_info=True,
        )

    # UCaaS WebSocket fanout background tasks (presence + chat). These are
    # independent of the always-200 health path (health.py never touches them),
    # and each self-reconnects with backoff if Redis drops (see risk C-8).
    presence_task = asyncio.create_task(_presence_subscriber())
    logger.info("Presence WebSocket subscriber started")
    chat_task = asyncio.create_task(_chat_subscriber())
    logger.info("Chat WebSocket subscriber started")
    presence_cleanup_task = asyncio.create_task(_presence_ttl_cleanup())
    logger.info("Presence TTL cleanup task started")

    # Phase 5 — persistent async ESL control plane. Starts the single inbound
    # event consumer (live-call registry + command channel). start() spawns a
    # supervised background task and returns immediately; it NEVER blocks startup
    # or crashes when FreeSWITCH is unreachable (e.g. Docker Desktop host-net
    # isolation locally, or FS down in prod) — it just retries with backoff and
    # reports connected:false on /health.
    try:
        from services.esl_client import start_esl_consumer
        await start_esl_consumer()
        logger.info("ESL event consumer started")
    except Exception:
        logger.warning(
            "ESL consumer failed to start — call control/live events degraded "
            "until FreeSWITCH is reachable",
            exc_info=True,
        )

    # Build-a-Bot background work (result replay, email + webhook outbox,
    # outbound dialler, transcript retention). Never blocks startup.
    from services.bots import worker as bots_worker
    bots_worker.start()
    logger.info("Build-a-Bot worker started")

    # Programmable Voice (docs/PV_FOUNDATION_CONTRACT.md): the call-event
    # consumer and the dispatcher that places queued calls, then the callback
    # delivery worker. Never blocks startup.
    from pv import delivery as pv_delivery, worker as pv_worker
    await pv_worker.start()
    await pv_delivery.start()
    logger.info("Programmable Voice workers started")

    yield

    # Cleanup
    logger.info("Shutting down...")
    await pv_delivery.stop()
    await pv_worker.stop()
    await bots_worker.stop()
    await payphone_service.close_client()
    presence_task.cancel()
    chat_task.cancel()
    presence_cleanup_task.cancel()
    for task in (presence_task, chat_task, presence_cleanup_task):
        try:
            await task
        except asyncio.CancelledError:
            pass
    try:
        from services.esl_client import stop_esl_consumer
        await stop_esl_consumer()
    except Exception:
        logger.debug("ESL consumer shutdown error", exc_info=True)
    await close_db()
    await close_redis()


app = FastAPI(
    title="Granite CRAG API",
    version="1.0.0",
    description="Granite CRAG platform API",
    lifespan=lifespan,
    default_response_class=ORJSONResponse,  # 10x faster JSON serialization
    docs_url=None,    # Disabled — served via custom dark-themed route below
    redoc_url=None,   # Disabled — served via custom dark-themed route below
    # The portal's routes (/v1 and unprefixed, admin routes included) are not
    # documented publicly. /openapi.json below serves the public API's
    # document instead; app.openapi() still describes every route for tests.
    openapi_url=None,
)

# Docs toggle — set ENABLE_DOCS=false in production to disable Swagger UI / ReDoc
ENABLE_DOCS = os.getenv("ENABLE_DOCS", "true").lower() == "true"

# CORS — restrict origins via env var; defaults to localhost for dev safety
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:8080").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# JWT Authentication (runs after CORS so preflight still works)
app.add_middleware(JWTAuthMiddleware)

# Upload size caps, enforced at the transport BEFORE the body is read (added
# last = outermost). Each cap is the route's own per-file limit plus room for
# the multipart envelope; the handlers still apply the exact per-file limit.
from services.upload_security import CHAT_MAX_FILE_SIZE, DOCUMENTS_MAX_FILE_SIZE  # noqa: E402
from routers.voicemail import GREETING_MAX_BYTES  # noqa: E402

FS_UPLOAD_MAX_BYTES = int((os.getenv("FS_UPLOAD_MAX_BYTES") or "").strip() or 50 * 1024 * 1024)  # empty = default

app.add_middleware(
    BodySizeLimitMiddleware,
    rules=[
        ("POST", re.compile(r"^/chat/upload$"), CHAT_MAX_FILE_SIZE + MULTIPART_OVERHEAD),
        ("POST", re.compile(r"^/documents/upload$"), DOCUMENTS_MAX_FILE_SIZE + MULTIPART_OVERHEAD),
        ("POST", re.compile(r"^/voicemail/mailboxes/[0-9]+/greetings$"),
         GREETING_MAX_BYTES + MULTIPART_OVERHEAD),
        # FreeSWITCH deposits (a voicemail message / greeting recording).
        ("POST", re.compile(r"^/voicemail/ingest$"), FS_UPLOAD_MAX_BYTES),
        ("POST", re.compile(r"^/voicemail/greetings/ingest$"), FS_UPLOAD_MAX_BYTES),
        # Build-a-Bot conversation results (transcripts are text; 8 MB is ample).
        ("POST", re.compile(r"^/bots/fs/conversations$"), 8 * 1024 * 1024),
    ],
)


# Request timing middleware
@app.middleware("http")
async def add_timing_header(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    duration = (time.perf_counter() - start) * 1000
    response.headers["X-Response-Time-Ms"] = f"{duration:.2f}"
    return response


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
# Every router is mounted at /v1/<prefix> and the bare prefix. Two kinds of
# router-level gate are attached here (contract C5), so a route added to a
# router later is covered without anyone remembering to add a dependency:
#
#   WRITER   mutations_require_writer — a POST/PUT/PATCH/DELETE from a
#            ``readonly`` login is refused (403) unless the route is on the
#            short read-like allowlist in auth/dependencies.py.
#   product  require_ucaas / require_api_product / require_trunk_product /
#            require_rcf_product / require_voicemail — 403
#            {"detail": "product_not_enabled"} when the caller's customer does
#            not have the product. Platform admins are exempt.
#
# FreeSWITCH-facing routes inside these routers (ingest, hosted-flow webhook,
# signed-token streams) carry no session; the gates do not apply to them and
# they authenticate with the ingest secret / their own token.
WRITER = Depends(mutations_require_writer)
UCAAS = Depends(require_ucaas)
API_PRODUCT = Depends(require_api_product)
TRUNK_PRODUCT = Depends(require_trunk_product)
RCF_PRODUCT = Depends(require_rcf_product)
VOICEMAIL = Depends(require_voicemail)
BOTS_SWITCH = Depends(require_bots_switch)
BOTS = Depends(require_bots)


def _mount(router, prefix: str, tag: str, *gates) -> None:
    """Mount ``router`` at /v1<prefix> and <prefix> behind ``gates``."""
    deps = list(gates)
    app.include_router(router, prefix=f"/v1{prefix}", tags=[tag], dependencies=deps)
    app.include_router(router, prefix=prefix, tags=[tag], dependencies=deps)


# Session / health (no gates: login, own profile, ws-ticket)
_mount(auth.router, "/auth", "Auth")
app.include_router(health.router, tags=["Health"])

# Core products
_mount(customers.router, "/customers", "Customers", WRITER)
_mount(rcf.router, "/rcf", "RCF", WRITER, RCF_PRODUCT)
# calls: the API-product gate is per route (the /live view is a UCaaS surface).
_mount(calls.router, "/calls", "Calls", WRITER)
_mount(trunks.router, "/trunks", "SIP Trunks", WRITER, TRUNK_PRODUCT)
_mount(cdrs.router, "/cdrs", "CDRs", WRITER)
_mount(search.router, "/search", "Search", WRITER)
_mount(number_inventory.router, "/numbers", "Number Inventory", WRITER)

# Carrier, Rate, Tier, and SIPp management routers (admin-only routes)
_mount(carriers.router, "/carriers", "Carriers", WRITER)
_mount(rates.router, "/rates", "Rates", WRITER)
_mount(tiers.router, "/tiers", "Tiers", WRITER)
_mount(sipp.router, "/sipp", "SIPp", WRITER)
_mount(sbc.router, "/sbc", "SBC", WRITER)
_mount(homer.router, "/homer", "Homer", WRITER)
_mount(onboarding.router, "/onboarding", "Onboarding", WRITER)

# Programmable voice (API product)
_mount(ivr.router, "/ivr", "IVR Builder", WRITER, API_PRODUCT)
_mount(call_flows.router, "/call-flows", "Call Flow Builder", WRITER)
_mount(api_dids.router, "/api-dids", "API DIDs", WRITER, API_PRODUCT)

# UCaaS
_mount(extensions.router, "/extensions", "Extensions", WRITER, UCAAS)
_mount(presence.router, "/presence", "Presence", WRITER, UCAAS)
_mount(webrtc.router, "/webrtc", "WebRTC", UCAAS)
# The caller's own softphone call (add a person / who is on it / own mute and
# hold in a conference). Every route checks the call is the caller's own.
_mount(softphone_calls.router, "/softphone", "Softphone calls", WRITER, UCAAS)
_mount(chat_router, "/chat", "Chat", WRITER, UCAAS)
_mount(conference_router, "/conferences", "Conferences", WRITER, UCAAS)
_mount(documents_router, "/documents", "Documents", WRITER, UCAAS)
# Standalone call recordings (FS ingest + tenant-scoped playback)
_mount(recordings.router, "/recordings", "Recordings", WRITER, UCAAS)
# Read-only observability for the UI (live queues + media streams). Live calls
# live on the calls router (/v1/calls/live).
_mount(queues.router, "/queues", "Queues", WRITER, UCAAS)
_mount(media.router, "/media", "Media", WRITER, UCAAS)
# Calendar — read-only, per-user OAuth. /callback/{provider} is JWT-exempt in
# middleware (signed state + server-side nonce).
_mount(calendar.router, "/calendar", "Calendar", WRITER, UCAAS)

# Voicemail keeps its own entitlement: voicemail_enabled OR UCaaS.
_mount(voicemail.router, "/voicemail", "Voicemail", WRITER, VOICEMAIL)

# Build-a-Bot. Order matters: /bots/status and the FreeSWITCH ingest are
# mounted before the gated router so neither is ever read as /bots/{bot_id}.
#   status  — writer gate only (never 404 for a signed-in user)
#   fs      — FreeSWITCH result ingest, ingest-secret auth, JWT-exempt
#   router  — BOTS_ENABLED switch (404 when off), writer gate, bots_enabled (403)
_mount(bots.status_router, "/bots", "Build-a-Bot", WRITER)
_mount(bots.fs_router, "/bots", "Build-a-Bot")
_mount(bots.router, "/bots", "Build-a-Bot", BOTS_SWITCH, WRITER, BOTS)
app.add_exception_handler(BotIssuesError, bots.issues_handler)
_mount(tollfree.router, "/toll-free", "Toll-Free / RespOrg", WRITER)
_mount(lco.router, "/lco", "Least-Cost Outbound", WRITER)
# Payments — read-only ledger/balance.
_mount(billing.router, "/billing", "Billing", WRITER)
# Payments DEMO — simulation of the payment rails. Dormant unless
# PAYMENTS_DEMO_MODE=true; mutations are admin / demo-customer only.
_mount(payments.router, "/payments", "Payments", WRITER)
# Payphone — the x402 demo inside the portal. Platform administrators only
# (require_admin on the router); the proxy holds the demo's token.
_mount(payphone.router, "/payphone", "Payphone", WRITER)

# FreeSWITCH mod_xml_curl gateway. Mounted at /freeswitch (JWT-exempt in
# middleware; the directory authenticates with HTTP Basic = ingest secret).
# Always returns HTTP 200 so mod_xml_curl never logs a per-call HTTP error.
app.include_router(freeswitch.router, prefix="/freeswitch", tags=["FreeSWITCH"])


# The public API (docs/PV_FOUNDATION_CONTRACT.md K6): its own application,
# with its own authentication (API keys), conventions and OpenAPI document.
from pv.app import MOUNT_PATH as PV_MOUNT_PATH, app as pv_app  # noqa: E402

app.mount(PV_MOUNT_PATH, pv_app)


@app.get("/openapi.json", include_in_schema=False)
async def public_openapi():
    """The public reference: the /v2 routes and nothing else."""
    return pv_app.openapi()


@app.get("/")
async def root():
    return {"message": "Granite CRAG API", "version": "1.0.0"}


# ---------------------------------------------------------------------------
# WebSocket: Real-time presence updates
# ---------------------------------------------------------------------------

class PresenceConnectionManager:
    """Manages WebSocket connections for presence pub/sub fanout.

    Each connection is tagged with the customer id bound in its ticket (a
    tenant's customer, or a platform administrator's home customer), and an
    update is sent ONLY to connections of the SAME customer. There is no
    "see everything" connection: a ticket without a customer id is refused
    before it gets here (close code 4003).
    """

    def __init__(self):
        # Map of websocket -> {"customer_id": int, "user_id": int}
        self.active: dict[WebSocket, dict] = {}

    async def connect(self, websocket: WebSocket, user_info: dict):
        """Register an ALREADY-ACCEPTED socket."""
        self.active[websocket] = user_info

    def disconnect(self, websocket: WebSocket):
        self.active.pop(websocket, None)

    async def broadcast(self, message: dict):
        """Send a presence update to all connections that should see it."""
        source_customer_id = message.get("customer_id")
        if source_customer_id is None:
            return  # an update with no customer belongs to nobody's feed
        payload = orjson.dumps(message)

        stale: list[WebSocket] = []
        for ws, info in list(self.active.items()):
            # Strictly the same customer — never a wildcard.
            if info.get("customer_id") is None or info["customer_id"] != source_customer_id:
                continue
            try:
                await ws.send_bytes(payload)
            except Exception:
                stale.append(ws)

        for ws in stale:
            self.disconnect(ws)


presence_manager = PresenceConnectionManager()


async def _presence_subscriber():
    """Background task: subscribe to Redis presence channel and fan out."""
    from db.redis_client import get_client

    while True:
        try:
            rc = await get_client()
            pubsub = rc.pubsub()
            await pubsub.subscribe("presence:updates")

            async for msg in pubsub.listen():
                if msg["type"] != "message":
                    continue
                try:
                    data = orjson.loads(msg["data"])
                    await presence_manager.broadcast(data)
                except Exception:
                    logging.getLogger(__name__).debug(
                        "Failed to broadcast presence message", exc_info=True
                    )

        except asyncio.CancelledError:
            break
        except Exception:
            logging.getLogger(__name__).warning(
                "Presence subscriber reconnecting in 2s", exc_info=True
            )
            await asyncio.sleep(2)


async def _presence_ttl_cleanup():
    """Background task: every 30 seconds, find presence rows that have gone
    stale (updated_at older than 60s) and flip them to 'offline'.

    Publishes each status change to Redis so WebSocket subscribers get
    real-time notification of the transition.
    """
    from db.database import fetch_all, execute
    from db.redis_client import get_client

    while True:
        try:
            await asyncio.sleep(30)

            # Find and update stale rows in one atomic UPDATE .. RETURNING
            stale_rows = await fetch_all(
                """UPDATE presence_status
                   SET status = 'offline', updated_at = NOW()
                   WHERE status != 'offline'
                     AND updated_at < NOW() - INTERVAL '60 seconds'
                   RETURNING user_id""",
            )

            if not stale_rows:
                continue

            logger.info(
                "Presence TTL cleanup: set %d stale user(s) to offline",
                len(stale_rows),
            )

            # Publish each transition to Redis for WebSocket fanout
            try:
                rc = await get_client()
                for row in stale_rows:
                    # Look up customer_id for proper WebSocket scoping
                    user_row = await fetch_all(
                        "SELECT customer_id FROM users WHERE id = $1",
                        row["user_id"],
                    )
                    customer_id = user_row[0]["customer_id"] if user_row else None

                    payload = orjson.dumps({
                        "user_id": row["user_id"],
                        "status": "offline",
                        "status_message": None,
                        "updated_at": None,
                        "customer_id": customer_id,
                    }).decode()
                    await rc.publish("presence:updates", payload)
            except Exception:
                logger.warning(
                    "Failed to publish stale-presence updates to Redis",
                    exc_info=True,
                )

        except asyncio.CancelledError:
            break
        except Exception:
            logger.warning(
                "Presence TTL cleanup error, retrying in 30s", exc_info=True
            )


# Close codes (contract C5)
WS_CLOSE_BAD_TICKET = 4001      # missing / invalid / expired ticket
WS_CLOSE_NOT_ENTITLED = 4003    # valid ticket, but not entitled to this feed


async def _ws_ticket_claims(websocket: WebSocket) -> dict | None:
    """Accept the socket, then validate its ``?ticket=`` (contract C5).

    ``/ws/chat`` and ``/ws/presence`` accept ONLY a ticket minted by
    ``POST /auth/ws-ticket`` (``typ: "ws"``, 60 s). The old ``?token=`` session
    parameter is gone — a session token in the URL is not accepted.

    The socket is accepted FIRST so that the close code actually reaches the
    browser (a close before accept is just a failed handshake, and the client
    could not tell 4001 from 4003). Returns the claims, or None after closing
    with 4001.
    """
    from auth.security import decode_typed_token, TOKEN_TYPE_WS
    from jose import JWTError

    await websocket.accept()
    ticket = websocket.query_params.get("ticket")
    try:
        if not ticket:
            raise JWTError("missing ticket")
        claims = decode_typed_token(ticket, TOKEN_TYPE_WS)
        int(claims["sub"])
    except (JWTError, KeyError, TypeError, ValueError):
        await websocket.close(code=WS_CLOSE_BAD_TICKET, reason="Invalid or expired ticket")
        return None
    return claims


async def _ws_entitled(claims: dict) -> bool:
    """UCaaS entitlement for a WebSocket ticket (admins exempt)."""
    if claims.get("role") == "admin":
        return True
    try:
        return await customer_has_ucaas(claims.get("customer_id"))
    except Exception:
        logger.warning("WebSocket entitlement check failed", exc_info=True)
        return False


@app.websocket("/ws/presence")
async def presence_websocket(websocket: WebSocket):
    """Real-time presence updates over WebSocket.

    Authentication: ``ws://host/ws/presence?ticket=<POST /auth/ws-ticket>``.

    The feed is ALWAYS scoped to the customer bound in the ticket: a tenant's
    customer, or the home customer of a platform administrator who has one. A
    ticket with no customer id (an administrator without a home customer)
    closes 4003 — there is no cross-customer presence feed.

    After connecting, the server pushes presence change events as JSON:
        {"user_id": 1, "status": "busy", "status_message": "In a meeting", ...}
    """
    claims = await _ws_ticket_claims(websocket)
    if claims is None:
        return

    customer_id = claims.get("customer_id")
    if customer_id is None or not await _ws_entitled(claims):
        await websocket.close(code=WS_CLOSE_NOT_ENTITLED, reason="Not entitled")
        return

    user_info = {
        "user_id": int(claims["sub"]),
        "customer_id": int(customer_id),
    }

    await presence_manager.connect(websocket, user_info)
    try:
        # Keep connection alive; client can send pings or text (ignored)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        presence_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# WebSocket: Real-time chat messaging
# ---------------------------------------------------------------------------

class ChatConnectionManager:
    """Manages WebSocket connections for chat message fanout.

    A user can have multiple active connections (e.g. multiple browser tabs).
    An event is sent to the connections of the conversation's participants
    whose ticket is bound to the conversation's customer, the same scope the
    REST routes apply (``get_comms_customer``). A connection with no customer
    is a platform administrator without a home customer (any other ticket
    without one is refused with 4003) and receives every conversation they
    take part in.
    """

    def __init__(self):
        # Map of user_id -> set of (websocket, customer_id)
        self.connections: dict[int, set[tuple[WebSocket, int | None]]] = {}
        # Reverse map for fast disconnect
        self._ws_to_user: dict[WebSocket, int] = {}

    async def connect(self, websocket: WebSocket, user_id: int, customer_id: int | None):
        """Register an ALREADY-ACCEPTED socket."""
        if user_id not in self.connections:
            self.connections[user_id] = set()
        self.connections[user_id].add((websocket, customer_id))
        self._ws_to_user[websocket] = user_id

    def disconnect(self, websocket: WebSocket):
        user_id = self._ws_to_user.pop(websocket, None)
        if user_id is not None and user_id in self.connections:
            self.connections[user_id] = {
                (ws, cid) for ws, cid in self.connections[user_id] if ws is not websocket
            }
            if not self.connections[user_id]:
                del self.connections[user_id]

    async def broadcast_to_user(self, user_id: int, customer_id: int | None, data: bytes):
        """Send raw bytes to the user's connections that may see an event of
        ``customer_id`` (the conversation's customer)."""
        conns = self.connections.get(user_id)
        if not conns:
            return
        stale: list[WebSocket] = []
        for ws, cid in list(conns):
            if cid is not None and cid != customer_id:
                continue
            try:
                await ws.send_bytes(data)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)


chat_manager = ChatConnectionManager()


async def _chat_subscriber():
    """Background task: subscribe to Redis chat channels and fan out to
    connected WebSocket clients."""
    from db.redis_client import get_client

    while True:
        try:
            rc = await get_client()
            pubsub = rc.pubsub()
            await pubsub.subscribe("chat:events", "chat:typing")

            async for msg in pubsub.listen():
                if msg["type"] != "message":
                    continue
                try:
                    data = orjson.loads(msg["data"])

                    # Both channels carry the conversation's customer and
                    # its participant_user_ids for targeting.
                    participant_ids = data.get("participant_user_ids", [])
                    customer_id = data.get("customer_id")
                    payload = orjson.dumps(data)

                    for uid in participant_ids:
                        await chat_manager.broadcast_to_user(uid, customer_id, payload)

                except Exception:
                    logging.getLogger(__name__).debug(
                        "Failed to broadcast chat message", exc_info=True
                    )

        except asyncio.CancelledError:
            break
        except Exception:
            logging.getLogger(__name__).warning(
                "Chat subscriber reconnecting in 2s", exc_info=True
            )
            await asyncio.sleep(2)


@app.websocket("/ws/chat")
async def chat_websocket(websocket: WebSocket):
    """Real-time chat updates over WebSocket.

    Authentication: ``ws://host/ws/chat?ticket=<POST /auth/ws-ticket>``.
    Close codes: 4001 invalid/expired ticket, 4003 not entitled (no UCaaS).

    After connecting, the server pushes chat events as JSON:
        {"type": "new_message", "conversation_id": 1, "message": {...}, ...}
        {"type": "typing", "conversation_id": 1, "user_id": 5, ...}
        {"type": "read_receipt", ...}
        {"type": "message_edited", ...}
        {"type": "message_deleted", ...}
    """
    claims = await _ws_ticket_claims(websocket)
    if claims is None:
        return
    if not await _ws_entitled(claims):
        await websocket.close(code=WS_CLOSE_NOT_ENTITLED, reason="Not entitled")
        return

    user_id = int(claims["sub"])
    customer_id = claims.get("customer_id")

    await chat_manager.connect(
        websocket, user_id, int(customer_id) if customer_id is not None else None
    )
    try:
        # Keep connection alive; client can send pings or text (ignored)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        chat_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# WebSocket: media plane — mod_audio_stream audio fork sink (Phase 6)
# ---------------------------------------------------------------------------

@app.websocket("/ws/media/{call_uuid}")
async def media_websocket(websocket: WebSocket, call_uuid: str):
    """Audio-fork sink for FreeSWITCH ``mod_audio_stream`` (Phase 6 media plane).

    FS connects here and streams raw L16 PCM frames (binary). The consumer counts
    frames + bytes, estimates duration, and feeds each frame to a pluggable STT
    hook (no-op default; a real vendor is wired via ``STT_BACKEND`` later).

    Auth (MEDIUM-5): media forks arrive from FreeSWITCH WITHOUT a JWT, so — like
    the CDR/recording ingest — this endpoint is
    authenticated by the shared ``INGEST_SHARED_SECRET`` (constant-time), supplied
    via the ``X-Ingest-Secret`` header (preferred) or the ``?k=`` query param.
    Fail closed: an unset or short secret refuses every connection.
    An optional ``?rate=`` query param sets the PCM sample rate (default 8000 Hz).

    NOTE (Docker Desktop): host-net FreeSWITCH cannot reach the bridged API
    container, so the live FS→API fork is verified in prod, not locally — the
    consumer (services.media.consume_media_stream) is unit-tested with a synthetic
    in-process WebSocket. Same isolation noted for the ESL consumer.
    """
    from services.media import consume_media_stream

    # Reject BEFORE accept → clean handshake rejection, no consumer spun up.
    if not ws_ingest_secret_ok(websocket):
        await websocket.close(code=4401, reason="unauthorized")
        return

    await websocket.accept()
    try:
        sample_rate = int(websocket.query_params.get("rate", "8000"))
    except (TypeError, ValueError):
        sample_rate = 8000

    stats = await consume_media_stream(websocket, call_uuid, sample_rate=sample_rate)
    logger.info(
        "Media WS closed call=%s frames=%d bytes=%d duration_ms=%d",
        call_uuid, stats["frames"], stats["bytes"], stats["duration_ms"],
    )


# ---------------------------------------------------------------------------
# Custom dark-themed Swagger UI and ReDoc
# ---------------------------------------------------------------------------

SWAGGER_HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Granite CRAG API</title>
    <meta charset="utf-8"/>
    <meta name="viewport" content="width=device-width, initial-scale=1"/>
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css"/>
    <style>
        /* Dark theme overrides matching our dashboard */
        html, body {
            background: #0f1117;
            color: #e2e8f0;
        }
        .swagger-ui {
            color: #e2e8f0;
        }
        .swagger-ui .topbar {
            display: none;
        }
        .swagger-ui .info {
            margin: 20px 0;
        }
        .swagger-ui .info .title {
            color: #e2e8f0;
        }
        .swagger-ui .info .description p {
            color: #718096;
        }
        .swagger-ui .info a {
            color: #3b82f6;
        }
        .swagger-ui .scheme-container {
            background: #1a1d27;
            box-shadow: none;
            border: 1px solid #2a2f45;
            border-radius: 8px;
            padding: 10px 20px;
        }
        .swagger-ui .opblock-tag {
            color: #e2e8f0;
            border-bottom: 1px solid #2a2f45;
        }
        .swagger-ui .opblock-tag:hover {
            background: rgba(59,130,246,0.05);
        }
        /* GET - blue */
        .swagger-ui .opblock.opblock-get {
            background: rgba(59,130,246,0.08);
            border-color: rgba(59,130,246,0.3);
        }
        .swagger-ui .opblock.opblock-get .opblock-summary {
            border-color: rgba(59,130,246,0.3);
        }
        /* POST - green */
        .swagger-ui .opblock.opblock-post {
            background: rgba(34,197,94,0.08);
            border-color: rgba(34,197,94,0.3);
        }
        .swagger-ui .opblock.opblock-post .opblock-summary {
            border-color: rgba(34,197,94,0.3);
        }
        /* PUT - amber */
        .swagger-ui .opblock.opblock-put {
            background: rgba(245,158,11,0.08);
            border-color: rgba(245,158,11,0.3);
        }
        .swagger-ui .opblock.opblock-put .opblock-summary {
            border-color: rgba(245,158,11,0.3);
        }
        /* DELETE - red */
        .swagger-ui .opblock.opblock-delete {
            background: rgba(239,68,68,0.08);
            border-color: rgba(239,68,68,0.3);
        }
        .swagger-ui .opblock.opblock-delete .opblock-summary {
            border-color: rgba(239,68,68,0.3);
        }
        .swagger-ui .opblock .opblock-summary-path {
            color: #e2e8f0;
        }
        .swagger-ui .opblock .opblock-summary-description {
            color: #718096;
        }
        .swagger-ui .opblock-body {
            background: #1a1d27;
        }
        .swagger-ui .opblock-description-wrapper,
        .swagger-ui .opblock-section-header {
            background: #1a1d27;
            color: #e2e8f0;
        }
        .swagger-ui .opblock-section-header h4 {
            color: #e2e8f0;
        }
        .swagger-ui table thead tr td,
        .swagger-ui table thead tr th {
            color: #718096;
            border-bottom: 1px solid #2a2f45;
        }
        .swagger-ui .parameter__name,
        .swagger-ui .parameter__type,
        .swagger-ui .parameter__in {
            color: #e2e8f0;
        }
        .swagger-ui .parameter__name.required span {
            color: #ef4444;
        }
        .swagger-ui textarea, .swagger-ui input[type=text], .swagger-ui input[type=file] {
            background: #1e2130;
            color: #e2e8f0;
            border: 1px solid #2a2f45;
            border-radius: 4px;
        }
        .swagger-ui textarea:focus, .swagger-ui input[type=text]:focus {
            border-color: #3b82f6;
            outline: none;
        }
        .swagger-ui select {
            background: #1e2130;
            color: #e2e8f0;
            border: 1px solid #2a2f45;
        }
        .swagger-ui .btn {
            border-radius: 4px;
        }
        .swagger-ui .btn.execute {
            background: #3b82f6;
            border-color: #3b82f6;
            color: #fff;
        }
        .swagger-ui .btn.execute:hover {
            background: #2563eb;
        }
        .swagger-ui .responses-inner {
            background: #1a1d27;
        }
        .swagger-ui .response-col_status {
            color: #e2e8f0;
        }
        .swagger-ui .response-col_description {
            color: #718096;
        }
        .swagger-ui .highlight-code {
            background: #0d0f15;
            border-radius: 4px;
        }
        .swagger-ui .highlight-code .microlight {
            background: #0d0f15;
            color: #e2e8f0;
        }
        .swagger-ui .model-box {
            background: #1a1d27;
        }
        .swagger-ui .model {
            color: #e2e8f0;
        }
        .swagger-ui .model-title {
            color: #e2e8f0;
        }
        .swagger-ui .model .property {
            color: #3b82f6;
        }
        .swagger-ui section.models {
            border: 1px solid #2a2f45;
            border-radius: 8px;
        }
        .swagger-ui section.models h4 {
            color: #e2e8f0;
        }
        .swagger-ui .loading-container .loading {
            color: #3b82f6;
        }
        .swagger-ui .loading-container .loading::after {
            border-color: #3b82f6 transparent transparent;
        }
        /* Try it out button */
        .swagger-ui .try-out__btn {
            color: #3b82f6;
            border-color: #3b82f6;
        }
        .swagger-ui .try-out__btn:hover {
            background: rgba(59,130,246,0.1);
        }
        /* Response body */
        .swagger-ui .microlight {
            background: #0d0f15 !important;
            color: #e2e8f0 !important;
        }
        /* Copy button */
        .swagger-ui .copy-to-clipboard {
            background: #1e2130;
        }
        /* Model toggle */
        .swagger-ui .model-toggle::after {
            background: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'%3E%3Cpath fill='%23e2e8f0' d='M10 6L8.59 7.41 13.17 12l-4.58 4.59L10 18l6-6z'/%3E%3C/svg%3E") center no-repeat;
        }
        /* Authorization */
        .swagger-ui .auth-wrapper {
            background: #1a1d27;
        }
        .swagger-ui .dialog-ux .modal-ux {
            background: #1a1d27;
            border: 1px solid #2a2f45;
            color: #e2e8f0;
        }
        .swagger-ui .dialog-ux .modal-ux-header h3 {
            color: #e2e8f0;
        }
        /* Version badge */
        .swagger-ui .info .title small.version-stamp {
            background: #3b82f6;
        }
    </style>
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>
        // The docs are served at /docs directly and at /api/docs behind the UI
        // proxy (which strips /api). Everything is derived from where THIS
        // page was loaded, so both work: the spec is fetched next to the page
        // and "Try it out" calls go through the same prefix.
        const apiPrefix = window.location.pathname.replace(/[/]docs[/]?$/, '');
        SwaggerUIBundle({
            url: apiPrefix + '/openapi.json',
            requestInterceptor: (req) => {
                if (!apiPrefix) return req;
                try {
                    const u = new URL(req.url, window.location.origin);
                    if (u.origin === window.location.origin
                            && !u.pathname.startsWith(apiPrefix + '/')) {
                        u.pathname = apiPrefix + u.pathname;
                        req.url = u.toString();
                    }
                } catch (e) { /* leave the request as it is */ }
                return req;
            },
            dom_id: '#swagger-ui',
            presets: [SwaggerUIBundle.presets.apis, SwaggerUIBundle.SwaggerUIStandalonePreset],
            layout: 'BaseLayout',
            docExpansion: 'list',
            defaultModelsExpandDepth: -1,
            syntaxHighlight: { theme: 'monokai' },
            tryItOutEnabled: true,
        });
    </script>
</body>
</html>
"""

REDOC_HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Granite CRAG API</title>
    <meta charset="utf-8"/>
    <meta name="viewport" content="width=device-width, initial-scale=1"/>
    <style>
        body { margin: 0; padding: 0; }
    </style>
</head>
<body>
    <div id="redoc-container"></div>
    <script src="https://cdn.jsdelivr.net/npm/redoc@latest/bundles/redoc.standalone.js"></script>
    <script>
        Redoc.init(window.location.pathname.replace(/[/]redoc[/]?$/, '') + '/openapi.json', {
            theme: {
                colors: { primary: { main: '#3b82f6' } },
                typography: { fontFamily: 'system-ui, -apple-system, sans-serif', fontSize: '15px' },
                sidebar: { backgroundColor: '#0d0f15', textColor: '#e2e8f0' },
                rightPanel: { backgroundColor: '#1a1d27', textColor: '#e2e8f0' },
                schema: { nestedBackground: '#1e2130' },
            },
            scrollYOffset: 0,
            hideDownloadButton: true,
        }, document.getElementById('redoc-container'));
    </script>
</body>
</html>
"""


if ENABLE_DOCS:
    @app.get("/docs", include_in_schema=False)
    async def custom_swagger_ui():
        return HTMLResponse(content=SWAGGER_HTML)

    @app.get("/redoc", include_in_schema=False)
    async def custom_redoc():
        return HTMLResponse(content=REDOC_HTML)
