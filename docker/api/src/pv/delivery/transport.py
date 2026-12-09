"""The one way a callback leaves the platform (contract K7, SSRF).

For every request: the URL is parsed, its host is resolved, every resolved
address must be public, and the connection is made **to the address that was
checked** (the URL handed to the HTTP client names the IP; the original host
travels in the ``Host`` header and, for https, as the TLS server name, so the
certificate is still verified against the host). A second DNS answer can
therefore never redirect the request. Redirects are not followed, proxies
from the environment are ignored, and at most :data:`RESPONSE_EXCERPT_BYTES`
of the response are read.

Test seams (replace in tests, never in code): :data:`resolve` and
:data:`transport`.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

import httpx

TIMEOUT_SECONDS = 5.0
RESPONSE_EXCERPT_BYTES = 2048
USER_AGENT = "Granite-CRAG-Voice/2"

#: IPv6 ranges that embed an IPv4 address the IPv4 rules would refuse
#: (NAT64, 6to4, Teredo); ``is_global`` alone does not cover them.
_EMBEDDING_V6 = tuple(ipaddress.ip_network(n) for n in
                      ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"))


class Refused(Exception):
    """The URL may not be called. ``final`` is False when a retry could
    succeed (the name did not resolve)."""

    def __init__(self, reason: str, *, final: bool = True):
        super().__init__(reason)
        self.reason = reason
        self.final = final


@dataclass(frozen=True)
class Result:
    status_code: Optional[int]
    latency_ms: int
    error: Optional[str]
    response_excerpt: Optional[str]
    final: bool = False

    @property
    def delivered(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300


def is_public_address(value: str) -> bool:
    """True only for a globally routable unicast address."""
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in net for net in _EMBEDDING_V6):
            return False
    return ip.is_global and not ip.is_multicast


async def _system_resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


#: Test seam: ``resolve(host, port) -> [address, ...]``.
resolve: Callable[[str, int], Awaitable[list[str]]] = _system_resolve

#: Test seam: an ``httpx`` transport used instead of the network.
transport: Optional[httpx.AsyncBaseTransport] = None


async def checked_address(url: str) -> tuple[str, str, int, str]:
    """``(scheme, host, port, address)`` for a URL that may be called, where
    ``address`` is a public address the host resolves to. Raises
    :class:`Refused` otherwise."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise Refused("invalid_url")
    if parts.scheme not in ("http", "https"):
        raise Refused("scheme_not_allowed")
    if parts.username is not None or parts.password is not None:
        raise Refused("credentials_in_url")
    host = parts.hostname
    if not host:
        raise Refused("invalid_url")
    port = port or (443 if parts.scheme == "https" else 80)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolve(host, port)
        except Exception:  # noqa: BLE001 — any resolver failure is "did not resolve"
            raise Refused("host_not_resolved", final=False)
        if not addresses:
            raise Refused("host_not_resolved", final=False)
    if not all(is_public_address(a) for a in addresses):
        raise Refused("address_not_public")
    return parts.scheme, host, port, addresses[0]


def _pinned_url(url: str, scheme: str, port: int, address: str) -> str:
    parts = urlsplit(url)
    literal = f"[{address}]" if ":" in address else address
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return f"{scheme}://{literal}:{port}{target}"


def _host_header(scheme: str, host: str, port: int) -> str:
    literal = f"[{host}]" if ":" in host else host
    default = 443 if scheme == "https" else 80
    return literal if port == default else f"{literal}:{port}"


def _text(raw: bytes) -> str:
    # PostgreSQL text cannot hold a NUL byte.
    return raw.decode("utf-8", "replace").replace("\x00", "")


async def _exchange(method: str, url: str, body: Optional[bytes],
                    headers: dict[str, str]) -> tuple[int, str]:
    scheme, host, port, address = await checked_address(url)
    request_headers = {**headers, "Host": _host_header(scheme, host, port),
                       "User-Agent": USER_AGENT}
    async with httpx.AsyncClient(transport=transport, follow_redirects=False,
                                 trust_env=False, timeout=TIMEOUT_SECONDS) as client:
        request = client.build_request(
            method, _pinned_url(url, scheme, port, address), content=body,
            headers=request_headers, extensions={"sni_hostname": host})
        response = await client.send(request, stream=True)
        try:
            excerpt = b""
            async for chunk in response.aiter_bytes():
                excerpt += chunk
                if len(excerpt) >= RESPONSE_EXCERPT_BYTES:
                    break
        finally:
            await response.aclose()
    return response.status_code, _text(excerpt[:RESPONSE_EXCERPT_BYTES])


async def send(method: str, url: str, body: Optional[bytes],
               headers: dict[str, str]) -> Result:
    """One attempt. Never raises; the whole exchange is bounded by
    :data:`TIMEOUT_SECONDS`. Errors are reported by class name only: an
    exception's text can quote the request, and the request carries
    signatures."""
    started = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            status_code, excerpt = await _exchange(method, url, body, headers)
    except Refused as refusal:
        return Result(None, elapsed(), refusal.reason, None, final=refusal.final)
    except TimeoutError:
        return Result(None, elapsed(), "timeout", None)
    except Exception as exc:  # noqa: BLE001
        return Result(None, elapsed(), type(exc).__name__, None)
    error = None if 200 <= status_code < 300 else f"http_{status_code}"
    return Result(status_code, elapsed(), error, excerpt)
