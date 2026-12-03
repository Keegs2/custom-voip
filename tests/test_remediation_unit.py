"""Unified remediation — stack-free tests of the security contracts.

Contract text: docs/UNIFIED_REMEDIATION_CONTRACTS.md (C1–C6). Nothing here
needs PostgreSQL, Redis, FreeSWITCH or Docker: the app is driven in-process
and every test stops before a route would touch the database.

Run:  python3 -m pytest tests/test_remediation_unit.py -q
"""
import asyncio
import base64
import re
import time

import pytest

import api_harness as h
from api_harness import INGEST_SECRET, admin_headers, bearer, session_token


def run(coro):
    return asyncio.run(coro)


async def _request(method, path, **kw):
    async with h.client() as c:
        return await c.request(method, path, **kw)


def req(method, path, **kw):
    return run(_request(method, path, **kw))


# ===========================================================================
# C5 — token types
# ===========================================================================
def test_session_token_carries_typ_session():
    from auth.security import decode_access_token
    claims = decode_access_token(session_token())
    assert claims["typ"] == "session"


def test_caller_cannot_override_typ():
    from auth.security import create_access_token, decode_access_token
    tok = create_access_token({"sub": "1", "typ": "ws"})
    assert decode_access_token(tok)["typ"] == "session"


def test_token_without_typ_is_rejected_as_session():
    """A token issued before the claim existed has no typ: users sign in again."""
    from jose import jwt, JWTError
    from auth.security import JWT_SECRET, JWT_ALGORITHM, decode_access_token
    legacy = jwt.encode({"sub": "1", "role": "admin", "exp": int(time.time()) + 600},
                        JWT_SECRET, algorithm=JWT_ALGORITHM)
    with pytest.raises(JWTError):
        decode_access_token(legacy)


@pytest.mark.parametrize("typ", ["vm_play", "rec_play", "cal_state", "ws"])
def test_auxiliary_token_is_never_a_session(typ):
    from jose import JWTError
    from auth.security import create_typed_token, decode_access_token
    tok = create_typed_token(typ, {"sub": "1", "role": "admin", "customer_id": None}, 60)
    with pytest.raises(JWTError):
        decode_access_token(tok)
    # ... and the Bearer middleware refuses it on a real route.
    r = req("GET", "/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401


@pytest.mark.parametrize("minted,wanted", [
    ("vm_play", "rec_play"), ("rec_play", "vm_play"), ("ws", "cal_state"),
    ("cal_state", "ws"), ("ws", "rec_play"),
])
def test_auxiliary_token_accepted_only_by_its_own_family(minted, wanted):
    from jose import JWTError
    from auth.security import create_typed_token, decode_typed_token
    tok = create_typed_token(minted, {"sub": "1"}, 60)
    assert decode_typed_token(tok, minted)["typ"] == minted
    with pytest.raises(JWTError):
        decode_typed_token(tok, wanted)


def test_session_token_is_not_an_auxiliary_token():
    from jose import JWTError
    from auth.security import decode_typed_token
    for typ in ("vm_play", "rec_play", "cal_state", "ws"):
        with pytest.raises(JWTError):
            decode_typed_token(session_token(), typ)


def test_typed_token_refuses_session_family_and_expires():
    from jose import JWTError
    from auth.security import create_typed_token, decode_typed_token
    with pytest.raises(ValueError):
        create_typed_token("session", {"sub": "1"}, 60)
    expired = create_typed_token("ws", {"sub": "1"}, -5)
    with pytest.raises(JWTError):
        decode_typed_token(expired, "ws")


def test_no_bearer_is_401():
    assert req("GET", "/v1/auth/me").status_code == 401


# ===========================================================================
# C5 — WebSocket tickets
# ===========================================================================
def test_ws_ticket_shape_and_type():
    from auth.security import decode_typed_token
    r = req("POST", "/v1/auth/ws-ticket", headers=bearer(7, "user", 3))
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"ticket", "expires_in"} and body["expires_in"] == 60
    claims = decode_typed_token(body["ticket"], "ws")
    assert claims["sub"] == "7" and claims["customer_id"] == 3
    assert claims["exp"] - time.time() <= 61
    # a ticket is not a session
    assert req("GET", "/v1/auth/me",
               headers={"Authorization": f"Bearer {body['ticket']}"}).status_code == 401


def test_ws_ticket_requires_a_session():
    assert req("POST", "/auth/ws-ticket").status_code == 401


def _ticket(sub=5, role="user", customer_id=2, ttl=60):
    from auth.security import create_typed_token
    return create_typed_token(
        "ws", {"sub": str(sub), "role": role, "customer_id": customer_id}, ttl)


@pytest.fixture()
def ws_app(monkeypatch):
    """The app with the UCaaS entitlement lookup replaced (no database)."""
    import main
    state = {"entitled": True}

    async def fake_has_ucaas(customer_id):
        return state["entitled"] and customer_id is not None
    monkeypatch.setattr(main, "customer_has_ucaas", fake_has_ucaas)
    return state


@pytest.mark.parametrize("path", ["/ws/chat", "/ws/presence"])
def test_ws_rejects_missing_invalid_and_session_tokens_with_4001(ws_app, path):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    client = TestClient(h.app())
    for query in ("", "?ticket=not-a-jwt", f"?ticket={_ticket(ttl=-5)}",
                  f"?ticket={session_token()}",          # a session is not a ticket
                  f"?token={session_token()}"):          # the old parameter is gone
        with client.websocket_connect(path + query) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
        assert exc.value.code == 4001, query


