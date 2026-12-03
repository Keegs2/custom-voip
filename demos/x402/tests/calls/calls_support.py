"""Shared helpers for the call-driver tests: a recording listener and event
sink, settings built from a plain mapping, and a scripted fake Event Socket
server on a loopback socket."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Callable
from urllib.parse import quote

from x402demo.contracts import CallEnded
from x402demo.settings import Settings

PASSWORD = "esl-test-password-7Hq"
ALLOWED = "+16175550123"
OTHER_ALLOWED = "+14155550199"


def make_settings(**overrides: str) -> Settings:
    env = {
        "X402_PAY_TO": "0x" + "1" * 40,
        "X402_ADMIN_TOKEN": "t" * 32,
        "X402_CALL_DRIVER": "esl",
        "X402_ESL_HOST": "127.0.0.1",
        "X402_ESL_PORT": "8021",
        "X402_ESL_PASSWORD": PASSWORD,
        "X402_ESL_SBC_PROXY": "10.0.0.5:5060",
        "X402_ESL_CALLER_ID": "+16175550100",
        "X402_ESL_CUSTOMER_ID": "42",
        "X402_ALLOWED_DESTINATIONS": f"{ALLOWED},{OTHER_ALLOWED}",
    }
    env.update(overrides)
    return Settings.from_env(env)


class Recorder:
    """A CallListener and EventSink that remember what they were told."""

    def __init__(self) -> None:
        self.answers: list[tuple[str, datetime]] = []
        self.ends: list[CallEnded] = []
        self.order: list[str] = []
        self.events: list[dict] = []
        self.on_answer_hook: Callable[[str], object] | None = None

    async def on_answer(self, call_id: str, answered_at: datetime) -> None:
        self.answers.append((call_id, answered_at))
        self.order.append(f"answer:{call_id}")
        if self.on_answer_hook is not None:
            result = self.on_answer_hook(call_id)
            if asyncio.iscoroutine(result):
                await result

    async def on_end(self, ended: CallEnded) -> None:
        self.ends.append(ended)
        self.order.append(f"end:{ended.call_id}")

    def emit(self, actor, kind, summary, *, call_id=None, payer=None, data=None) -> None:
        self.events.append({"actor": actor, "kind": kind, "summary": summary, "call_id": call_id, "data": data or {}})


async def wait_until(predicate: Callable[[], object], timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def call_id(n: int = 1) -> str:
    return "call_" + f"{n:020x}"


class FakeEsl:
    """Speaks just enough of the Event Socket protocol to script a call."""

    def __init__(self, password: str = PASSWORD) -> None:
        self.password = password
        self.rude = False
        self.accept_bgapi = True
        self.auth_attempts: list[str] = []
        self.subscriptions: list[str] = []
        self.commands: list[str] = []       # api and bgapi command lines, in order
        self.job_uuids: list[str] = []
        self.writes: list[list[str]] = []   # the api commands that arrived together in one read
        self.connections = 0
        self.api_handler: Callable[[str], str] = lambda command: "+OK"
        self._server: asyncio.AbstractServer | None = None
        self._writer: asyncio.StreamWriter | None = None
        self.port = 0
        # With a scale set, the fake also runs the switch's scheduler: one
        # switch second lasts ``scale`` real seconds.
        self.scale: float | None = None
        self.fired: list[tuple[str, str]] = []      # (scheduler group, cause) of every hang-up that came due
        self._on_answer_seconds: dict[str, int] = {}
        self._answered: dict[str, tuple[float, int]] = {}   # channel -> (real clock, switch epoch second)
        self._timers: dict[str, list[asyncio.TimerHandle]] = {}

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.drop()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def drop(self) -> None:
        if self._writer is not None:
            self._writer.transport.abort()
            self._writer = None

    def _frame(self, headers: dict[str, str], body: str = "") -> None:
        assert self._writer is not None
        lines = [f"{k}: {v}" for k, v in headers.items()]
        if body:
            lines.append(f"Content-Length: {len(body.encode())}")
        self._writer.write(("\n".join(lines) + "\n\n" + body).encode())

    def send_event(self, name: str, headers: dict[str, str] | None = None, body: str = "") -> None:
        fields = {"Event-Name": name, **(headers or {})}
        text = "\n".join(f"{k}: {quote(str(v))}" for k, v in fields.items())
        if body:
            text += f"\nContent-Length: {len(body.encode())}\n\n{body}"
        else:
            text += "\n\n"
        self._frame({"Content-Type": "text/event-plain"}, text)

    def answer(self, channel: str, answered_micros: int = 1_700_000_010_000_000) -> None:
        if self.scale is not None:
            self._answered[channel] = (asyncio.get_running_loop().time(), answered_micros // 1_000_000)
            if channel in self._on_answer_seconds:      # what execute_on_answer=sched_hangup:+N does
                self._schedule(channel, channel, self._on_answer_seconds[channel] * self.scale, "ALLOTTED_TIMEOUT")
        self.send_event("CHANNEL_ANSWER", {"Unique-ID": channel, "Caller-Channel-Answered-Time": answered_micros})

    def _schedule(self, group: str, channel: str, delay: float, cause: str) -> None:
        handle = asyncio.get_running_loop().call_later(max(delay, 0), self._come_due, group, channel, cause)
        self._timers.setdefault(group, []).append(handle)

    def _come_due(self, group: str, channel: str, cause: str) -> None:
        if channel not in self._answered or self._writer is None:
            return
        answered_clock, _ = self._answered.pop(channel)
        self.fired.append((group, cause))
        switch_ms = int((asyncio.get_running_loop().time() - answered_clock) / self.scale * 1000)
        self.hangup_complete(channel, cause, variable_billmsec=switch_ms, variable_sip_hangup_disposition="send_bye")

    def _run_scheduler(self, command: str) -> str | None:
        words = command.split(" ")
        if words[0] == "sched_del":
            for handle in self._timers.pop(words[1], []):
                handle.cancel()
            return "+OK Deleted"
        if words[0] == "sched_hangup":
            self._schedule(words[2], words[2], int(words[1]) * self.scale, words[3])
            return "+OK"
        if words[0] == "sched_api" and words[3] == "uuid_kill":
            when, group, channel, cause = words[1], words[2], words[4], words[5]
            if when.startswith("+"):
                delay = int(when) * self.scale
            else:
                answered_clock, answered_epoch = self._answered[channel]
                delay = answered_clock + (int(when) - answered_epoch) * self.scale - asyncio.get_running_loop().time()
            self._schedule(group, channel, delay, cause)
            return "+OK Added: 7"
        if words[0] == "uuid_kill":
            if words[1] not in self._answered:
                return "-ERR No such channel!"
            self._come_due("uuid_kill", words[1], words[2])
            return "+OK"
        return None

    def hangup_complete(self, channel: str, cause: str, **extra: object) -> None:
        self.send_event("CHANNEL_HANGUP_COMPLETE", {"Unique-ID": channel, "Hangup-Cause": cause, **extra})

    def job_result(self, index: int, result: str) -> None:
        self.send_event("BACKGROUND_JOB", {"Job-UUID": self.job_uuids[index]}, body=result + "\n")

    def api_commands(self, prefix: str) -> list[str]:
        return [c for c in self.commands if c.startswith(prefix)]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writer = writer
        try:
            if self.rude:
                self._frame({"Content-Type": "text/rude-rejection"}, "Access Denied, go away.\n")
                await writer.drain()
                writer.close()
                return
            self._frame({"Content-Type": "auth/request"})
            buffer = b""
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    return
                buffer += chunk
                together: list[str] = []
                while b"\n\n" in buffer:
                    raw, buffer = buffer.split(b"\n\n", 1)
                    lines = raw.decode().split("\n")
                    self._handle(lines, together)
                if together:
                    self.writes.append(together)
                await writer.drain()
        except (ConnectionError, OSError):
            return
        finally:
            writer.close()

    def _handle(self, lines: list[str], together: list[str]) -> None:
        verb, _, rest = lines[0].partition(" ")
        if verb == "auth":
            self.auth_attempts.append(rest)
            ok = rest == self.password
            self._frame({"Content-Type": "command/reply", "Reply-Text": "+OK accepted" if ok else "-ERR invalid"})
        elif verb == "event":
            self.subscriptions.append(rest)
            self._frame({"Content-Type": "command/reply", "Reply-Text": "+OK event listener enabled plain"})
        elif verb == "api":
            self.commands.append(rest)
            together.append(rest)
            reply = self._run_scheduler(rest) if self.scale is not None else None
            self._frame({"Content-Type": "api/response"}, (reply or self.api_handler(rest)) + "\n")
        elif verb == "bgapi":
            self.commands.append(rest)
            job = next(l.partition(": ")[2] for l in lines[1:] if l.startswith("Job-UUID"))
            variables = dict(v.split("=", 1) for v in rest[rest.index("{") + 1:rest.index("}")].split(","))
            if variables.get("execute_on_answer", "").startswith("sched_hangup:+"):
                self._on_answer_seconds[variables["origination_uuid"]] = int(variables["execute_on_answer"][14:])
            self.job_uuids.append(job)
            reply = f"+OK Job-UUID: {job}" if self.accept_bgapi else "-ERR no reply"
            self._frame({"Content-Type": "command/reply", "Reply-Text": reply})
