"""A minimal asyncio client for the FreeSWITCH Event Socket (inbound mode).

One TCP connection carries commands and events. Replies come back in the
order the commands were sent, so a queue of futures is all the correlation
needed; events are handed to a callback as they arrive. The connection does
not reconnect: the driver owns that, because a lost connection has
consequences for every call in progress.

The password is written to the socket once and appears nowhere else: not in
a log line, an exception or ``repr``.
"""
from __future__ import annotations

import asyncio
from collections import deque
from typing import Callable
from urllib.parse import unquote

#: The only events the driver needs.
EVENTS = ("CHANNEL_ANSWER", "CHANNEL_HANGUP_COMPLETE", "BACKGROUND_JOB")

Event = dict[str, str]
EventHandler = Callable[[Event, str], None]


class EslError(Exception):
    """The switch refused, did not answer in time, or the connection is gone."""


def assert_command_safe(command: str) -> None:
    """Event Socket frames end at a blank line, so a line break inside a
    command would start a second command. Nothing with one is ever sent."""
    if not command or any(c in command for c in "\r\n\x00"):
        raise EslError("refusing to send a command with a line break in it")


def _parse_event(payload: bytes) -> tuple[Event, str]:
    text = payload.decode("utf-8", "replace")
    head, _, body = text.partition("\n\n")
    headers: Event = {}
    for line in head.split("\n"):
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip()] = unquote(value.strip())
    return headers, body


class EslConnection:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        on_event: EventHandler,
        command_timeout: float,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._on_event = on_event
        self._command_timeout = command_timeout
        self._pending: deque[asyncio.Future[tuple[dict[str, str], str]]] = deque()
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self.closed = asyncio.Event()
        self.close_reason = ""

    @classmethod
    async def open(
        cls,
        host: str,
        port: int,
        password: str,
        on_event: EventHandler,
        *,
        connect_timeout: float,
        command_timeout: float,
    ) -> "EslConnection":
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), connect_timeout)
        except asyncio.TimeoutError as e:
            raise EslError("timed out connecting to the Event Socket") from e
        except OSError as e:
            raise EslError(f"cannot connect to the Event Socket: {e.strerror or type(e).__name__}") from e
        conn = cls(reader, writer, on_event, command_timeout)
        try:
            await asyncio.wait_for(conn._handshake(password), connect_timeout)
        except asyncio.TimeoutError as e:
            await conn.close()
            raise EslError("the Event Socket did not complete the handshake in time") from e
        except BaseException:
            await conn.close()
            raise
        conn._reader_task = asyncio.get_running_loop().create_task(conn._read_loop(), name="x402-esl-reader")
        return conn

    async def _handshake(self, password: str) -> None:
        assert_command_safe(password)
        headers, _ = await self._read_frame()
        content_type = headers.get("Content-Type", "")
        if content_type == "text/rude-rejection":
            raise EslError("the Event Socket refused this address (its access list)")
        if content_type != "auth/request":
            raise EslError("the Event Socket did not ask for authentication")
        self._writer.write(b"auth " + password.encode() + b"\n\n")
        await self._writer.drain()
        headers, _ = await self._read_frame()
        if not headers.get("Reply-Text", "").startswith("+OK"):
            raise EslError("the Event Socket rejected the password")
        self._writer.write(f"event plain {' '.join(EVENTS)}\n\n".encode())
        await self._writer.drain()
        headers, _ = await self._read_frame()
        if not headers.get("Reply-Text", "").startswith("+OK"):
            raise EslError("the Event Socket refused the event subscription")

    async def _read_frame(self) -> tuple[dict[str, str], bytes]:
        headers: dict[str, str] = {}
        while True:
            line = await self._reader.readline()
            if not line:
                raise EslError("the Event Socket closed the connection")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                if headers:
                    break
                continue
            key, sep, value = text.partition(":")
            if sep:
                headers[key.strip()] = value.strip()
        body = b""
        length = headers.get("Content-Length", "")
        if length.isdigit() and int(length) > 0:
            try:
                body = await self._reader.readexactly(int(length))
            except asyncio.IncompleteReadError as e:
                raise EslError("the Event Socket closed the connection") from e
        return headers, body

    async def _read_loop(self) -> None:
        reason = "the Event Socket closed the connection"
        try:
            while True:
                headers, body = await self._read_frame()
                content_type = headers.get("Content-Type", "")
                if content_type in ("command/reply", "api/response"):
                    if self._pending:
                        future = self._pending.popleft()
                        if not future.done():
                            future.set_result((headers, body.decode("utf-8", "replace")))
                elif content_type == "text/event-plain":
                    self._on_event(*_parse_event(body))
                elif content_type == "text/disconnect-notice":
                    reason = "the switch closed the Event Socket session"
                    return
        except (EslError, OSError) as e:
            reason = str(e)
        finally:
            self._shut(reason)

    def _shut(self, reason: str) -> None:
        if self.closed.is_set():
            return
        self.close_reason = reason
        self.closed.set()
        while self._pending:
            future = self._pending.popleft()
            if not future.done():
                future.set_exception(EslError(reason))
        self._writer.close()

    async def close(self) -> None:
        self._shut("closed by the driver")
        if self._reader_task is not None and self._reader_task is not asyncio.current_task():
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
        try:
            await asyncio.wait_for(self._writer.wait_closed(), 1.0)
        except (asyncio.TimeoutError, OSError):
            pass

    async def _exchange(self, frames: list[str]) -> list[tuple[dict[str, str], str]]:
        """Send the frames in ONE write and wait for one reply each.

        One write matters for the pair of commands that moves a call's
        lease: the switch has both or neither."""
        for frame in frames:
            for line in frame.split("\n"):
                assert_command_safe(line)
        if self.closed.is_set():
            raise EslError(self.close_reason)
        loop = asyncio.get_running_loop()
        futures = [loop.create_future() for _ in frames]
        async with self._write_lock:
            if self.closed.is_set():
                raise EslError(self.close_reason)
            self._pending.extend(futures)
            self._writer.write("".join(f"{frame}\n\n" for frame in frames).encode())
            try:
                await self._writer.drain()
            except OSError as e:
                raise EslError("the Event Socket closed the connection") from e
        try:
            # A reply that arrives after the timeout still resolves its own
            # future, so the queue never loses step with the switch.
            return list(await asyncio.wait_for(asyncio.gather(*futures), self._command_timeout))
        except asyncio.TimeoutError as e:
            raise EslError("the switch did not answer the command in time") from e

    async def api(self, *commands: str) -> list[str]:
        """Run ``api`` commands; returns each response body, stripped."""
        replies = await self._exchange([f"api {command}" for command in commands])
        return [body.strip() for _, body in replies]

    async def bgapi(self, command: str, job_uuid: str) -> None:
        """Queue a background command. Its result arrives later as a
        BACKGROUND_JOB event carrying ``job_uuid``."""
        ((headers, _),) = await self._exchange([f"bgapi {command}\nJob-UUID: {job_uuid}"])
        if not headers.get("Reply-Text", "").startswith("+OK"):
            raise EslError("the switch did not accept the command")