@pytest.mark.parametrize("path", ["/ws/chat", "/ws/presence"])
def test_ws_not_entitled_closes_4003(ws_app, path):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    ws_app["entitled"] = False
    with TestClient(h.app()).websocket_connect(f"{path}?ticket={_ticket()}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4003


def test_presence_ws_without_customer_closes_4003_even_for_admin(ws_app):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    t = _ticket(role="admin", customer_id=None)
    with TestClient(h.app()).websocket_connect(f"/ws/presence?ticket={t}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4003


def test_presence_feed_is_scoped_to_the_ticket_customer():
    """An update for customer 2 reaches a customer-2 socket and never a
    customer-3 socket; an update with no customer reaches nobody; a connection
    with no customer (must never exist) receives nothing."""
    import main
    import orjson

    class FakeWS:
        def __init__(self):
            self.got = []

        async def send_bytes(self, data):
            self.got.append(orjson.loads(data))

    mgr = main.PresenceConnectionManager()
    ws2, ws3, ws_none = FakeWS(), FakeWS(), FakeWS()

    async def go():
        await mgr.connect(ws2, {"user_id": 5, "customer_id": 2})
        await mgr.connect(ws3, {"user_id": 6, "customer_id": 3})
        await mgr.connect(ws_none, {"user_id": 7, "customer_id": None})
        await mgr.broadcast({"user_id": 99, "status": "busy", "customer_id": None})
        await mgr.broadcast({"user_id": 5, "status": "busy", "customer_id": 2})
        await mgr.broadcast({"user_id": 6, "status": "away", "customer_id": 3})
    run(go())
    assert [m["user_id"] for m in ws2.got] == [5]
    assert [m["user_id"] for m in ws3.got] == [6]
    assert ws_none.got == []


def test_presence_ws_registers_the_ticket_customer(ws_app):
    import main
    from starlette.testclient import TestClient
    with TestClient(h.app()).websocket_connect(f"/ws/presence?ticket={_ticket(5, 'user', 2)}"):
        assert [i["customer_id"] for i in main.presence_manager.active.values()] == [2]
    assert main.presence_manager.active == {}


def test_chat_ws_accepts_a_valid_ticket(ws_app):
    import main
    from starlette.testclient import TestClient
    with TestClient(h.app()).websocket_connect(f"/ws/chat?ticket={_ticket(5)}"):
        assert 5 in main.chat_manager.connections


# ===========================================================================
# C5 — require_writer on every tenant-reachable mutation
# ===========================================================================
def test_require_writer_roles():
    from fastapi import HTTPException
    from auth.dependencies import require_writer

    class Req:
        def __init__(self, role):
            self.state = type("S", (), {"user": {"sub": "1", "role": role}})()
    assert run(require_writer(Req("admin")))["role"] == "admin"
    assert run(require_writer(Req("user")))["role"] == "user"
    for role in ("readonly", "support", None, "ADMIN"):
        with pytest.raises(HTTPException) as exc:
            run(require_writer(Req(role)))
        assert exc.value.status_code == 403


#: Mutating routes that carry NO session by design (they authenticate with the
#: ingest secret, their own token, or are public) — the writer gate does not
#: apply because there is no tenant login behind the request.
_NO_SESSION_ROUTES = [
    r"^/auth/login$",
    r"^/cdrs/ingest(/bulk)?$",
    r"^/voicemail/ingest$", r"^/voicemail/greetings/ingest$", r"^/voicemail/pin/verify$",
    r"^/recordings/ingest$",
    r"^/ivr/webhook/",
    r"^/freeswitch/",
    r"^/onboarding$",
]
#: Mutating routes a readonly login may call (its own profile / session).
_OWN_SESSION_ROUTES = [r"^/auth/me$", r"^/auth/ws-ticket$"]
#: User administration on the (un-gated) auth router: admin-only by its own
#: dependency, so a readonly login is refused there too.
_ADMIN_ONLY_AUTH_ROUTES = [r"^/auth/register$", r"^/auth/users/"]


def _fill(path: str) -> str:
    def sub(m):
        name = m.group(1)
        if name in ("did", "tfn", "identifier"):
            return "+16175550100"
        if name in ("provider",):
            return "google"
        if name in ("room_name",):
            return "conf_1_x"
        if name in ("call_id", "cdr_uuid"):
            return "00000000-0000-0000-0000-000000000001"
        if name in ("section",):
            return "directory"
        return "1"
    return re.sub(r"\{([^}]+)\}", sub, path)


def test_every_tenant_reachable_mutation_refuses_a_readonly_login():
    """Walk the app's real route table (OpenAPI): EVERY POST/PUT/PATCH/DELETE
    must answer 403 to a ``readonly`` session — unless it is on the short,
    explicit allowlist of read-like/personal routes, or carries no session at
    all. A new mutating route is therefore gated by default."""
    from auth.dependencies import readonly_allowed, MSG_READONLY_WRITE
    spec = h.app().openapi()
    headers = bearer(4242, "readonly", 77)
    checked, allowed, ungated = 0, [], []

    async def sweep():
        nonlocal checked
        async with h.client() as c:
            for path, ops in sorted(spec["paths"].items()):
                bare = path[3:] if path.startswith("/v1/") else path
                for method in ("post", "put", "patch", "delete"):
                    if method not in ops:
                        continue
                    if any(re.search(p, bare) for p in _NO_SESSION_ROUTES + _OWN_SESSION_ROUTES):
                        continue
                    url = _fill(path)
                    if readonly_allowed(method.upper(), url):
                        allowed.append(f"{method.upper()} {bare}")
                        continue
                    r = await c.request(method.upper(), url, headers=headers)
                    checked += 1
                    if any(re.search(p, bare) for p in _ADMIN_ONLY_AUTH_ROUTES):
                        if r.status_code != 403:
                            ungated.append(f"{method.upper()} {path} -> {r.status_code}")
                        continue
                    if r.status_code != 403 or r.json().get("detail") != MSG_READONLY_WRITE:
                        ungated.append(f"{method.upper()} {path} -> {r.status_code} {r.text[:80]}")
    run(sweep())
    assert not ungated, "mutating routes a readonly login can reach:\n  " + "\n  ".join(ungated)
    assert checked > 150, f"only {checked} mutating routes were checked — sweep is not seeing the app"
    # the allowlist is exactly the read-like / personal routes
    assert sorted(set(a.split(" ", 1)[1].replace("/v1", "") for a in allowed)) == sorted({
        "/recordings/{recording_id}/playback-token",
        "/voicemail/messages/{message_id}/playback-token",
        "/voicemail/greetings/{greeting_id}/playback-token",
        "/presence", "/presence/heartbeat",
        "/chat/conversations", "/chat/conversations/{conversation_id}/messages",
        "/chat/conversations/{conversation_id}/messages/{message_id}",
        "/chat/messages/{message_id}",
        "/chat/conversations/{conversation_id}/read",
        "/chat/conversations/{conversation_id}/typing",
        "/chat/upload",
        "/calendar/connections/{provider}",
    })


def test_readonly_may_still_read_and_delete_conversation_is_gated():
    from auth.dependencies import readonly_allowed
    assert not readonly_allowed("DELETE", "/v1/chat/conversations/5")
    assert not readonly_allowed("DELETE", "/voicemail/messages/5/purge")
    assert not readonly_allowed("PUT", "/voicemail/mailboxes/5/pin")
    assert not readonly_allowed("DELETE", "/recordings/5")
    assert readonly_allowed("POST", "/v1/recordings/5/playback-token")


# ===========================================================================
# C5 — server-side product gates
# ===========================================================================
@pytest.fixture()
def entitlements(monkeypatch):
    """Replace the customer-entitlement lookup with a dict (no database)."""
    from auth import dependencies as deps
    table = {}

    async def fake(customer_id):
        return table.get(int(customer_id))
    monkeypatch.setattr(deps, "get_customer_entitlements", fake)
    deps.clear_entitlement_cache()
    return table


def _ent(account_type, ucaas=False, voicemail=False):
    return {"account_type": account_type, "ucaas_enabled": ucaas,
            "voicemail_enabled": voicemail, "status": "active"}


@pytest.mark.parametrize("account_type,ucaas_flag,expect", [
    ("ucaas", False, True), ("hybrid", False, True), ("rcf", True, True),
    ("rcf", False, False), ("api", False, False), ("trunk", False, False),
])
def test_ucaas_predicate(account_type, ucaas_flag, expect):
    from auth.dependencies import has_ucaas
    assert has_ucaas(_ent(account_type, ucaas_flag)) is expect
    assert has_ucaas(None) is False


def test_product_predicates():
    from auth.dependencies import (has_api_product, has_trunk_product,
                                   has_rcf_product, has_voicemail)
    assert has_api_product(_ent("api")) and has_api_product(_ent("hybrid"))
    assert not has_api_product(_ent("rcf")) and not has_api_product(_ent("ucaas"))
    assert has_trunk_product(_ent("trunk")) and not has_trunk_product(_ent("api"))
    assert has_rcf_product(_ent("rcf")) and not has_rcf_product(_ent("trunk"))
    assert has_voicemail(_ent("rcf", voicemail=True)) and has_voicemail(_ent("ucaas"))
    assert not has_voicemail(_ent("rcf"))


#: (route a tenant would call, account type that must be REFUSED)
_GATED = [
    ("GET", "/v1/extensions", "rcf"),
    ("GET", "/v1/webrtc/credentials", "api"),
    ("GET", "/v1/conferences", "trunk"),
    ("GET", "/v1/chat/conversations", "rcf"),
    ("GET", "/v1/presence", "rcf"),
    ("GET", "/v1/documents", "api"),
    ("GET", "/v1/calendar/connections", "rcf"),
    ("GET", "/v1/recordings", "rcf"),
    ("GET", "/v1/queues", "rcf"),
    ("GET", "/v1/media/streams", "rcf"),
    ("GET", "/v1/calls/live", "api"),          # live calls is a UCaaS surface
    ("GET", "/v1/api-dids", "rcf"),
    ("GET", "/v1/calls/00000000-0000-0000-0000-000000000001", "ucaas"),
    ("GET", "/v1/ivr", "trunk"),
    ("GET", "/v1/ai-agents", "rcf"),
    ("GET", "/v1/trunks", "rcf"),
    ("GET", "/v1/rcf", "api"),
    ("GET", "/v1/voicemail/mailboxes", "rcf"),
]


@pytest.mark.parametrize("method,path,account_type", _GATED)
def test_product_gate_refuses_a_customer_without_the_product(entitlements, method, path, account_type):
    entitlements[50] = _ent(account_type)
    r = req(method, path, headers=bearer(1, "user", 50))
    assert r.status_code == 403, r.text
    assert r.json() == {"detail": "product_not_enabled"}
    # the un-versioned mount is gated too
    r2 = req(method, path[3:], headers=bearer(1, "user", 50))
    assert r2.status_code == 403 and r2.json() == {"detail": "product_not_enabled"}


def test_product_gate_unknown_customer_and_missing_scope(entitlements):
    r = req("GET", "/v1/extensions", headers=bearer(1, "user", 999))   # no such customer
    assert r.status_code == 403 and r.json()["detail"] == "product_not_enabled"
    r = req("GET", "/v1/extensions", headers=bearer(1, "user", None))
    assert r.status_code == 403


def test_ws_secret_style_routes_are_not_blocked_by_product_gates(monkeypatch):
    """A FreeSWITCH-facing route inside a gated router has no session: the
    product gate must not turn it into a 401/403 — the ingest secret decides."""
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    r = req("POST", "/v1/recordings/ingest")           # no secret header
    assert r.status_code == 401
    assert "ingest secret" in r.json()["detail"]


# ===========================================================================
# C2 — ingest shared secret: fail closed, never in a REST body
# ===========================================================================
_INGEST_ROUTES = [
    ("POST", "/v1/cdrs/ingest"), ("POST", "/cdrs/ingest/bulk"),
    ("POST", "/v1/voicemail/ingest"), ("GET", "/v1/voicemail/resolve?to_did=%2B16175550100"),
    ("POST", "/v1/voicemail/pin/verify"), ("POST", "/v1/voicemail/greetings/ingest"),
    ("POST", "/v1/recordings/ingest"),
    ("POST", "/v1/ivr/webhook/1"), ("GET", "/ivr/webhook/1"),
    ("POST", "/v1/ivr/webhook/ai-agent/1"),
]


@pytest.mark.parametrize("secret", [None, "", "short-secret", "x" * 31])
@pytest.mark.parametrize("method,path", _INGEST_ROUTES)
def test_ingest_routes_answer_503_when_secret_unset_or_short(monkeypatch, secret, method, path):
    if secret is None:
        monkeypatch.delenv("INGEST_SHARED_SECRET", raising=False)
    else:
        monkeypatch.setenv("INGEST_SHARED_SECRET", secret)
    # even a caller that sends the (too short) configured value is refused
    r = req(method, path, headers={"X-Ingest-Secret": secret or ""},
            json={"pin": "1234"} if "pin/verify" in path else None)
    assert r.status_code == 503, (path, r.status_code, r.text)


@pytest.mark.parametrize("method,path", _INGEST_ROUTES)
def test_ingest_routes_answer_401_on_missing_or_wrong_secret(monkeypatch, method, path):
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    body = {"pin": "1234"} if "pin/verify" in path else None
    assert req(method, path, json=body).status_code == 401
    r = req(method, path, headers={"X-Ingest-Secret": INGEST_SECRET[:-1] + "X"}, json=body)
    assert r.status_code == 401


def test_ingest_secret_helpers(monkeypatch):
    from auth import ingest
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    assert ingest.ingest_secret_configured() and ingest.secret_matches(INGEST_SECRET)
    assert not ingest.secret_matches(None) and not ingest.secret_matches("")
    assert not ingest.secret_matches("é" * 40)            # non-ASCII: mismatch, no error
    monkeypatch.setenv("INGEST_SHARED_SECRET", "x" * 31)
    assert not ingest.ingest_secret_configured()
    assert not ingest.secret_matches("x" * 31)            # too short is never a match


def test_media_websocket_fails_closed_without_secret(monkeypatch):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.delenv("INGEST_SHARED_SECRET", raising=False)
    for path in ("/ws/media/abc", "/ws/ai-agent?agent_id=1&call_uuid=x"):
        with pytest.raises(WebSocketDisconnect):
            with TestClient(h.app()).websocket_connect(path):
                pass
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    with pytest.raises(WebSocketDisconnect):
        with TestClient(h.app()).websocket_connect("/ws/media/abc?k=wrong"):
            pass


def test_stream_url_never_carries_the_secret_unless_fs_facing(monkeypatch):
    from services import ai_config
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    rest = ai_config.connect_twiml(3, "{{CallSid}}", 9)                  # REST default
    assert INGEST_SECRET not in rest and "k=" not in rest
    assert INGEST_SECRET not in ai_config.build_stream_ws_url(3, "c", 9)
    fs = ai_config.connect_twiml(3, "abc", 9, include_secret=True)       # FS-facing render
    assert f"k={INGEST_SECRET}" in fs


def test_runtime_config_source_never_asks_for_the_secret():
    """The runtime-config REST handler must render the template without the
    secret (include_secret=False) — it is a body a tenant can read."""
    src = (h.API_SRC / "routers" / "ai_agents.py").read_text()
    block = src[src.index("async def get_runtime_config"):src.index("# Media WebSocket")]
    assert "include_secret=False" in block
    assert "include_secret=True" not in src
    assert "INGEST_SHARED_SECRET" not in block


def test_ai_agents_default_off(monkeypatch):
    import importlib
    monkeypatch.delenv("AI_AGENTS_ENABLED", raising=False)
    from services import ai_agent
    importlib.reload(ai_agent)
    assert ai_agent.AGENTS_ENABLED is False
    monkeypatch.setenv("AI_AGENTS_ENABLED", "true")
    importlib.reload(ai_agent)
    assert ai_agent.AGENTS_ENABLED is True
    monkeypatch.delenv("AI_AGENTS_ENABLED", raising=False)
    importlib.reload(ai_agent)


def test_ai_agent_provider_fields_are_admin_only():
    from fastapi import HTTPException
    from routers import ai_agents as r
    for field in ("stt_base_url", "llm_base_url", "tts_base_url",
                  "stt_api_key_ref", "llm_api_key_ref", "tts_api_key_ref"):
        with pytest.raises(HTTPException) as exc:
            r._reject_admin_only_fields({field: "x"}, customer_filter=5)
        assert exc.value.status_code == 403
        r._reject_admin_only_fields({field: "x"}, customer_filter=None)   # admin: allowed
    r._reject_admin_only_fields({"name": "n", "llm_base_url": None}, customer_filter=5)
    row = {"id": 1, "llm_base_url": "http://10.0.0.5:8000", "llm_api_key_ref": "OPENAI_API_KEY",
           "tools": [], "temperature": 0.4}
    assert r._serialize(row, customer_filter=5)["llm_base_url"] is None
    assert r._serialize(row, customer_filter=5)["llm_api_key_ref"] is None
    assert r._serialize(row, customer_filter=None)["llm_base_url"] == "http://10.0.0.5:8000"


# ===========================================================================
# C1 — directory endpoint: auth and the never-non-200 rule (no database)
# ===========================================================================
def _basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


_DIR_FORM = {"section": "directory", "user": "2001",
             "domain": "customer_5.voiceplatform.local", "action": "sip_auth"}


@pytest.mark.parametrize("headers", [
    {},                                              # no credentials
    _basic("freeswitch", "wrong-password"),
    _basic("someone", INGEST_SECRET),                # right secret, wrong user
    {"Authorization": "Bearer " + "x" * 20},
    {"Authorization": "Basic !!!not-base64!!!"},
    {"X-Ingest-Secret": INGEST_SECRET},              # the header form is not accepted here
])
def test_directory_bad_credentials_get_200_not_found(monkeypatch, headers):
    from routers.freeswitch import FS_NOT_FOUND_XML
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    r = req("POST", "/freeswitch/directory", data=_DIR_FORM, headers=headers)
    assert r.status_code == 200
    assert r.text == FS_NOT_FOUND_XML
    assert "password" not in r.text


def test_directory_unconfigured_secret_is_200_not_found(monkeypatch):
    from routers.freeswitch import FS_NOT_FOUND_XML
    monkeypatch.delenv("INGEST_SHARED_SECRET", raising=False)
    r = req("POST", "/freeswitch/directory", data=_DIR_FORM, headers=_basic("freeswitch", ""))
    assert r.status_code == 200 and r.text == FS_NOT_FOUND_XML


def test_directory_internal_error_is_200_not_found(monkeypatch):
    """Authenticated, but the database is not there: still HTTP 200 not-found."""
    from routers.freeswitch import FS_NOT_FOUND_XML
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    r = req("POST", "/freeswitch/directory", data=_DIR_FORM,
            headers=_basic("freeswitch", INGEST_SECRET))
    assert r.status_code == 200 and r.text == FS_NOT_FOUND_XML


def test_directory_other_sections_and_get_are_not_found(monkeypatch):
    from routers.freeswitch import FS_NOT_FOUND_XML
    monkeypatch.setenv("INGEST_SHARED_SECRET", INGEST_SECRET)
    auth = _basic("freeswitch", INGEST_SECRET)
    for method, path in (("GET", "/freeswitch/directory"), ("POST", "/freeswitch/dialplan"),
                         ("POST", "/freeswitch/configuration"), ("POST", "/freeswitch/phrases")):
        r = req(method, path, headers=auth, data=_DIR_FORM if method == "POST" else None)
        assert r.status_code == 200 and r.text == FS_NOT_FOUND_XML


def test_directory_xml_escapes_every_value():
    import xml.etree.ElementTree as ET
    from routers.freeswitch import render_user_xml
    nasty = 'A"><x y="1">&\'</x>'
    xml = render_user_xml(
        domain="customer_5.voiceplatform.local", extension="2001",
        sip_password='p"a<s>s&w\'d', voicemail_pin="123456", customer_id=5,
        extension_id=42, display_name=nasty, outbound_caller_id="+16175550100",
    )
    root = ET.fromstring(xml)                       # well-formed
    assert root.tag == "document" and root.get("type") == "freeswitch/xml"
    assert len(list(root.iter("user"))) == 1 and not list(root.iter("x"))
    user = next(root.iter("user"))
    params = {p.get("name"): p.get("value") for p in user.iter("param")}
    variables = {v.get("name"): v.get("value") for v in user.iter("variable")}
    assert params == {
        "password": 'p"a<s>s&w\'d', "vm-password": "123456",
        "jsonrpc-allowed-methods": "verto",
        "jsonrpc-allowed-event-channels": "conference,presence",
    }
    assert variables == {
        "user_context": "default", "customer_id": "5",
        "customer_domain": "customer_5.voiceplatform.local", "extension_id": "42",
        "effective_caller_id_name": nasty, "effective_caller_id_number": "2001",
        "outbound_caller_id_number": "+16175550100", "toll_allow": "domestic",
    }
    assert next(root.iter("domain")).get("name") == "customer_5.voiceplatform.local"


# ===========================================================================
# C4 — URL / ESL validators (write time and use time)
# ===========================================================================
@pytest.mark.parametrize("url", [
    "https://example.com/voice", "http://example.com:8080/a/b?x=1&y=2",
    "https://sub.example.co.uk/path-with_under.scores/~u", "https://203.0.113.9/hook",
])
def test_callback_url_accepts_clean_http_urls(url):
    from services.validators import validate_callback_url
    assert validate_callback_url(url, "u") == url


@pytest.mark.parametrize("url", [
    "ftp://example.com/x", "javascript:alert(1)", "example.com/voice", "//example.com/x",
    "https://example.com/a b", "https://example.com/a\nb", "https://example.com/a\tb",
    "https://example.com/a,origination_caller_id_number=1", "https://example.com/{x}",
    "https://example.com/a}b", "https://example.com/'x'", 'https://example.com/"x"',
    "https://example.com/`id`", "https://example.com/a|b", "https://example.com/${var}",
    "https://example.com/[x]", "https://user:pw@example.com/x", "https:///nohost",
    "https://exa mple.com/", "https://example.com:99999999/x", "https://example.com/\x00",
    "https://" + "a" * 3000 + ".com/",
])
def test_callback_url_rejects_unsafe_values(url):
    from services.validators import validate_callback_url, UnsafeValueError, is_safe_callback_url
    with pytest.raises(UnsafeValueError):
        validate_callback_url(url, "u")
    assert is_safe_callback_url(url) is False


def test_callback_url_optional_and_required():
    from services.validators import validate_callback_url, UnsafeValueError
    assert validate_callback_url(None, "u") is None
    assert validate_callback_url("   ", "u") is None
    with pytest.raises(UnsafeValueError):
        validate_callback_url("", "u", required=True)


def test_esl_token_and_uuid_and_digits():
    from services.validators import (assert_esl_token, assert_esl_uuid, assert_digits,
                                     UnsafeValueError)
    assert assert_esl_token("standard") == "standard"
    for bad in ("a b", "a,b", "a{b", "a}b", "a$b", "", "a\nb", "a'b"):
        with pytest.raises(UnsafeValueError):
            assert_esl_token(bad)
    assert assert_esl_uuid("0f8fad5b-d9cb-469f-a165-70867728950e")
    for bad in ("x y", "a;b", "", "a" * 65):
        with pytest.raises(UnsafeValueError):
            assert_esl_uuid(bad)
    assert assert_digits("12") == "12"
    for bad in ("1 2", "1;2", "", "１２", "1\n"):
        with pytest.raises(UnsafeValueError):
            assert_digits(bad)


def test_api_did_models_validate_urls_at_write_time():
    from pydantic import ValidationError
    from routers.api_dids import APIDIDCreate, APIDIDUpdate
    ok = APIDIDCreate(customer_id=1, did="+16175550100", voice_url="https://example.com/v")
    assert ok.voice_url == "https://example.com/v"
    for bad in ("https://example.com/v,x=1", "https://example.com/{a}", "not a url", ""):
        with pytest.raises(ValidationError):
            APIDIDCreate(customer_id=1, did="+16175550100", voice_url=bad)
        if bad:
            with pytest.raises(ValidationError):
                APIDIDUpdate(voice_url=bad)
    with pytest.raises(ValidationError):
        APIDIDUpdate(status_callback="https://example.com/cb|x")
    with pytest.raises(ValidationError):
        APIDIDCreate(customer_id=1, did="+1617 555 0100", voice_url="https://example.com/v")


def test_call_create_model_validates_urls_at_write_time():
    from pydantic import ValidationError
    from routers.calls import CallCreate
    CallCreate(from_did="+16175550100", to="+16175550101", webhook_url="https://example.com/w")
    for bad in ("https://example.com/w,sip_h_X-Carrier=evil", "https://example.com/${x}",
                "https://example.com/'"):
        with pytest.raises(ValidationError):
            CallCreate(from_did="+16175550100", to="+16175550101", webhook_url=bad)


class _RecordingESL:
    def __init__(self):
        self.commands = []

    async def bgapi(self, command, timeout=0):
        self.commands.append(command)
        return "+OK job"

    async def api(self, command):
        self.commands.append(command)
        return "+OK"

    async def wait_for_event(self, *a, **k):
        return None

    def get_call(self, _):
        return None


@pytest.fixture()
def esl(monkeypatch):
    from services import esl_client
    fake = _RecordingESL()
    monkeypatch.setattr(esl_client, "get_esl_client", lambda: fake)
    monkeypatch.setenv("SBC_PROXY_IP", "10.0.0.5")
    monkeypatch.delenv("TEST_MODE", raising=False)
    return fake


_ORIGINATE = dict(uuid="0f8fad5b-d9cb-469f-a165-70867728950e", from_did="+16175550100",
                  to="+16175550101", customer_id=7, traffic_grade="standard",
                  webhook_url="https://example.com/voice", timeout=30)


def test_originate_sends_a_clean_command(esl):
    from services.esl_client import originate_call
    assert run(originate_call(**_ORIGINATE)) is True
    assert len(esl.commands) == 1
    cmd = esl.commands[0]
    assert cmd.startswith("originate {origination_uuid=0f8fad5b")
    assert "webhook_url=https://example.com/voice," in cmd
    assert cmd.endswith("sofia/external/+16175550101@10.0.0.5:5060 &lua(outbound_api.lua)")
    assert cmd.count("{") == 1 and cmd.count("}") == 1


@pytest.mark.parametrize("field,value", [
    ("webhook_url", "https://example.com/v,origination_caller_id_number=+19005550100"),
    ("webhook_url", "https://example.com/v}sofia/external/x"),
    ("webhook_url", "https://example.com/${global_getvar(x)}"),
    ("webhook_url", "file:///etc/passwd"),
    ("traffic_grade", "standard,sip_h_X-Carrier=evil"),
    ("to", "+16175550101 &system(x)"),
    ("to", "16175550101"),
    ("from_did", "+1617555,x=1"),
    ("uuid", "abc def"),
    ("customer_id", "7,x=1"),
])
def test_originate_refuses_unsafe_values_at_use_time(esl, field, value):
    """Use-time check: a value that was stored before write-time validation
    existed (or that bypassed it) is NEVER interpolated into an ESL command."""
    from services.esl_client import originate_call
    args = dict(_ORIGINATE)
    args[field] = value
    assert run(originate_call(**args)) is False
    assert esl.commands == []


def test_redirect_and_control_commands_refuse_unsafe_arguments(esl):
    from services import esl_client as e
    uuid = _ORIGINATE["uuid"]
    r = run(e.redirect_call_confirmed(uuid, "https://example.com/x y"))
    assert r == {"ok": False, "confirmed": False} and esl.commands == []
    r = run(e.redirect_call_confirmed(uuid, "https://example.com/x,a=b"))
    assert r["ok"] is False and esl.commands == []
    assert run(e.transfer_call_confirmed(uuid, "9999 XML public"))["ok"] is False
    assert run(e.send_dtmf_confirmed(uuid, "12 34"))["ok"] is False
    assert run(e.hangup_call_confirmed(uuid, cause="NORMAL_CLEARING x"))["ok"] is False
    assert run(e.hangup_call(uuid + " extra")) is False
    assert esl.commands == []
    run(e.transfer_call_confirmed(uuid, "+16175550101", timeout=0.01))
    assert esl.commands == [f"uuid_transfer {uuid} +16175550101 XML default"]


# ===========================================================================
# C3 / C4 — hosted flows
# ===========================================================================
def test_ivr_webhook_url_uses_fs_api_base_url(monkeypatch):
    from services import hosted_flows as hf
    monkeypatch.setenv("FS_API_BASE_URL", "http://127.0.0.1:9100/")
    assert hf.ivr_webhook_url(12) == "http://127.0.0.1:9100/ivr/webhook/12"
    assert hf.is_internal_url("http://127.0.0.1:9100/ivr/webhook/12")
    assert hf.is_internal_url("http://api:8000/ivr/webhook/3")          # legacy literal
    assert not hf.is_internal_url("http://127.0.0.1:9100.evil.example/x")
    assert not hf.is_internal_url("https://example.com/ivr/webhook/12")
    assert hf.hosted_flow_id("http://127.0.0.1:9100/ivr/webhook/12") == 12
    assert hf.hosted_flow_id("https://example.com/ivr/webhook/12") is None
    monkeypatch.delenv("FS_API_BASE_URL")
    assert hf.ivr_webhook_url(1) == "http://127.0.0.1:8088/ivr/webhook/1"
    monkeypatch.setenv("FS_API_BASE_URL", "not a url")
    assert hf.fs_api_base_url() == "http://127.0.0.1:8088"


def test_no_api_8000_literal_is_written_anywhere():
    """The only place the legacy literal may appear is the constant used to
    FIND old rows (and tests / comments)."""
    offenders = []
    for path in (h.API_SRC).rglob("*.py"):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            if "api:8000" in code and "LEGACY" not in code and "is_internal_url" not in code \
                    and path.name != "hosted_flows.py":
                offenders.append(f"{path.relative_to(h.API_SRC)}:{n}: {line.strip()}")
    assert not offenders, "\n".join(offenders)


def test_tenant_url_may_not_target_internal_or_private_hosts(monkeypatch):
    from services import hosted_flows as hf
    from services.validators import UnsafeValueError
    monkeypatch.setenv("FS_API_BASE_URL", "http://127.0.0.1:8088")
    for bad in ("http://127.0.0.1:8088/voicemail/pin/verify", "http://api:8000/ivr/webhook/9",
                "http://localhost/x", "http://10.1.2.3/x", "http://192.168.1.9/x",
                "http://169.254.169.254/latest/meta-data", "http://0.0.0.0/x",
                "https://service.internal/x", "https://box.local/x"):
        with pytest.raises(UnsafeValueError):
            hf.assert_public_customer_url(bad, "voice_url")
    hf.assert_public_customer_url("https://example.com/voice", "voice_url")
    hf.assert_public_customer_url("https://8.8.8.8/voice", "voice_url")


def _flow(*nodes):
    return {"nodes": list(nodes)}


def test_flow_validation_accepts_a_normal_flow():
    from services.hosted_flows import validate_flow_config
    validate_flow_config(_flow(
        {"type": "say", "config": {"text": "Thanks for calling. Press 1 for sales.", "voice": "alice"}},
        {"type": "gather", "id": "g_1", "config": {"numDigits": 1, "timeout": 5},
         "prompt": [{"type": "play", "config": {"url": "https://cdn.example.com/menu.wav"}}],
         "branches": {"1": [{"type": "dial", "config": {"number": "+16175550101", "timeout": 20,
                                                        "callerId": "+16175550100"}}],
                      "timeout": [{"type": "hangup"}]}},
        {"type": "schedule", "config": {"tz": "America/New_York"},
         "branches": {"in": [{"type": "conference", "config": {"room": "Sales Floor", "muted": False}}],
                      "out": [{"type": "redirect", "config": {"url": "/ivr/webhook/3"}}]}},
    ), owned_numbers={"+16175550100"})


@pytest.mark.parametrize("node,needle", [
    ({"type": "say", "config": {"text": "hi ${caller_id_number}"}}, "text"),
    ({"type": "say", "config": {"text": "line1\nline2"}}, "text"),
    ({"type": "say", "config": {"text": "a|b"}}, "text"),
    ({"type": "say", "config": {"text": "x", "voice": "al{ice}"}}, "voice"),
    ({"type": "play", "config": {"url": "http://example.com/a.wav"}}, "https"),
    ({"type": "play", "config": {"url": "file:///etc/passwd"}}, "url"),
    ({"type": "play", "config": {"url": "https://example.com/a,b.wav"}}, "url"),
    ({"type": "dial", "config": {"number": "+1617555 0101"}}, "number"),
    ({"type": "dial", "config": {"number": "user/1001"}}, "number"),
    ({"type": "dial", "config": {"sip": "sip:bob@10.0.0.5"}}, "public"),
    ({"type": "dial", "config": {"sip": "sip:bob@127.0.0.1:5060"}}, "public"),
    ({"type": "dial", "config": {"sip": "sip:bob@example.com;transport=tcp"}}, "sip"),
    ({"type": "dial", "config": {"sip": "sofia/gateway/x/1"}}, "sip"),
    ({"type": "dial", "config": {"number": "+16175550101", "callerId": "anonymous"}}, "callerId"),
    ({"type": "dial", "config": {"number": "+16175550101", "action": "https://e.com/a b"}}, "action"),
    ({"type": "dial", "config": {"number": "+16175550101", "method": "DELETE"}}, "method"),
    ({"type": "gather", "id": "g 1", "config": {}}, "id"),
    ({"type": "gather", "id": "g&x=1", "config": {}}, "id"),
    ({"type": "redirect", "config": {"url": "javascript:x"}}, "url"),
    ({"type": "reject", "config": {"reason": "busy,x"}}, "reason"),
    ({"type": "conference", "config": {"room": "sales${x}"}}, "room"),
    ({"type": "gather", "config": {}, "branches": {"1 2": []}}, "branch"),
    ({"type": "gather", "config": {}, "prompt": [{"type": "say", "config": {"text": "`id`"}}]}, "text"),
    ({"type": "gather", "config": {},
      "branches": {"1": [{"type": "say", "config": {"text": "a[b]"}}]}}, "text"),
])
def test_flow_validation_rejects_unsafe_values(node, needle):
    from services.hosted_flows import validate_flow_config, FlowValidationError
    with pytest.raises(FlowValidationError) as exc:
        validate_flow_config(_flow(node))
    assert needle.lower() in str(exc.value).lower()


def test_flow_caller_id_must_be_owned():
    from services.hosted_flows import (validate_flow_config, FlowValidationError,
                                       strip_unowned_caller_ids)
    flow = _flow({"type": "gather", "config": {}, "branches": {"1": [
        {"type": "dial", "config": {"number": "+16175550101", "callerId": "+19005550199"}}]}},
        {"type": "dial", "config": {"number": "+16175550102", "callerId": "6175550100"}})
    validate_flow_config(flow)                                   # shape only: fine
    with pytest.raises(FlowValidationError) as exc:
        validate_flow_config(flow, owned_numbers={"+16175550100"})
    assert "assigned to this account" in str(exc.value)
    cleaned = strip_unowned_caller_ids(flow, {"+16175550100"})
    assert "callerId" not in cleaned["nodes"][0]["branches"]["1"][0]["config"]
    assert cleaned["nodes"][1]["config"]["callerId"] == "6175550100"     # owned (normalized)
    assert flow["nodes"][0]["branches"]["1"][0]["config"]["callerId"]    # input untouched


def test_flow_limits():
    from services.hosted_flows import validate_flow_config, FlowValidationError
    deep = {"type": "hangup"}
    for _ in range(20):
        deep = {"type": "gather", "config": {}, "branches": {"1": [deep]}}
    with pytest.raises(FlowValidationError):
        validate_flow_config(_flow(deep))
    with pytest.raises(FlowValidationError):
        validate_flow_config(_flow(*[{"type": "hangup"} for _ in range(501)]))
    for bad in ([], "x", {"nodes": "x"}, {"nodes": ["x"]}):
        with pytest.raises(FlowValidationError):
            validate_flow_config(bad)


def test_rendered_twiml_escapes_text_and_keeps_structure():
    import xml.etree.ElementTree as ET
    from routers.ivr import generate_xml
    xml = generate_xml(_flow({"type": "say", "config": {"text": "A & B <Dial>+1900</Dial>"}}), 7)
    root = ET.fromstring(xml.split("\n", 1)[1])
    assert [c.tag for c in root] == ["Say"]
    assert root[0].text == "A & B <Dial>+1900</Dial>"


# ===========================================================================
# C6 — tenant redaction
# ===========================================================================
_CONTRACT_FIELDS = {"carrier_cost", "margin", "rate_per_min", "total_cost",
                    "carrier_used", "network_addr", "freeswitch_node", "fraud_score"}


def test_redaction_strips_every_contract_field():
    from services import tenant_redaction as tr
    assert _CONTRACT_FIELDS <= tr.FORBIDDEN_TENANT_CDR_KEYS
    row = {k: 1 for k in _CONTRACT_FIELDS}
    row.update({"uuid": "u", "caller_id": "+1", "duration_seconds": 3.2, "mos": 4.1,
                "traffic_grade": "premium", "fraud_flags": ["x"], "sbc_id": "s1"})
    out = tr.redact_cdr_row(row)
    assert not (set(out) & tr.FORBIDDEN_TENANT_CDR_KEYS)
    assert out == {"uuid": "u", "caller_id": "+1", "duration_seconds": 3.2, "mos": 4.1}
    assert "total_cost" not in tr.redact_summary_row({"date": "d", "total_calls": 2, "total_cost": 9})


def test_tenant_cdr_queries_do_not_even_select_the_fields():
    from services import tenant_redaction as tr
    from routers import cdrs
    for cols in (cdrs._CDR_LIST_COLUMNS, cdrs._CDR_DETAIL_COLUMNS):
        tenant_cols = set(tr.tenant_cdr_columns(cols))
        assert not (tenant_cols & _CONTRACT_FIELDS)
        assert {"uuid", "caller_id", "destination", "start_time", "mos"} <= tenant_cols
    assert _CONTRACT_FIELDS <= set(cdrs._CDR_DETAIL_COLUMNS)        # admins keep them


def test_lco_reports_are_admin_only():
    for path in ("/v1/lco/savings?start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z",
                 "/v1/lco/billing-export?start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z"):
        r = req("GET", path, headers=bearer(1, "user", 5))
        assert r.status_code == 403 and r.json()["detail"] == "Admin access required"


def test_customer_joined_rows_drop_traffic_grade_for_tenants():
    from services.tenant_redaction import redact_customer_fields
    out = redact_customer_fields({"did": "+1", "customer_name": "x", "traffic_grade": "premium",
                                  "fraud_score": 3})
    assert out == {"did": "+1", "customer_name": "x"}


# ===========================================================================
# C5 — recordings playback: middleware carve-out + token checks (no database)
# ===========================================================================
def test_recording_stream_without_token_needs_a_session():
    assert req("GET", "/v1/recordings/5/stream").status_code == 401
    assert req("GET", "/recordings/5/stream").status_code == 401
    assert req("GET", "/recordings/5/stream?t=").status_code == 401     # empty t is no token


@pytest.mark.parametrize("make", [
    lambda: "garbage",
    lambda: session_token(1, "admin", None),                 # a session is not a playback token
    lambda: __import__("auth.security", fromlist=["x"]).create_typed_token(
        "vm_play", {"id": 5, "kind": "message", "customer_id": 1}, 60),
    lambda: __import__("auth.security", fromlist=["x"]).create_typed_token(
        "rec_play", {"id": 6, "customer_id": 1}, 60),         # another recording's token
    lambda: __import__("auth.security", fromlist=["x"]).create_typed_token(
        "rec_play", {"id": 5, "customer_id": 1}, -5),         # expired
])
def test_recording_stream_rejects_wrong_tokens(make):
    r = req("GET", f"/recordings/5/stream?t={make()}")
    assert r.status_code == 401, r.text


def test_carve_out_is_only_the_stream_route():
    tok = "anything"
    for path in (f"/recordings/5?t={tok}", f"/recordings/5/audio?t={tok}",
                 f"/recordings?t={tok}", f"/recordings/5/streamx?t={tok}",
                 f"/v1/recordings/5/stream/extra?t={tok}"):
        assert req("GET", path).status_code == 401, path
    assert req("DELETE", f"/recordings/5/stream?t={tok}").status_code == 401


def test_rec_play_token_carries_no_role():
    from auth.security import decode_typed_token
    from routers.recordings import _mint_playback_token
    claims = decode_typed_token(
        _mint_playback_token(5, 77, {"sub": "9", "role": "admin", "customer_id": None}), "rec_play")
    assert "role" not in claims
    assert claims["id"] == 5 and claims["customer_id"] == 77      # bound to the RECORDING's customer


# ===========================================================================
# C6 — trunk auth IP validation (pure)
# ===========================================================================
@pytest.mark.parametrize("value,canonical", [
    ("52.1.2.3", "52.1.2.3"), (" 52.1.2.3 ", "52.1.2.3"), ("52.1.2.0/24", "52.1.2.0/24"),
    ("52.1.2.128/25", "52.1.2.128/25"), ("52.1.2.3/32", "52.1.2.3"),
    ("2600:1f18::10", "2600:1f18::10"), ("2600:1f18:0:1::/64", "2600:1f18:0:1::/64"),
])
def test_trunk_ip_accepts(value, canonical):
    from routers.trunks import TrunkIP
    assert TrunkIP(ip_address=value).ip_address == canonical


@pytest.mark.parametrize("value", [
    "", "not-an-ip", "52.1.2.3/23", "52.1.0.0/16", "0.0.0.0/0", "52.1.2.3/24",   # host bits set
    "10.0.0.5", "192.168.1.10", "172.16.4.4", "127.0.0.1", "169.254.1.1", "100.64.0.1",
    "224.0.0.5", "0.0.0.0", "255.255.255.255", "::1", "fe80::1", "fc00::1",
    "2600:1f18::/48", "fe80::1%eth0", "52.1.2.3, 52.1.2.4", "52.1.2.3;x",
])
def test_trunk_ip_rejects(value):
    from pydantic import ValidationError
    from routers.trunks import TrunkIP
    with pytest.raises(ValidationError):
        TrunkIP(ip_address=value)


def test_trunk_ip_rejects_platform_ranges(monkeypatch):
    from pydantic import ValidationError
    from routers.trunks import TrunkIP
    monkeypatch.setenv("PLATFORM_IP_RANGES", "52.9.9.0/24, 54.1.1.1")
    monkeypatch.setenv("EXTERNAL_SIP_IP", "53.3.3.3")
    for bad in ("52.9.9.77", "54.1.1.1", "53.3.3.3", "53.3.3.0/24"):
        with pytest.raises(ValidationError):
            TrunkIP(ip_address=bad)
    assert TrunkIP(ip_address="52.9.8.77").ip_address == "52.9.8.77"


# ===========================================================================
# Misc contracts
# ===========================================================================
def test_sipp_status_and_run_are_honest_when_unconfigured(monkeypatch):
    from routers import sipp
    monkeypatch.setattr(sipp, "SIPP_SERVICE_URL", "")
    assert req("GET", "/v1/sipp/status", headers=admin_headers()).json() == {"configured": False}
    r = req("POST", "/sipp/run", headers=admin_headers(),
            json={"remote_host": "sbc.example.com", "call_rate": 1, "call_limit": 1})
    assert r.status_code == 501
    assert req("GET", "/sipp/status", headers=bearer(1, "user", 5)).status_code == 403
    monkeypatch.setattr(sipp, "SIPP_SERVICE_URL", "http://sipp:8001")
    assert req("GET", "/sipp/status", headers=admin_headers()).json() == {"configured": True}


def test_sipp_runner_schema_translation():
    from routers import sipp
    runner_presets = [{"id": "connectivity", "name": "Connectivity Test", "description": "d",
                       "defaults": {"target": "9196", "rate": 1, "calls": 1, "timeout": 10, "duration": 0}},
                      {"id": "stress", "name": "Stress", "description": "d",
                       "defaults": {"target": "9196", "rate": 300, "calls": 3000, "timeout": 60, "duration": 0}}]
    ui = [sipp._preset_from_runner(i, p) for i, p in enumerate(runner_presets)]
    assert ui[1] == {"id": 2, "name": "Stress", "description": "d",
                     "defaults": {"call_rate": 300, "call_limit": 3000,
                                  "duration_seconds": 60, "scenario": "stress"}}
    cfg = sipp.SippRunConfig(preset_id=2, remote_host="sbc.example.com", call_rate=900,
                             call_limit=50000, duration_seconds=5000, scenario="stress")
    assert sipp.build_runner_request(cfg, runner_presets) == {
        "preset": "stress", "rate": 500, "calls": 10000, "timeout": 600}
    cfg2 = sipp.SippRunConfig(preset_id=1, remote_host="h", call_rate=2, call_limit=3)
    assert sipp.build_runner_request(cfg2, runner_presets) == {
        "preset": "connectivity", "rate": 2, "calls": 3}
    out = sipp.map_runner_response(cfg2, {
        "status": "completed", "verdict": "PASS", "raw_output": "…",
        "config": {"target": "9196", "rate": 2, "calls": 3, "timeout": 10, "duration": 0},
        "results": {"total_calls": 3, "successful": 2, "failed": 1, "retransmissions": 4}})
    assert out["simulated"] is False and out["verdict"] == "PASS"
    assert out["config"]["remote_host"] == "h"
    assert out["results"]["calls_attempted"] == 3 and out["results"]["calls_completed"] == 2
    assert out["results"]["calls_failed"] == 1 and out["results"]["retransmissions"] == 4
    assert out["results"]["avg_response_ms"] is None and out["results"]["raw_output"] == "…"


def test_sipp_rejects_free_form_arguments():
    from pydantic import ValidationError
    from routers.sipp import SippRunConfig
    for kw in ({"extra_args": "-sf /etc/passwd"}, {"remote_host": "a b"},
               {"remote_host": "x;rm -rf /"}, {"scenario": "../x"}, {"remote_port": 0}):
        with pytest.raises(ValidationError):
            SippRunConfig(**{"remote_host": "h", "call_rate": 1, "call_limit": 1, **kw})


def test_payments_status_never_404s(monkeypatch):
    monkeypatch.setenv("PAYMENTS_DEMO_MODE", "false")
    r = req("GET", "/v1/payments/status", headers=bearer(1, "user", 5))
    assert r.status_code == 200 and r.json() == {"demo_mode": False, "can_mutate": False}
    assert req("GET", "/payments/status").status_code == 401
    monkeypatch.setenv("PAYMENTS_DEMO_MODE", "true")
    assert req("GET", "/payments/status", headers=admin_headers()).json() == {
        "demo_mode": True, "can_mutate": True}
    # demo mode on, tenant, database unavailable -> still 200, fails closed
    r = req("GET", "/payments/status", headers=bearer(1, "user", 5))
    assert r.status_code == 200 and r.json() == {"demo_mode": True, "can_mutate": False}


def test_docs_page_loads_its_spec_relative_to_where_it_is_served():
    r = req("GET", "/docs")
    assert r.status_code == 200
    assert "apiPrefix + '/openapi.json'" in r.text
    assert "url: '/openapi.json'" not in r.text
    assert "Granite CRAG API" in r.text
    assert req("GET", "/openapi.json").status_code == 200


def test_sip_credentials_generators():
    from services import sip_credentials as sc
    seen = {sc.generate_sip_password() for _ in range(50)}
    assert len(seen) == 50
    assert all(len(p) >= 32 and re.fullmatch(r"[A-Za-z0-9_\-]+", p) for p in seen)
    pins = {sc.generate_voicemail_pin() for _ in range(200)}
    assert all(re.fullmatch(r"[0-9]{6}", p) for p in pins) and len(pins) > 150
    assert sc.sip_domain(5) == "customer_5.voiceplatform.local"


def test_extension_models_have_no_default_pin_and_no_sip_password_field():
    from routers.extensions import ExtensionCreate, ExtensionUpdate, _SELF_SERVICE_FIELDS
    assert ExtensionCreate(extension="2001", customer_id=5).voicemail_pin is None
    assert "sip_password" not in ExtensionUpdate.model_fields
    assert "sip_password" not in ExtensionCreate.model_fields
    assert not ({"user_id", "assigned_did", "status", "sip_password"} & _SELF_SERVICE_FIELDS)
    from pydantic import ValidationError
    for bad in ("1001;x", "user/1001", "+1617 555", "${x}"):
        with pytest.raises(ValidationError):
            ExtensionUpdate(forward_on_busy=bad)
    with pytest.raises(ValidationError):
        ExtensionUpdate(display_name="Bob ${x}")


def test_conference_member_id_must_be_digits():
    from fastapi import HTTPException
    from routers.conference import _require_member_id
    assert _require_member_id("12") == "12"
    for bad in ("1 2", "1\n", "all", "1;kick", "", "１２", "1" * 11):
        with pytest.raises(HTTPException) as exc:
            _require_member_id(bad)
        assert exc.value.status_code == 400


def test_mailbox_access_rule():
    from routers.voicemail import _may_open_mailbox
    assert _may_open_mailbox(None, {"sub": "5", "role": "user"})          # shared
    assert _may_open_mailbox(5, {"sub": "5", "role": "user"})             # own
    assert not _may_open_mailbox(6, {"sub": "5", "role": "user"})         # someone else's
    assert not _may_open_mailbox(6, {"sub": "5", "role": "readonly"})
    assert _may_open_mailbox(6, {"sub": "5", "role": "admin"})            # platform admin


def test_body_limit_middleware_refuses_before_reading():
    """Content-Length over the cap -> 413 at once; a chunked body is cut the
    moment it crosses the cap. The application never receives the excess."""
    from middleware.body_limit import BodySizeLimitMiddleware
    received = []

    async def app_(scope, receive, send):
        while True:
            msg = await receive()
            if msg["type"] != "http.request":
                break
            received.append(len(msg.get("body") or b""))
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = BodySizeLimitMiddleware(app_, rules=[("POST", re.compile(r"^/chat/upload$"), 100)])

    async def call(path, headers, chunks, method="POST"):
        sent, it = [], iter(chunks)

        async def receive():
            try:
                body, more = next(it)
            except StopIteration:
                return {"type": "http.disconnect"}
            return {"type": "http.request", "body": body, "more_body": more}

        async def send(msg):
            sent.append(msg)
        await mw({"type": "http", "method": method, "path": path, "headers": headers},
                 receive, send)
        return [m["status"] for m in sent if m["type"] == "http.response.start"]

    received.clear()
    assert run(call("/v1/chat/upload", [(b"content-length", b"101")], [(b"x" * 101, False)])) == [413]
    assert received == []                                    # body never read
    assert run(call("/chat/upload", [], [(b"x" * 60, True), (b"x" * 60, True), (b"x" * 60, False)])) == [413]
    assert sum(received) <= 100                              # cut at the cap
    received.clear()
    assert run(call("/chat/upload", [(b"content-length", b"100")], [(b"x" * 100, False)])) == [200]
    assert run(call("/other", [(b"content-length", b"999999")], [(b"x" * 500, False)])) == [200]
    assert run(call("/chat/upload", [(b"content-length", b"999")], [], method="GET")) == [200]


def test_upload_routes_have_transport_caps():
    import main  # noqa: F401
    from middleware.body_limit import BodySizeLimitMiddleware
    mws = [m for m in h.app().user_middleware if m.cls is BodySizeLimitMiddleware]
    assert len(mws) == 1
    mw = BodySizeLimitMiddleware(lambda *a: None, **mws[0].kwargs)
    for path in ("/chat/upload", "/v1/documents/upload", "/voicemail/mailboxes/3/greetings",
                 "/v1/voicemail/ingest"):
        assert mw.limit_for("POST", path), path
    assert mw.limit_for("POST", "/v1/auth/login") is None
    assert mw.limit_for("POST", "/voicemail/mailboxes/3/greetings") <= 11 * 1024 * 1024


def test_greeting_audio_sniffing():
    from services.upload_security import sniff_audio_kind
    assert sniff_audio_kind(b"RIFF\x24\x00\x00\x00WAVEfmt ") == "wav"
    assert sniff_audio_kind(b"ID3\x03\x00") == "mp3"
    assert sniff_audio_kind(b"\xff\xfb\x90\x00") == "mp3"
    for bad in (b"", b"<html>", b"MZ\x90\x00", b"RIFF\x00\x00\x00\x00AVI "):
        assert sniff_audio_kind(bad) is None


def test_database_url_has_no_built_in_credential():
    from db import database
    assert database._parse_db_url("postgresql://api:p%40ss%3Aw@db.example:6432/voip") == (
        "api", "p@ss:w", "db.example", "6432", "voip")
    for bad in ("", "mysql://a:b@h/d", "postgresql://h/d", "postgresql://u:p@h"):
        with pytest.raises(ValueError):
            database._parse_db_url(bad)
    src = (h.API_SRC / "db" / "database.py").read_text()
    assert "api_secret" not in src


def test_login_throttle_and_uniform_401(monkeypatch):
    """Unknown email / wrong password / disabled account: the same 401. After
    10 failures for one address+email: 429. A different email is unaffected."""
    from routers import auth as auth_router
    from auth.security import hash_password
    users = {
        "ok@test.example": {"id": 1, "email": "ok@test.example", "role": "user",
                            "customer_id": 5, "name": "Ok", "status": "active",
                            "password_hash": hash_password("correct horse battery")},
        "off@test.example": {"id": 2, "email": "off@test.example", "role": "user",
                             "customer_id": 5, "name": "Off", "status": "disabled",
                             "password_hash": hash_password("correct horse battery")},
    }
    counters = {}

    class FakeDB:
        async def fetch_one(self, query, *args):
            return users.get(args[0]) if "FROM users u" in query else None

        async def execute(self, *a):
            return "UPDATE 1"

    class FakeCache:
        async def cache_get(self, key):
            return counters.get(key)

        async def incr_with_ttl(self, key, ttl):
            counters[key] = int(counters.get(key, 0)) + 1
            assert ttl == 300
            return counters[key]

        async def cache_delete(self, key):
            counters.pop(key, None)

    monkeypatch.setattr(auth_router, "db", FakeDB())
    monkeypatch.setattr(auth_router, "cache", FakeCache())

    def login(email, password):
        return req("POST", "/v1/auth/login", json={"email": email, "password": password},
                   headers={"X-Real-IP": "198.51.100.7"})

    bodies = set()
    for email, pw in (("nobody@test.example", "x"), ("ok@test.example", "wrong"),
                      ("off@test.example", "correct horse battery"),      # disabled, right password
                      ("off@test.example", "wrong")):
        r = login(email, pw)
        assert r.status_code == 401
        bodies.add(r.text)
    assert bodies == {'{"detail":"Invalid email or password"}'}

    good = login("ok@test.example", "correct horse battery")
    assert good.status_code == 200
    from auth.security import decode_access_token
    assert decode_access_token(good.json()["access_token"])["typ"] == "session"
    assert not any("ok@" in k for k in counters)             # success clears the counter

    for _ in range(10):
        assert login("victim@test.example", "guess").status_code == 401
    r = login("victim@test.example", "guess")
    assert r.status_code == 429 and r.headers["retry-after"] == "300"
    assert login("ok@test.example", "correct horse battery").status_code == 200   # other email fine


def test_wrong_current_password_is_400_not_401(monkeypatch):
    from routers import auth as auth_router
    from auth.security import hash_password

    class FakeDB:
        async def fetch_one(self, query, *args):
            return {"password_hash": hash_password("the real password")}
    monkeypatch.setattr(auth_router, "db", FakeDB())
    r = req("PUT", "/v1/auth/me", headers=bearer(1, "user", 5),
            json={"current_password": "not it", "new_password": "a new password"})
    assert r.status_code == 400
    assert r.json() == {"detail": "Current password is incorrect"}


# ---------------------------------------------------------------------------
# Ingest auth accepts HTTP Basic (mod_json_cdr / mod_xml_curl cannot send a
# custom header) as well as X-Ingest-Secret.
# ---------------------------------------------------------------------------

class _IngestReq:
    def __init__(self, headers):
        from starlette.datastructures import Headers
        self.headers = Headers(headers)

        class _U:
            path = "/cdrs/ingest"
        self.url = _U()


def _ingest_basic_hdr(user, password):
    import base64
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def test_ingest_accepts_header_and_ingest_basic_hdr(monkeypatch):
    from auth import ingest
    secret = "s" * 40
    monkeypatch.setenv("INGEST_SHARED_SECRET", secret)
    assert ingest.ingest_secret_ok(_IngestReq({"X-Ingest-Secret": secret}))
    assert ingest.ingest_secret_ok(_IngestReq({"Authorization": _ingest_basic_hdr("freeswitch", secret)}))


def test_ingest_rejects_wrong_ingest_basic_hdr(monkeypatch):
    from auth import ingest
    secret = "s" * 40
    monkeypatch.setenv("INGEST_SHARED_SECRET", secret)
    assert not ingest.ingest_secret_ok(_IngestReq({"Authorization": _ingest_basic_hdr("freeswitch", "x" * 40)}))
    assert not ingest.ingest_secret_ok(_IngestReq({"Authorization": _ingest_basic_hdr("someone", secret)}))
    assert not ingest.ingest_secret_ok(_IngestReq({"Authorization": "Basic not-base64!!"}))
    assert not ingest.ingest_secret_ok(_IngestReq({"Authorization": "Bearer " + secret}))
    assert not ingest.ingest_secret_ok(_IngestReq({}))


def test_ingest_basic_fails_closed_when_unconfigured(monkeypatch):
    from auth import ingest
    monkeypatch.setenv("INGEST_SHARED_SECRET", "short")
    assert not ingest.ingest_secret_ok(_IngestReq({"Authorization": _ingest_basic_hdr("freeswitch", "short")}))
    assert ingest.ingest_auth_error().status_code == 503
