"""A small WebSocket client (RFC 6455) on the standard library, for the conversation helper.

Ported unchanged in behaviour from the Granite IVR engine (agent/granite_ivr/websocket.py).

Only what the helper needs: one connection, text and binary messages, ping and pong, close. No
extensions are offered, so a frame with a reserved bit set is a protocol error. Every length the
server sends is checked against a limit before anything is read or allocated.

Nothing here logs. Errors name a status code or a rule, never a header value: the handshake
carries the access token in `Authorization`.
"""

import base64
import hashlib
import os
import socket
import ssl
import struct
import threading
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, BINARY, CLOSE, PING, PONG = 0x1, 0x2, 0x8, 0x9, 0xA
CONTINUATION = 0x0
MAX_HANDSHAKE = 16 << 10
MAX_MESSAGE = 4 << 20
"""The largest message taken from the server. A second of 24 kHz audio is 64 KB as base64."""


class WebSocketError(Exception):
    """The connection failed or broke a rule. The message is safe to record."""


class Closed(WebSocketError):
    """The server closed the connection (`code` is its close code, or 1006 without one)."""

    def __init__(self, code: int) -> None:
        super().__init__(f"closed {code}")
        self.code = code


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def apply_mask(data: bytes, mask: bytes) -> bytes:
    """XOR with the 4-byte mask, as whole integers (the per-byte loop is 100 times slower)."""
    if not data:
        return b""
    repeated = (mask * (len(data) // 4 + 1))[: len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(repeated, "big")).to_bytes(
        len(data), "big"
    )


def encode_frame(opcode: int, payload: bytes, *, mask: bytes | None, fin: bool = True) -> bytes:
    """One frame. A client passes a 4-byte mask (RFC 6455 5.3); a server passes None."""
    head = bytearray([(0x80 if fin else 0) | opcode])
    masked = 0x80 if mask is not None else 0
    length = len(payload)
    if length < 126:
        head.append(masked | length)
    elif length < 1 << 16:
        head.append(masked | 126)
        head += struct.pack("!H", length)
    else:
        head.append(masked | 127)
        head += struct.pack("!Q", length)
    if mask is None:
        return bytes(head) + payload
    return bytes(head) + mask + apply_mask(payload, mask)


def read_exact(sock: socket.socket, count: int) -> bytes:
    chunks, left = [], count
    while left:
        chunk = sock.recv(min(left, 65536))
        if not chunk:
            raise Closed(1006)
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def read_frame(sock: socket.socket, *, expect_masked: bool, limit: int) -> tuple[bool, int, bytes]:
    """One frame as (fin, opcode, payload). `expect_masked`: True on a server, False on a client."""
    first, second = read_exact(sock, 2)
    if first & 0x70:
        raise WebSocketError("a reserved bit is set")
    fin, opcode = bool(first & 0x80), first & 0x0F
    masked, length = bool(second & 0x80), second & 0x7F
    if masked != expect_masked:
        raise WebSocketError("a frame is masked the wrong way")
    if opcode >= 0x8 and (not fin or length > 125):
        raise WebSocketError("a control frame is fragmented or too long")
    if length == 126:
        (length,) = struct.unpack("!H", read_exact(sock, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", read_exact(sock, 8))
    if length > limit:
        raise WebSocketError("a frame is longer than the limit")
    mask = read_exact(sock, 4) if masked else None
    payload = read_exact(sock, length)
    return fin, opcode, apply_mask(payload, mask) if mask else payload


class WebSocket:
    """One client connection. `recv` belongs to one thread; sends may come from any."""

    def __init__(self, sock: socket.socket, *, max_message: int = MAX_MESSAGE) -> None:
        self._sock = sock
        self._send_lock = threading.Lock()
        self._max_message = max_message
        self.closed = False

    def _send(self, opcode: int, payload: bytes) -> None:
        frame = encode_frame(opcode, payload, mask=os.urandom(4))
        with self._send_lock:
            if self.closed:
                raise Closed(1006)
            try:
                self._sock.sendall(frame)
            except OSError as exc:
                self.closed = True
                raise WebSocketError(f"send failed: {type(exc).__name__}") from exc

    def send_text(self, text: str) -> None:
        self._send(TEXT, text.encode())

    def ping(self) -> None:
        self._send(PING, b"")

    def recv(self) -> tuple[int, bytes]:
        """The next message as (TEXT or BINARY or PONG, payload). Pings are answered here. Raises
        Closed when the server closes, WebSocketError on a broken rule or a dead socket."""
        parts: list[bytes] = []
        kind = 0
        size = 0
        while True:
            try:
                fin, opcode, payload = read_frame(
                    self._sock, expect_masked=False, limit=self._max_message
                )
            except OSError as exc:
                self.closed = True
                raise WebSocketError(f"receive failed: {type(exc).__name__}") from exc
            except WebSocketError:
                self.closed = True
                raise
            if opcode == PING:
                self._send(PONG, payload)
            elif opcode == PONG:
                return PONG, payload
            elif opcode == CLOSE:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                try:
                    self._send(CLOSE, payload[:2])
                except WebSocketError:
                    pass
                self.closed = True
                raise Closed(code)
            elif opcode in (TEXT, BINARY, CONTINUATION):
                if (opcode == CONTINUATION) != bool(parts):
                    self.closed = True
                    raise WebSocketError("a message's frames are out of order")
                kind = kind or opcode
                size += len(payload)
                if size > self._max_message:
                    self.closed = True
                    raise WebSocketError("a message is longer than the limit")
                parts.append(payload)
                if fin:
                    return kind, b"".join(parts)
            else:
                self.closed = True
                raise WebSocketError("an unknown opcode")

    def close(self, code: int = 1000) -> None:
        """Say goodbye and close the socket. Never raises."""
        try:
            if not self.closed:
                self._send(CLOSE, struct.pack("!H", code))
        except WebSocketError:
            pass
        self.closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


def _read_handshake(sock: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(1)
        if not chunk:
            raise WebSocketError("the server closed during the handshake")
        data += chunk
        if len(data) > MAX_HANDSHAKE:
            raise WebSocketError("the handshake answer is too long")
    return data


def connect(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
    context: ssl.SSLContext | None = None,
) -> WebSocket:
    """Open `ws://` or `wss://` and upgrade. `timeout` bounds the connect and the handshake; the
    socket is left blocking afterwards (the reader thread waits on it, pings prove it lives)."""
    parts = urlsplit(url)
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise WebSocketError("not a ws:// or wss:// address")
    secure = parts.scheme == "wss"
    port = parts.port or (443 if secure else 80)
    try:
        sock = socket.create_connection((parts.hostname, port), timeout=timeout)
    except OSError as exc:
        raise WebSocketError(f"connect failed: {type(exc).__name__}") from exc
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if secure:
            context = context or ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=parts.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        default_port = port == (443 if secure else 80)
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {parts.hostname}" + ("" if default_port else f":{port}"),
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for name, value in (headers or {}).items():
            if any(c in name + value for c in "\r\n"):
                raise WebSocketError("a header has a line break")
            lines.append(f"{name}: {value}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        answer = _read_handshake(sock).decode("latin-1").split("\r\n")
        status = answer[0].split(" ")
        if len(status) < 2 or status[1] != "101":
            code = status[1] if len(status) > 1 and status[1].isdigit() else "?"
            raise WebSocketError(f"the server answered {code} to the upgrade")
        fields = {}
        for line in answer[1:]:
            name, _, value = line.partition(":")
            fields[name.strip().lower()] = value.strip()
        if fields.get("sec-websocket-accept") != accept_key(key):
            raise WebSocketError("the server's accept key is wrong")
        if fields.get("sec-websocket-extensions"):
            raise WebSocketError("the server chose an extension nobody offered")
        sock.settimeout(None)
    except (OSError, WebSocketError) as exc:
        sock.close()
        if isinstance(exc, WebSocketError):
            raise
        raise WebSocketError(f"handshake failed: {type(exc).__name__}") from exc
    return WebSocket(sock)
