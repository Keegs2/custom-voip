"""Test only: a fake live voice service on 127.0.0.1, speaking exactly what bab/live_wire.py speaks.

Ported from the Granite IVR engine's harness (harness/runner/fake_live.py), far enough to drive
the helper end to end without the network: the WebSocket upgrade with the bearer token check,
the setup, session-resumption handles, goAway, and "speaking" (tones, sent faster than they play).
What changed: the reference recognised the test caller's recorded speech by its loudness shape;
here each test hands the server a script of what it does after each thing it receives, because
the helper's audio leg is a stand-in in these tests (there is no FreeSWITCH). It proves the
helper against live_wire.py, not against Google (live_wire.py says what is unverified).

Script (all keys optional):
  mode            "talk" (default), "reject_http" (403 to the upgrade), "reject_setup" (close
                  1008 after the setup), "no_answer" (accept TCP, never answer)
  greeting_s      seconds of greeting tone sent after the helper's first typed turn (default 0.2)
  after_greeting  list of server messages (dicts) sent after the greeting's turnComplete
  on_tool         {"<tool name>": [list of server messages]}: sent after each tool response of
                  that name, in order (one list item per response); "*" matches any name
  go_away_after_s send goAway this long after the setup (go_away_left_s, default 4)
"""

import base64
import json
import math
import socket
import struct
import threading
import time

from bab.websocket import BINARY, CLOSE, PING, PONG, TEXT, WebSocketError, accept_key, encode_frame, read_frame

RATE_OUT = 24000


def tone(seconds: float, hz: float = 440.0) -> bytes:
    count = int(seconds * RATE_OUT)
    return struct.pack(
        f"<{count}h", *(int(6000 * math.sin(2 * math.pi * hz * i / RATE_OUT)) for i in range(count))
    )


def audio(seconds: float) -> dict:
    data = base64.b64encode(tone(seconds)).decode()
    return {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": data}}]}}}


def tool_call(name: str, call_id: str, **args) -> dict:
    return {"toolCall": {"functionCalls": [{"id": call_id, "name": name, "args": args}]}}


TURN_COMPLETE = {"serverContent": {"turnComplete": True}}


class FakeLive:
    def __init__(self, token: str, script: dict) -> None:
        self.token = token
        self.script = script
        self.log: list[dict] = []
        self.lock = threading.Lock()
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        self.sessions = 0
        self.closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws/google.cloud.aiplatform.v1.LlmBidiService/BidiGenerateContent"

    def record(self, **fields) -> None:
        with self.lock:
            self.log.append(fields)

    def events(self, name: str) -> list[dict]:
        with self.lock:
            return [entry for entry in self.log if entry.get("event") == name]

    def close(self) -> None:
        self.closed = True
        try:
            self.server.close()
        except OSError:
            pass

    def _accept(self) -> None:
        while not self.closed:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.sessions += 1
            threading.Thread(target=_Session(self, conn, self.sessions).run, daemon=True).start()


class _Session:
    def __init__(self, fake: FakeLive, sock: socket.socket, number: int) -> None:
        self.fake, self.sock, self.number = fake, sock, number
        self.lock = threading.Lock()
        self.open = True
        self.tool_answers: dict[str, int] = {}

    def send(self, message: dict) -> None:
        frame = encode_frame(BINARY, json.dumps(message).encode(), mask=None)
        with self.lock:
            if self.open:
                try:
                    self.sock.sendall(frame)
                except OSError:
                    self.open = False

    def close(self, code: int | None) -> None:
        with self.lock:
            if self.open and code is not None:
                try:
                    self.sock.sendall(encode_frame(CLOSE, struct.pack("!H", code), mask=None))
                except OSError:
                    pass
            self.open = False
        try:
            self.sock.close()
        except OSError:
            pass

    def on_message(self, message: dict) -> None:
        script = self.fake.script
        if "setup" in message:
            setup = message["setup"]
            self.fake.record(event="setup", session=self.number, setup=setup)
            if script.get("mode") == "reject_setup":
                self.close(1008)
                return
            self.send({"setupComplete": {}})
            self.send({"sessionResumptionUpdate": {"newHandle": f"handle-{self.number}", "resumable": True}})
            after = script.get("go_away_after_s")
            if after:
                threading.Timer(after, self.send, ({"goAway": {"timeLeft": f"{script.get('go_away_left_s', 4)}s"}},)).start()
        elif "clientContent" in message:
            text = message["clientContent"]["turns"][0]["parts"][0]["text"]
            self.fake.record(event="client_text", session=self.number, text=text)
            self.send({"serverContent": {"outputTranscription": {"text": "Hello, how can I help?"}}})
            self.send(audio(script.get("greeting_s", 0.2)))
            self.send(TURN_COMPLETE)
            for item in script.get("after_greeting", []):
                self.send(item)
        elif "realtimeInput" in message:
            self.fake.record(event="audio_in", session=self.number, bytes=len(message["realtimeInput"]["audio"]["data"]))
        elif "toolResponse" in message:
            answer = message["toolResponse"]["functionResponses"][0]
            name = answer["name"]
            self.fake.record(event="tool_response", session=self.number, name=name, id=answer["id"], response=answer["response"])
            replies = script.get("on_tool", {}).get(name) or script.get("on_tool", {}).get("*") or []
            index = self.tool_answers.get(name, 0)
            self.tool_answers[name] = index + 1
            if index < len(replies):
                for item in replies[index]:
                    self.send(item)

    def run(self) -> None:
        try:
            request = b""
            while b"\r\n\r\n" not in request and len(request) < 16384:
                chunk = self.sock.recv(1)
                if not chunk:
                    return
                request += chunk
            lines = request.decode("latin-1").split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
            authorised = headers.get("authorization") == f"Bearer {self.fake.token}"
            self.fake.record(event="connect", session=self.number, path=lines[0].split(" ")[1], authorised=authorised)
            mode = self.fake.script.get("mode", "talk")
            if mode == "no_answer":
                time.sleep(30)
                return
            if not authorised or mode == "reject_http":
                self.sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            self.sock.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept_key(headers['sec-websocket-key'])}\r\n\r\n"
                ).encode()
            )
            while self.open:
                _, opcode, payload = read_frame(self.sock, expect_masked=True, limit=1 << 22)
                if opcode == PING:
                    with self.lock:
                        self.sock.sendall(encode_frame(PONG, payload, mask=None))
                elif opcode == CLOSE:
                    break
                elif opcode in (TEXT, BINARY):
                    self.on_message(json.loads(payload))
        except (OSError, WebSocketError, ValueError, KeyError, IndexError):
            pass
        finally:
            self.fake.record(event="closed", session=self.number)
            self.close(None)
