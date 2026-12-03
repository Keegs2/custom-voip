"""Payphone — the admin-only proxy to the x402 demo.

Contract text: docs/PAYPHONE_TAB_CONTRACT.md (P1, P2). The demo is replaced by
a fake upstream behind ``httpx.MockTransport``; nothing here opens a socket.
Only the last test needs PostgreSQL (the audit row in the real table).

Run:  python3 -m pytest tests/test_payphone.py -q -rs
"""
import asyncio
import json
import logging
from urllib.parse import unquote

import httpx
import pytest

import api_harness as h
from api_harness import admin_headers, bearer

TOKEN = "unit-test-payphone-token-0123456789abcdef"
BASE_URL = "http://payphone.test:8402"

ADDRESS = "0x" + "aB" * 20
CALL_ID = "call_" + "0f" * 10
RUN_ID = "run_" + "0f" * 8

RUN_BODY = {"scenario": "capped_call", "params": {"to": "+16175550123", "max_seconds": 60}}

#: P2, row by row: (method, portal path, upstream method, upstream path).
ROUTES = [
    ("GET", "/payphone/demo/health", "GET", "/health"),
    ("GET", "/payphone/demo/info", "GET", "/v1/info"),
    ("GET", f"/payphone/demo/accounts/{ADDRESS}", "GET", f"/v1/accounts/{ADDRESS}"),
    ("GET", "/payphone/demo/events", "GET", "/v1/admin/events"),
    ("GET", "/payphone/demo/calls", "GET", "/v1/admin/calls"),
    ("GET", f"/payphone/demo/calls/{CALL_ID}", "GET", f"/v1/admin/calls/{CALL_ID}"),
    ("GET", "/payphone/demo/channels", "GET", "/v1/admin/channels"),
    ("GET", "/payphone/demo/billing-runs", "GET", "/v1/admin/billing-runs"),
    ("POST", "/payphone/demo/billing-runs", "POST", "/v1/admin/billing-runs"),
    ("GET", "/payphone/demo/summary", "GET", "/v1/admin/summary"),
    ("GET", "/payphone/demo/agent/status", "GET", "/v1/admin/agent/status"),
    ("POST", "/payphone/demo/agent/run", "POST", "/v1/admin/agent/run"),
    ("GET", f"/payphone/demo/agent/runs/{RUN_ID}", "GET", f"/v1/admin/agent/runs/{RUN_ID}"),
]
STATUS_ROUTE = ("GET", "/payphone/status")
EVERY_ROUTE = [STATUS_ROUTE] + [(m, p) for m, p, _, _ in ROUTES]
PREFIXES = ["", "/v1"]

#: Every header the proxy's own client may put on an upstream request.
UPSTREAM_HEADERS = {
    "host", "accept", "accept-encoding", "connection", "user-agent",
    "authorization", "content-type", "content-length",
}
CALLER_HEADERS = {
    "X-Forwarded-For": "203.0.113.9",
    "X-Forwarded-Host": "evil.example",
    "Cookie": "session=caller-cookie",
    "X-Admin-Token": "caller-token",
    "Origin": "https://evil.example",
    "User-Agent": "caller-agent/1.0",
    "Accept": "text/html",
}


def run(coro):
    return asyncio.run(coro)


