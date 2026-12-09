"""
JWT Authentication Middleware.
Intercepts all requests (except exempt paths), validates the Bearer token,
and attaches decoded claims to request.state.user for downstream dependencies.

Only a portal SESSION token is a credential here. An API key of the public
API (docs/PV_FOUNDATION_CONTRACT.md K6) is not a session token and is
answered 401 on every route this middleware guards: a machine credential
reaches the ``/v2`` application and nothing else.
"""
import logging
import re
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from jose import JWTError

from auth.security import decode_access_token

logger = logging.getLogger(__name__)

# GET /recordings/{id}/stream (optionally under /v1) — see the carve-out below.
_RECORDING_STREAM_RE = re.compile(r"^(?:/v1)?/recordings/[0-9]+/stream\Z")

# Paths that never require authentication
EXEMPT_PATHS = {
    "/auth/login",
    "/v1/auth/login",
    "/health",
    "/health/detailed",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/",
}


class JWTAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # CORS preflight must always pass through
        if request.method == "OPTIONS":
            return await call_next(request)

        # Exempt static paths
        if path in EXEMPT_PATHS:
            return await call_next(request)

        # The public API is an application of its own, mounted at /v2. It
        # authenticates every request itself (pv.gateway: API key, HTTP Basic
        # or the portal session) and answers in its own error envelope.
        if path == "/v2" or path.startswith("/v2/"):
            return await call_next(request)

        # FreeSWITCH mod_xml_curl endpoints carry no JWT. The directory
        # authenticates with HTTP Basic (user "freeswitch", password = the
        # ingest secret) in the router; the other sections serve nothing.
        if path.startswith("/freeswitch/"):
            return await call_next(request)

        # Allow unauthenticated POST to onboarding intake (public form submission)
        if path in ("/v1/onboarding", "/onboarding") and request.method == "POST":
            return await call_next(request)

        # Exempt FreeSWITCH ingest endpoints (called without auth over Docker network)
        if path.endswith("/cdrs/ingest") or path.endswith("/cdrs/ingest/bulk"):
            return await call_next(request)

        # Exempt the voicemail deposit ingest (FreeSWITCH lib/vm_notify.lua POSTs
        # unauthenticated over the Docker network, same pattern as CDR ingest).
        if path.endswith("/voicemail/ingest"):
            return await call_next(request)

        # Visual Voicemail product (encrypt-on-write) — FS↔API ingest-secret
        # endpoints. JWT-exempt in middleware; the routers validate the shared
        # X-Ingest-Secret header (auth.ingest.ingest_secret_ok), same pattern as
        # the CDR/voicemail/recording ingest above.
        if (path.endswith("/voicemail/resolve")
                or path.endswith("/voicemail/greetings/ingest")
                or path.endswith("/voicemail/pin/verify")):
            return await call_next(request)

        # Decrypt-stream playback carve-out: the <audio src> / <a download> hits
        # these with a SHORT-LIVED scoped vm_play token in the ?t= query param
        # (the browser can't set an Authorization header on a media element).
        # The stream handlers validate the token themselves (typ/id/mailbox/exp/
        # ownership). ONLY the /stream routes are exempt — the auth'd
        # playback-token mint endpoint still requires a JWT. Mirrors the /ws/*
        # query-param auth precedent.
        if "/voicemail/messages/" in path and path.endswith("/stream"):
            return await call_next(request)
        if "/voicemail/greetings/" in path and path.endswith("/stream"):
            return await call_next(request)

        # Build-a-Bot conversation results (B6): FreeSWITCH POSTs them after
        # hang-up with X-Ingest-Secret; the router validates the secret.
        if request.method == "POST" and path in ("/bots/fs/conversations",
                                                 "/v1/bots/fs/conversations"):
            return await call_next(request)

        # Exempt the recording ingest (FreeSWITCH POSTs unauthenticated after a
        # recording is written to the shared spool — same pattern as CDR ingest).
        if path.endswith("/recordings/ingest"):
            return await call_next(request)

        # Recording playback carve-out (contract C5): GET /recordings/{id}/stream
        # passes WITHOUT a Bearer header ONLY when the scoped ``?t=`` playback
        # token is present (a media element cannot send an Authorization
        # header). The handler validates the token: typ == "rec_play", the
        # recording id and the customer bound in it. Without ``t`` the route
        # falls through to the normal Bearer check below.
        if (request.method == "GET" and _RECORDING_STREAM_RE.match(path)
                and request.query_params.get("t")):
            return await call_next(request)

        # Exempt the hosted IVR/programmable-voice webhook. FreeSWITCH's
        # api_voice.lua fetches a DID's flow TwiML from /ivr/webhook/{id} (set as
        # the DID's voice_url) WITHOUT a JWT — same FS-internal pattern as the
        # ingest endpoints above. Without this, every IVR/API/conference flow 401s
        # on a real call. (The admin preview /ivr/{id}/xml stays auth-required.)
        # SEC-2: like the CDR/voicemail/recording ingest endpoints, the JWT
        # exemption is closed in the router — the webhook handlers validate the
        # shared X-Ingest-Secret header (auth.ingest.ingest_secret_ok). Kept here
        # (not in middleware) to match the existing ingest-auth pattern.
        if "/ivr/webhook/" in path:
            return await call_next(request)

        # Exempt the calendar OAuth provider callback. Google/Microsoft redirect
        # the user's browser here WITHOUT a JWT — the user identity comes from the
        # signed `state` (typ=cal_state) + single-use PKCE nonce, validated in the
        # router (routers/calendar.py). Same exempt-in-middleware/validate-in-router
        # pattern as the IVR webhook / ingest endpoints above. Only /callback/ is
        # exempt — every other /calendar endpoint stays JWT-required.
        if "/calendar/callback/" in path:
            return await call_next(request)

        # WebSocket handshakes authenticate themselves: /ws/chat and
        # /ws/presence with a short-lived ``?ticket=`` (POST /auth/ws-ticket),
        # the FreeSWITCH media sockets with the ingest secret. (BaseHTTPMiddleware
        # does not run for WebSocket scopes; this covers plain-HTTP probes.)
        if path.startswith("/ws/"):
            return await call_next(request)

        # Extract Bearer token from Authorization header.
        #
        # SHOULD-FIX (a): the legacy ``?token=`` JWT-in-URL branch for /audio
        # routes was REMOVED. Media-audio endpoints now return a short-lived
        # presigned object-storage URL as JSON (see recordings.py / voicemail.py
        # ``/audio``), which the browser <audio>/<a download> fetches directly —
        # no JWT in the URL. The /audio request itself uses the normal
        # Authorization header like every other API call, so a JWT can no longer
        # leak via query string / referrer / access logs.
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:]  # Strip "Bearer " prefix
        else:
            return JSONResponse(
                status_code=401,
                content={"detail": "Not authenticated"},
            )

        try:
            claims = decode_access_token(token)
        except JWTError as exc:
            logger.debug("JWT decode failed: %s", exc)
            return JSONResponse(
                status_code=401,
                content={"detail": "Not authenticated"},
            )

        # Attach decoded claims to request state for dependency injection
        request.state.user = claims
        return await call_next(request)