class FakeDemo:
    """The demo, as far as the proxy can tell: records requests, answers as told."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(200, json={"ok": True})

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.answer(request)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    def answers(self, status, body=None, **kw):
        if body is not None:
            kw["json"] = body
        self.answer = lambda request: httpx.Response(status, **kw)

    def raises(self, exc):
        def answer(request):
            raise exc
        self.answer = answer


class Seen:
    """Every response and log record of a test, checked for the token at the end."""

    def __init__(self, caplog):
        self.caplog = caplog
        self.responses: list[httpx.Response] = []

    def assert_no_token(self):
        for r in self.responses:
            assert TOKEN not in r.text
            assert TOKEN not in repr(dict(r.headers))
        for record in self.caplog.records:
            assert TOKEN not in record.getMessage()
            assert TOKEN not in (record.exc_text or "")
            assert record.exc_info is None or TOKEN not in repr(record.exc_info[1])


@pytest.fixture()
def service():
    from services import payphone
    return payphone


@pytest.fixture()
def audit(service, monkeypatch):
    """The audit INSERTs, captured instead of sent to a database."""
    rows = []

    async def execute(query, *args):
        assert "INSERT INTO admin_audit_log" in query
        rows.append(args)
        return "INSERT 0 1"

    monkeypatch.setattr(service.db, "execute", execute)
    return rows


@pytest.fixture()
def seen(caplog):
    caplog.set_level(logging.DEBUG)
    seen = Seen(caplog)
    yield seen
    seen.assert_no_token()


@pytest.fixture()
def demo(service, audit, seen, monkeypatch):
    """Payphone configured against a fake demo."""
    fake = FakeDemo()
    monkeypatch.setenv("PAYPHONE_URL", BASE_URL)
    monkeypatch.setenv("PAYPHONE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(service, "transport", httpx.MockTransport(fake))
    service._reported.clear()
    run(service.close_client())
    yield fake
    run(service.close_client())


@pytest.fixture()
def off(service, audit, seen, monkeypatch):
    """Payphone not configured; any upstream request would be recorded."""
    fake = FakeDemo()
    monkeypatch.delenv("PAYPHONE_URL", raising=False)
    monkeypatch.delenv("PAYPHONE_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(service, "transport", httpx.MockTransport(fake))
    service._reported.clear()
    run(service.close_client())
    yield fake
    run(service.close_client())


def call(seen, method, path, **kw):
    async def go():
        async with h.client() as c:
            return await c.request(method, path, **kw)
    if method == "POST" and path.endswith("/agent/run") and "json" not in kw and "content" not in kw:
        kw["json"] = RUN_BODY
    response = run(go())
    seen.responses.append(response)
    return response


def raw_call(method, raw_path: bytes, headers: dict):
    """One request straight into the ASGI app, with the path bytes untouched
    (an HTTP client library would tidy ``..`` away before sending)."""
    path, _, query = raw_path.partition(b"?")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "root_path": "",
        "path": unquote(path.decode("latin-1")), "raw_path": path, "query_string": query,
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "server": ("api.test", 80), "client": ("127.0.0.1", 40000),
    }
    result = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            result["status"] = message["status"]

    run(h.app()(scope, receive, send))
    return result["status"]


# ===========================================================================
# P2 — access
# ===========================================================================
@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("method,path", EVERY_ROUTE)
def test_anonymous_is_401_on_every_route(demo, seen, prefix, method, path):
    r = call(seen, method, prefix + path)
    assert r.status_code == 401
    assert demo.requests == []


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("method,path", EVERY_ROUTE)
def test_tenant_is_403_on_every_route(demo, seen, audit, prefix, method, path):
    r = call(seen, method, prefix + path, headers=bearer(7, "user", 42))
    assert r.status_code == 403
    assert demo.requests == [] and audit == []


@pytest.mark.parametrize("method,path", EVERY_ROUTE)
def test_tenant_is_403_even_when_payphone_is_off(off, seen, method, path):
    assert call(seen, method, path, headers=bearer(7, "user", 42)).status_code == 403


@pytest.mark.parametrize("customer_id", [42, None])
@pytest.mark.parametrize("method,path", EVERY_ROUTE)
def test_readonly_login_never_reaches_the_demo(demo, seen, audit, customer_id, method, path):
    """``readonly`` is a role of its own, not a kind of administrator:
    ``require_admin`` refuses it on reads and the writer gate on the POSTs."""
    from auth.dependencies import MSG_READONLY_WRITE
    r = call(seen, method, path, headers=bearer(8, "readonly", customer_id))
    assert r.status_code == 403
    if method == "POST":
        assert r.json() == {"detail": MSG_READONLY_WRITE}
    assert demo.requests == [] and audit == []


# ===========================================================================
# P2 — the fixed table
# ===========================================================================
@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("method,path,up_method,up_path", ROUTES)
def test_route_maps_to_exactly_its_upstream(demo, seen, prefix, method, path, up_method, up_path):
    r = call(seen, method, prefix + path, headers={**CALLER_HEADERS, **admin_headers()})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert len(demo.requests) == 1
    sent = demo.requests[0]
    assert sent.method == up_method
    assert str(sent.url) == BASE_URL + up_path
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert sent.headers["accept"] == "application/json"
    assert set(sent.headers) <= UPSTREAM_HEADERS
    assert sent.headers["user-agent"].startswith("python-httpx/")
    for value in list(CALLER_HEADERS.values()) + [admin_headers()["Authorization"]]:
        assert value not in sent.headers.values()
    timeout = 30.0 if method == "POST" else 10.0
    assert set(sent.extensions["timeout"].values()) == {timeout}
    if (method, path) == ("POST", "/payphone/demo/agent/run"):
        assert sent.headers["content-type"] == "application/json"
        assert json.loads(sent.content) == RUN_BODY
    else:
        assert sent.content == b""


@pytest.mark.parametrize("path,query,expected", [
    ("/payphone/demo/events", "", ""),
    ("/payphone/demo/events", "after=12&limit=500", "after=12&limit=500"),
    ("/payphone/demo/events", "limit=1", "limit=1"),
    ("/payphone/demo/events", "after=0&limit=5&offset=9&x=1&after_id=3", "after=0&limit=5"),
    ("/payphone/demo/calls", "limit=200&offset=40", "limit=200&offset=40"),
    ("/payphone/demo/calls", "offset=3&after=9&path=/v1/admin/events", "offset=3"),
    # query parameters mean nothing on any other route
    ("/payphone/demo/channels", "limit=5&offset=1", ""),
    ("/payphone/demo/health", "url=http://evil.example/", ""),
    (f"/payphone/demo/calls/{CALL_ID}", "limit=5", ""),
])
def test_only_the_listed_query_parameters_are_forwarded(demo, seen, path, query, expected):
    r = call(seen, "GET", f"{path}?{query}", headers=admin_headers())
    assert r.status_code == 200
    assert demo.requests[0].url.query.decode() == expected


@pytest.mark.parametrize("path", [
    "/payphone/demo/events?limit=0",
    "/payphone/demo/events?limit=501",
    "/payphone/demo/events?limit=abc",
    "/payphone/demo/events?limit=5%3Bdrop",
    "/payphone/demo/events?limit=1.5",
    "/payphone/demo/events?after=-1",
    "/payphone/demo/events?after=9223372036854775808",
    "/payphone/demo/events?after=1&after=x",
    "/payphone/demo/calls?limit=0",
    "/payphone/demo/calls?limit=201",
    "/payphone/demo/calls?offset=-1",
    "/payphone/demo/calls?offset=0x10",
])
def test_query_parameters_out_of_bounds_are_422_and_stay_here(demo, seen, path):
    assert call(seen, "GET", path, headers=admin_headers()).status_code == 422
    assert demo.requests == []


@pytest.mark.parametrize("path", [
    "/payphone/demo/accounts/0x1234",
    "/payphone/demo/accounts/" + "ab" * 21,
    "/payphone/demo/accounts/0x" + "zz" * 20,
    "/payphone/demo/accounts/0x" + "ab" * 21,
    "/payphone/demo/accounts/" + ADDRESS + "%0A",
    "/payphone/demo/accounts/" + ADDRESS + "%20",
    "/payphone/demo/accounts/" + ADDRESS + "%3Fx=1",
    "/payphone/demo/accounts/" + ADDRESS + "%23",
    "/payphone/demo/calls/1",
    "/payphone/demo/calls/call_" + "0F" * 10,
    "/payphone/demo/calls/call_" + "0f" * 9,
    "/payphone/demo/calls/call_" + "0f" * 11,
    "/payphone/demo/calls/" + CALL_ID + "%0A",
    "/payphone/demo/calls/" + CALL_ID + "%00",
    "/payphone/demo/calls/" + RUN_ID,
    "/payphone/demo/agent/runs/1",
    "/payphone/demo/agent/runs/run_" + "0f" * 7,
    "/payphone/demo/agent/runs/" + RUN_ID + "%0D%0A",
    "/payphone/demo/agent/runs/" + CALL_ID,
])
def test_path_parameter_off_its_pattern_is_422_and_stays_here(demo, seen, path):
    assert call(seen, "GET", path, headers=admin_headers()).status_code == 422
    assert demo.requests == []


@pytest.mark.parametrize("method,raw_path", [
    # ".." in a parameter position, plain and encoded
    ("GET", b"/payphone/demo/calls/.."),
    ("GET", b"/payphone/demo/calls/%2e%2e"),
    ("GET", b"/payphone/demo/calls/../events"),
    ("GET", b"/payphone/demo/calls/%2e%2e/%2e%2e/v1/info"),
    ("GET", b"/payphone/demo/accounts/../admin/events"),
    ("GET", b"/payphone/demo/accounts/..%2Fadmin%2Fevents"),
    ("GET", b"/payphone/demo/agent/runs/../status"),
    ("GET", b"/payphone/demo/agent/runs/..%2F..%2F..%2Fhealth"),
    # encoded slashes and extra segments after a valid id
    ("GET", b"/payphone/demo/calls/" + CALL_ID.encode() + b"%2Fhangup"),
    ("GET", b"/payphone/demo/calls/" + CALL_ID.encode() + b"/hangup"),
    ("POST", b"/payphone/demo/calls/" + CALL_ID.encode() + b"/hangup"),
    ("GET", b"/payphone/demo/calls/" + CALL_ID.encode() + b"%252Fhangup"),
    ("GET", b"/payphone/demo/accounts/" + ADDRESS.encode() + b"/.."),
    ("GET", b"/payphone/demo/agent/runs/" + RUN_ID.encode() + b"/../../events"),
    ("GET", b"/payphone/demo/agent/runs/" + RUN_ID.encode() + b"%5C..%5Cstatus"),
    # anything else under the demo
    ("GET", b"/payphone/demo/agent/anything"),
    ("GET", b"/payphone/demo/agent/run"),
    ("DELETE", b"/payphone/demo/agent/run"),
    ("POST", b"/payphone/demo/events"),
    ("POST", b"/payphone/demo/agent/status"),
    ("GET", b"/payphone/demo/v1/admin/events"),
    ("GET", b"/payphone/demo/v1/quote"),
    ("POST", b"/payphone/demo/topup"),
    ("POST", b"/payphone/demo/channels/close"),
    ("GET", b"/payphone/demo"),
    ("GET", b"/payphone/demo/"),
    ("GET", b"/payphone/demo//health"),
    ("GET", b"/payphone/demo/health/"),
    ("GET", b"/payphone/demo/health/../../../v1/admin/events"),
    ("GET", b"/payphone/http://evil.example/health"),
    ("GET", b"/payphone/demo/health%3F@evil.example"),
])
def test_traversal_and_unlisted_paths_never_reach_the_demo(demo, method, raw_path):
    for prefix in (b"", b"/v1"):
        status = raw_call(method, prefix + raw_path, admin_headers())
        # 307 is the app's own trailing-slash redirect, to this API.
        assert status in (307, 404, 405, 422), (prefix + raw_path, status)
    assert demo.requests == []


def test_the_service_refuses_to_build_a_path_from_an_unchecked_segment(service):
    for build, good in ((service.account_path, ADDRESS), (service.call_path, CALL_ID),
                        (service.agent_run_path, RUN_ID)):
        assert build(good).endswith("/" + good)
        for bad in (good + "\n", good + "/..", "../" + good, "", good + "?x=1", " " + good):
            with pytest.raises(ValueError):
                build(bad)


# ===========================================================================
# P2 — the demo's answers
# ===========================================================================
@pytest.mark.parametrize("status,body", [
    (200, {"events": [{"id": 1, "summary": "é ünïcode", "data": {"amount_usd": "0.130000"}}], "last_id": 1}),
    (201, {"id": 3, "trigger": "manual"}),
    (202, {"run_id": RUN_ID}),
    (400, {"error": "invalid_request", "message": "The request is not valid."}),
    (404, {"error": "not_found", "message": "There is no such call."}),
    (409, {"error": "busy", "message": "A run is in progress."}),
    (422, {"error": "invalid_scenario", "message": "There is no such scenario."}),
    (429, {"error": "slow_down", "message": "Too many requests."}),
])
def test_2xx_and_4xx_come_back_unchanged(demo, seen, status, body):
    raw = json.dumps(body, ensure_ascii=False, indent=1).encode()
    demo.answers(status, content=raw, headers={
        "content-type": "application/json", "set-cookie": "demo=1", "x-demo-internal": "yes",
    })
    r = call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers())
    assert r.status_code == status
    assert r.content == raw
    assert r.headers["content-type"] == "application/json"
    assert "set-cookie" not in r.headers and "x-demo-internal" not in r.headers


def test_the_demos_401_is_a_502_misconfigured(demo, seen):
    demo.answers(401, {"error": "unauthorized", "message": "The admin token is required."},
                 headers={"WWW-Authenticate": "Bearer"})
    for method, path, _, _ in ROUTES:
        r = call(seen, method, path, headers=admin_headers())
        assert r.status_code == 502
        body = r.json()
        assert set(body) == {"error", "message"} and body["error"] == "payphone_misconfigured"
        assert "www-authenticate" not in r.headers


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_5xx_of_the_demo_is_a_502_unreachable(demo, seen, status):
    demo.answers(status, {"error": "agent_unreachable", "message": "The agent could not be reached."})
    r = call(seen, "GET", "/payphone/demo/agent/status", headers=admin_headers())
    assert r.status_code == 502 and r.json()["error"] == "payphone_unreachable"
    assert set(r.json()) == {"error", "message"}


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_not_followed(demo, seen, status):
    demo.answers(status, headers={"location": "http://evil.example/v1/admin/events"})
    r = call(seen, "GET", "/payphone/demo/events", headers=admin_headers())
    assert r.status_code == 502 and r.json()["error"] == "payphone_unreachable"
    assert len(demo.requests) == 1
    assert "location" not in r.headers


@pytest.mark.parametrize("content", [b"", b"<html>not the demo</html>", b"{\"cut\": "])
def test_an_answer_that_is_not_json_is_a_502(demo, seen, content):
    demo.answers(200, content=content)
    r = call(seen, "GET", "/payphone/demo/info", headers=admin_headers())
    assert r.status_code == 502 and r.json()["error"] == "payphone_unreachable"


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("connection refused"),
    httpx.ReadError("connection reset"),
    httpx.RemoteProtocolError("server disconnected"),
    httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}'"),
    httpx.ConnectTimeout("timed out"),
    httpx.ReadTimeout("timed out"),
    httpx.PoolTimeout("timed out"),
])
def test_unreachable_and_timeout_are_502(demo, seen, exc):
    demo.raises(exc)
    for method, path, _, _ in ROUTES:
        r = call(seen, method, path, headers=admin_headers())
        assert r.status_code == 502
        assert set(r.json()) == {"error", "message"} and r.json()["error"] == "payphone_unreachable"


def test_the_whole_exchange_is_bounded_not_only_each_phase(demo, seen, service, monkeypatch):
    async def never(request):
        await asyncio.sleep(30)
    demo.answer = never
    monkeypatch.setattr(service, "STATUS_TIMEOUT_SECONDS", 0.05)
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.status_code == 200
    assert r.json() == {"configured": True, "reachable": False, "detail": service.MSG_TIMEOUT}

    async def direct():
        with pytest.raises(service.PayphoneError) as caught:
            await service.send("GET", service.PATH_INFO, timeout=0.05)
        return caught.value
    error = run(direct())
    assert (error.status, error.code) == (502, "payphone_unreachable")


# ===========================================================================
# P1 — settings; P2 — status
# ===========================================================================
def test_not_configured_is_503_and_status_says_so(off, seen, service):
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.status_code == 200
    assert r.json() == {"configured": False, "reachable": False, "detail": service.MSG_OFF}
    for method, path, _, _ in ROUTES:
        r = call(seen, method, path, headers=admin_headers())
        assert r.status_code == 503
        assert r.json() == {"error": "payphone_not_configured", "message": service.MSG_OFF}
    assert off.requests == []


BAD_URLS = [
    "payphone.test:8402",
    "//payphone.test:8402",
    "ftp://payphone.test:8402",
    "file:///etc/passwd",
    "http://",
    "http://:8402",
    "http://payphone.test:8402/v1",
    "http://payphone.test:8402/v1/",
    "http://payphone.test:8402//",
    "http://payphone.test:8402?x=1",
    "http://payphone.test:8402/?x=1",
    "http://payphone.test:8402#frag",
    "http://user@payphone.test:8402",
    "http://user:secret-in-url@payphone.test:8402",
    "http://payphone.test:0",
    "http://payphone.test:65536",
    "http://payphone.test:84o2",
    "http://payphone.test:",
    "http://pay phone.test:8402",
    "http://payphone.test:8402\\@evil.example",
    "http://evil.example#@payphone.test:8402",
    "http://payphone.test:8402\nX-Injected: 1",
    "http://-payphone.test",
    "http://payphone_test",
    "http://[::1",
    "http://127.0.0.1:8402, http://evil.example",
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_a_url_that_is_not_scheme_host_port_is_not_configured(off, seen, service, monkeypatch, url):
    monkeypatch.setenv("PAYPHONE_URL", url)
    monkeypatch.setenv("PAYPHONE_ADMIN_TOKEN", TOKEN)
    assert service.read_settings() == (None, service.MSG_BAD_URL)
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.json() == {"configured": False, "reachable": False, "detail": service.MSG_BAD_URL}
    r = call(seen, "GET", "/payphone/demo/info", headers=admin_headers())
    assert r.status_code == 503 and r.json()["error"] == "payphone_not_configured"
    assert off.requests == []
    # logged once, and never with the value
    reports = [rec for rec in seen.caplog.records if rec.name == "services.payphone"]
    assert len(reports) == 1 and reports[0].levelno == logging.WARNING
    assert url not in reports[0].getMessage()
    assert "secret-in-url" not in seen.caplog.text
    assert url not in r.text


@pytest.mark.parametrize("url,base", [
    ("http://172.28.0.1:8402", "http://172.28.0.1:8402"),
    ("http://172.28.0.1:8402/", "http://172.28.0.1:8402"),
    ("  https://payphone.internal.example  ", "https://payphone.internal.example"),
    ("http://x402-service:8402", "http://x402-service:8402"),
    ("http://[fd00::1]:8402", "http://[fd00::1]:8402"),
    ("http://localhost", "http://localhost"),
])
def test_a_plain_url_is_accepted(off, service, monkeypatch, url, base):
    monkeypatch.setenv("PAYPHONE_URL", url)
    monkeypatch.setenv("PAYPHONE_ADMIN_TOKEN", TOKEN)
    upstream, reason = service.read_settings()
    assert reason == "" and upstream.base_url == base and upstream.token == TOKEN
    assert TOKEN not in repr(upstream)


@pytest.mark.parametrize("token", [None, "", "   ", "two words", "line\nbreak", "tab\there", "café", "x" * 513])
def test_a_missing_or_unusable_token_is_not_configured(off, seen, service, monkeypatch, token):
    monkeypatch.setenv("PAYPHONE_URL", BASE_URL)
    if token is not None:
        monkeypatch.setenv("PAYPHONE_ADMIN_TOKEN", token)
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.json() == {"configured": False, "reachable": False, "detail": service.MSG_BAD_TOKEN}
    r = call(seen, "GET", "/payphone/demo/summary", headers=admin_headers())
    assert r.status_code == 503 and r.json()["error"] == "payphone_not_configured"
    assert off.requests == []


def test_status_reachable(demo, seen, service):
    demo.answers(200, {"ok": True, "gate": {}, "driver": {"name": "simulated"}})
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.status_code == 200
    assert r.json() == {"configured": True, "reachable": True, "detail": service.MSG_READY}
    sent = demo.requests[0]
    assert (sent.method, str(sent.url)) == ("GET", BASE_URL + "/health")
    assert set(sent.extensions["timeout"].values()) == {3.0}


@pytest.mark.parametrize("answer", [
    lambda d: d.answers(204),
    lambda d: d.answers(404, {"error": "not_found", "message": "No."}),
    lambda d: d.answers(401, {"error": "unauthorized", "message": "No."}),
    lambda d: d.answers(503, {"ok": False}),
    lambda d: d.answers(302, headers={"location": "http://evil.example/"}),
    lambda d: d.answers(200, content=b"<html>"),
    lambda d: d.raises(httpx.ConnectError("refused")),
    lambda d: d.raises(httpx.ReadTimeout("timed out")),
    lambda d: d.raises(RuntimeError(f"unexpected {TOKEN}")),
])
def test_status_is_never_an_error_for_an_admin(demo, seen, answer):
    answer(demo)
    r = call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"configured", "reachable", "detail"}
    assert body["configured"] is True and body["reachable"] is False
    assert isinstance(body["detail"], str) and body["detail"]


# ===========================================================================
# P2 — the run body
# ===========================================================================
def test_run_body_is_passed_through(demo, seen):
    body = {"scenario": "open_call", "params": {"to": "+16175550123", "talk_seconds": 75,
                                                 "stop_paying_after": 0, "sim": {"outcome": "answer"}}}
    demo.answers(202, {"run_id": RUN_ID})
    r = call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), json=body)
    assert r.status_code == 202 and r.json() == {"run_id": RUN_ID}
    assert json.loads(demo.requests[0].content) == body


@pytest.mark.parametrize("content", [b"", b"not json", b"[1, 2]", b"\"capped_call\"", b"null", b"{\"scenario\": "])
def test_run_body_must_be_a_json_object(demo, seen, audit, content):
    r = call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), content=content)
    assert r.status_code == 422 and r.json()["error"] == "invalid_body"
    assert demo.requests == [] and audit == []


def test_run_body_over_16_kib_is_413_and_stays_here(demo, seen, audit):
    at_limit = json.dumps({"scenario": "topup", "pad": ""}).encode()
    at_limit = at_limit[:-2] + b"x" * (16 * 1024 - len(at_limit)) + b"\"}"
    assert len(at_limit) == 16 * 1024
    assert call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(),
                content=at_limit).status_code == 200
    assert len(demo.requests) == 1

    over = at_limit[:-2] + b"x\"}"

    async def chunked():
        for i in range(0, len(over), 1000):
            yield over[i:i + 1000]

    for content in (over, chunked()):
        r = call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), content=content)
        assert r.status_code == 413 and r.json()["error"] == "body_too_large"
    assert len(demo.requests) == 1 and len(audit) == 1


def test_the_billing_run_forwards_no_body(demo, seen):
    r = call(seen, "POST", "/payphone/demo/billing-runs", headers=admin_headers(),
             json={"trigger": "schedule", "channel_id": "0xabc"})
    assert r.status_code == 200
    assert demo.requests[0].content == b""
    assert "content-type" not in demo.requests[0].headers


# ===========================================================================
# The token stays here
# ===========================================================================
def test_an_answer_that_carries_the_token_is_withheld(demo, seen):
    demo.answers(200, {"echo": f"Bearer {TOKEN}"})
    r = call(seen, "GET", "/payphone/demo/info", headers=admin_headers())
    assert r.status_code == 502 and r.json()["error"] == "payphone_unreachable"


def test_the_token_is_in_no_response_and_no_log_record(demo, seen, service, monkeypatch):
    """Every kind of answer in one go; the ``seen`` fixture checks each response
    and every log record (DEBUG and up) of this test and of all the others."""
    outcomes = [
        lambda: demo.answers(200, {"ok": True}),
        lambda: demo.answers(401, {"error": "unauthorized", "message": "No."}),
        lambda: demo.answers(500, {"error": "boom", "message": "No."}),
        lambda: demo.answers(302, headers={"location": f"http://evil.example/?t={TOKEN}"}),
        lambda: demo.answers(200, {"echo": TOKEN}),
        lambda: demo.answers(404, {"error": "not_found", "message": TOKEN}),
        lambda: demo.raises(httpx.ConnectError(f"refused, headers were Bearer {TOKEN}")),
        lambda: demo.raises(httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}'")),
        lambda: demo.raises(httpx.ReadTimeout(f"timed out sending {TOKEN}")),
    ]
    for outcome in outcomes:
        outcome()
        for method, path in EVERY_ROUTE:
            call(seen, method, path, headers=admin_headers())
            call(seen, method, path, headers=bearer(7, "user", 42))
            call(seen, method, path)
    monkeypatch.setenv("PAYPHONE_URL", f"http://{TOKEN}@payphone.test")
    call(seen, "GET", "/payphone/status", headers=admin_headers())
    call(seen, "GET", "/payphone/demo/info", headers=admin_headers())
    assert len(seen.responses) == len(outcomes) * len(EVERY_ROUTE) * 3 + 2
    assert any(rec.name == "services.payphone" for rec in seen.caplog.records)


# ===========================================================================
# One shared client
# ===========================================================================
def test_one_shared_client_closed_at_shutdown(demo, seen, service):
    assert service._client is None
    call(seen, "GET", "/payphone/demo/info", headers=admin_headers())
    first = service._client
    call(seen, "GET", "/payphone/demo/summary", headers=admin_headers())
    call(seen, "GET", "/payphone/status", headers=admin_headers())
    assert service._client is first and not first.is_closed
    assert first.follow_redirects is False and first.trust_env is False
    run(service.close_client())
    assert first.is_closed and service._client is None
    run(service.close_client())  # closing twice is harmless


def test_the_api_shutdown_closes_the_client():
    import inspect
    import main
    assert "payphone_service.close_client()" in inspect.getsource(main.lifespan)


# ===========================================================================
# Audit
# ===========================================================================
def test_each_run_is_audited_with_who_and_what(demo, seen, audit):
    demo.answers(202, {"run_id": RUN_ID})
    r = call(seen, "POST", "/v1/payphone/demo/agent/run", headers=admin_headers(sub=9001),
             json={"scenario": "open_call", "params": {"to": "+16175550123", "talk_seconds": 75}})
    assert r.status_code == 202
    demo.answers(200, {"id": 4, "trigger": "manual", "total_usd": "0.130000"})
    r = call(seen, "POST", "/payphone/demo/billing-runs", headers=admin_headers(sub=9002))
    assert r.status_code == 200
    assert [row[:4] for row in audit] == [
        (9001, "u9001@test.example", "payphone_agent_run", "open_call"),
        (9002, "u9002@test.example", "payphone_billing_run", None),
    ]
    assert json.loads(audit[0][4]) == {"scenario": "open_call", "status": 202}
    assert json.loads(audit[1][4]) == {"scenario": None, "status": 200}
    assert audit[0][5] == "127.0.0.1"
    # no amounts, no parameters
    assert "+16175550123" not in repr(audit) and "0.130000" not in repr(audit)


def test_a_failed_run_is_audited_with_its_outcome(demo, seen, audit):
    demo.answers(409, {"error": "busy", "message": "A run is in progress."})
    call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), json={"scenario": "topup"})
    demo.raises(httpx.ConnectError("refused"))
    call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), json={"scenario": "topup"})
    assert [json.loads(row[4]) for row in audit] == [
        {"scenario": "topup", "status": 409}, {"scenario": "topup", "status": 502},
    ]


@pytest.mark.parametrize("scenario", [None, 7, "", "Capped Call", "x" * 41, "a\nb", ["topup"], "'; DROP"])
def test_a_scenario_that_is_not_a_name_is_audited_as_none(demo, seen, audit, scenario):
    body = {"params": {}} if scenario is None else {"scenario": scenario}
    call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers(), json=body)
    assert len(demo.requests) == 1  # the demo decides what a scenario is
    assert audit[0][3] is None and json.loads(audit[0][4])["scenario"] is None


def test_reads_are_not_audited(demo, seen, audit):
    for method, path in EVERY_ROUTE:
        if method == "GET":
            call(seen, method, path, headers=admin_headers())
    assert audit == []


def test_an_audit_failure_does_not_change_the_answer(demo, seen, service, monkeypatch):
    async def broken(query, *args):
        raise RuntimeError("database is away")
    monkeypatch.setattr(service.db, "execute", broken)
    demo.answers(202, {"run_id": RUN_ID})
    r = call(seen, "POST", "/payphone/demo/agent/run", headers=admin_headers())
    assert r.status_code == 202 and r.json() == {"run_id": RUN_ID}
    assert any("audit row" in rec.getMessage() for rec in seen.caplog.records)


def test_audit_rows_land_in_admin_audit_log(pg, service, monkeypatch, caplog):
    """The real INSERT against the real table (PostgreSQL from the init scripts)."""
    fake = FakeDemo()
    fake.answers(202, {"run_id": RUN_ID})
    monkeypatch.setenv("PAYPHONE_URL", BASE_URL)
    monkeypatch.setenv("PAYPHONE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(service, "transport", httpx.MockTransport(fake))

    async def go():
        from db import database as db
        await service.close_client()
        try:
            async with h.client() as c:
                run_response = await c.post("/v1/payphone/demo/agent/run", headers=admin_headers(sub=9003),
                                            json={"scenario": "capped_call", "params": {"max_seconds": 60}})
                bill_response = await c.post("/v1/payphone/demo/billing-runs", headers=admin_headers(sub=9003))
        finally:
            await service.close_client()
        rows = await db.fetch_all(
            "SELECT actor_user_id, actor_email, action, target_type, target_id, detail, ip_address "
            "FROM admin_audit_log WHERE actor_user_id = 9003 ORDER BY id"
        )
        return run_response, bill_response, [dict(r) for r in rows]

    run_response, bill_response, rows = pg.run(go())
    assert (run_response.status_code, bill_response.status_code) == (202, 202)
    assert [(r["action"], r["target_type"], r["target_id"]) for r in rows] == [
        ("payphone_agent_run", "payphone", "capped_call"),
        ("payphone_billing_run", "payphone", None),
    ]
    assert all(r["actor_email"] == "u9003@test.example" and r["ip_address"] == "127.0.0.1" for r in rows)
    assert json.loads(rows[0]["detail"]) == {"scenario": "capped_call", "status": 202}
    assert TOKEN not in repr(rows) and TOKEN not in caplog.text
