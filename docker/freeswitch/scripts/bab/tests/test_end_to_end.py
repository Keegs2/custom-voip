"""The helper end to end against the fake live service (tests/fake_live.py) on 127.0.0.1: the
WebSocket client, the bearer token, the setup with three tools, the actions answered over the
wire, renewal on goAway, and the result file and tmpfs hygiene. No FreeSWITCH: the audio leg is a
stand-in that "connects" when the heartbeat says ready, as the call script would start it."""

import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bab import converse, live_wire
from bab.tests import fake_live
from bab.tests.fake_live import TURN_COMPLETE, audio, tool_call
from bab.tests.support import SECRET_NUMBER, envelope, plan_doc, settings

CONV = "15286521-27ee-4aca-9b28-c45b049decf9"
TOKEN = "test-token-not-a-secret"


class FakeLeg:
    """mod_bab_audio's stand-in: connects once the helper says `ready`, reports playback."""

    def __init__(self, path, events):
        self.events, self.sent, self.stop = events, [], False
        self.hb = Path(str(path)[: -len(".sock")] + ".hb")
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self):
        deadline = time.monotonic() + 10
        connected = False
        result = Path(str(self.hb)[: -len(".hb")] + ".result")
        while not self.stop and time.monotonic() < deadline:
            try:
                if not connected and " ready " in self.hb.read_text():
                    self.events.put(("leg_connected",))
                    connected = True
            except OSError:
                pass
            if connected and result.exists():
                # The call script read the result and stops the audio leg.
                self.events.put(("leg_closed",))
                return
            time.sleep(0.02)

    def audio(self, pcm):
        self.sent.append(len(pcm))
        self.events.put(("leg", b"p"))
        self.events.put(("leg", b"e"))

    def clear(self):
        self.events.put(("leg", b"c" + (0).to_bytes(4, "little")))

    def wake(self):
        pass

    def close(self):
        self.stop = True


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        token = self.dir / "token"
        token.write_text(TOKEN + "\n")
        self.token_source = f"file://{token}"
        originals = (converse.Leg, converse.on_tmpfs)
        converse.Leg = FakeLeg
        converse.on_tmpfs = lambda path: True
        self.addCleanup(lambda: (setattr(converse, "Leg", originals[0]), setattr(converse, "on_tmpfs", originals[1])))

    def run_helper(self, script, env_doc=None, **settings_env):
        fake = fake_live.FakeLive(TOKEN, script)
        self.addCleanup(fake.close)
        s = settings(self.tmp.name, BAB_ENDPOINT=fake.url, BAB_TOKEN_SOURCE=self.token_source, **settings_env)
        base = self.dir / f"{CONV}.1"
        base.with_name(base.name + ".plan").write_text(json.dumps(env_doc or envelope()))
        outcome = {}
        thread = threading.Thread(target=lambda: outcome.setdefault("code", converse.main(s, conversation_id=CONV, seq=1)))
        thread.start()
        result_file = base.with_name(base.name + ".result")
        deadline = time.monotonic() + 20
        while not result_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        text = result_file.read_text()
        result_file.unlink()  # the call script takes it
        thread.join(15)
        self.assertFalse(thread.is_alive())
        return fake, text, outcome.get("code")

    def test_a_conversation_that_saves_details_and_routes(self):
        fields = {"caller_name": "Dana", "callback": "6175550111"}
        script = {
            "after_greeting": [tool_call(live_wire.SAVE, "s1", collect_id="message", fields={"caller_name": "Dana"}, caller_mood="neutral")],
            "on_tool": {
                live_wire.SAVE: [
                    [tool_call(live_wire.SAVE, "s2", collect_id="message", fields=fields, caller_mood="positive")],
                    [audio(0.1), TURN_COMPLETE, tool_call(live_wire.ROUTE, "r1", route_id="sales", caller_mood="positive")],
                ],
            },
        }
        fake, text, code = self.run_helper(script)
        self.assertEqual(code, 0)
        self.assertIn('result = "route", route = "sales"', text)
        self.assertIn('collections = {{collect_id = "message", fields = {caller_name = "Dana", callback = "6175550111"}}}', text)
        self.assertIn('mood = "positive"', text)
        connect = fake.events("connect")[0]
        self.assertTrue(connect["authorised"])
        self.assertIn("BidiGenerateContent", connect["path"])
        setup = fake.events("setup")[0]["setup"]
        self.assertEqual(setup["model"], "projects/sandbox-project-1/locations/us-east1/publishers/google/models/gemini-live-2.5-flash-native-audio")
        self.assertEqual([d["name"] for d in setup["tools"][0]["functionDeclarations"]], [live_wire.ROUTE, live_wire.SAVE, live_wire.END])
        self.assertNotIn(SECRET_NUMBER, json.dumps(setup))
        responses = [(e["name"], e["response"]) for e in fake.events("tool_response")]
        self.assertIn("callback is required", responses[0][1]["error"])
        self.assertEqual(responses[1:], [(live_wire.SAVE, {"result": "saved"}), (live_wire.ROUTE, {"result": "ok"})])
        self.assertEqual(fake.events("client_text")[0]["text"], "The caller is on the line now. Greet them.")
        self.assertEqual(sorted(os.listdir(self.dir)), ["token"])  # nothing left in the directory

    def test_end_conversation(self):
        script = {"after_greeting": [tool_call(live_wire.END, "e1", reason="caller_asked", caller_mood="neutral")]}
        _, text, _ = self.run_helper(script)
        self.assertIn('result = "end", route = nil, end_reason = "caller_asked"', text)
        self.assertIn('speaker = "bot", text = "Hello, how can I help?"', text)

    def test_a_refused_setup_and_a_refused_upgrade(self):
        _, text, _ = self.run_helper({"mode": "reject_setup"})
        self.assertIn('result = "error"', text)
        self.assertIn('reason = "setup_rejected"', text)
        _, text, _ = self.run_helper({"mode": "reject_http"})
        self.assertIn('reason = "connect_failed"', text)

    def test_a_refused_plan_never_connects(self):
        doc = plan_doc(plan_version=2)
        fake, text, code = self.run_helper({}, envelope(doc))
        self.assertEqual(code, 1)
        self.assertIn('reason = "plan_refused_unknown_plan_version"', text)
        self.assertEqual(fake.events("connect"), [])

    def test_a_missing_token_fails_closed(self):
        self.token_source = "file:///nowhere/token"
        fake, text, _ = self.run_helper({})
        self.assertIn('reason = "token_failed"', text)
        self.assertEqual(fake.events("connect"), [])

    def test_go_away_renews_the_connection_with_the_handle(self):
        script = {
            "go_away_after_s": 0.3,
            "go_away_left_s": 30,
            "on_tool": {},
        }
        fake = fake_live.FakeLive(TOKEN, script)
        self.addCleanup(fake.close)
        s = settings(self.tmp.name, BAB_ENDPOINT=fake.url, BAB_TOKEN_SOURCE=self.token_source)
        base = self.dir / f"{CONV}.1"
        base.with_name(base.name + ".plan").write_text(json.dumps(envelope()))
        thread = threading.Thread(target=converse.main, args=(s,), kwargs={"conversation_id": CONV, "seq": 1})
        thread.start()
        deadline = time.monotonic() + 15
        while len(fake.events("setup")) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        setups = fake.events("setup")
        self.assertEqual(len(setups), 2)
        self.assertEqual(setups[1]["setup"]["sessionResumption"], {"handle": "handle-1"})
        base.with_name(base.name + ".cancel").write_text("1\n")  # the call script hangs up
        thread.join(15)
        self.assertFalse(thread.is_alive())

    def test_the_operators_probe(self):
        from bab.main import probe

        for script, expected in (({}, "setup: ACCEPTED"), ({"mode": "reject_setup"}, "setup: REFUSED (closed 1008)"),
                                 ({"mode": "reject_http"}, "connect: FAILED")):
            fake = fake_live.FakeLive(TOKEN, script)
            self.addCleanup(fake.close)
            s = settings(self.tmp.name, BAB_ENDPOINT=fake.url, BAB_TOKEN_SOURCE=self.token_source)
            line = probe(s)
            self.assertIn(expected, line)
            self.assertNotIn(TOKEN, line)
        s = settings(self.tmp.name, BAB_TOKEN_SOURCE="file:///nowhere/token")
        self.assertEqual(probe(s), "token: FAILED (FileNotFoundError)")

    def test_bad_arguments_touch_nothing(self):
        s = settings(self.tmp.name, BAB_TOKEN_SOURCE=self.token_source)
        for conv, seq in (("x; rm -rf /", 1), (CONV, 0), (CONV, 100), (CONV.upper(), 1)):
            self.assertEqual(converse.main(s, conversation_id=conv, seq=seq), 2)
        self.assertEqual(sorted(os.listdir(self.dir)), ["token"])


@unittest.skipUnless(
    hasattr(socket, "SOCK_SEQPACKET") and hasattr(socket, "AF_UNIX") and os.uname().sysname == "Linux",
    "AF_UNIX SOCK_SEQPACKET (Linux only)",
)
class RealLegTest(unittest.TestCase):
    """The real Leg against a client speaking mod_bab_audio's protocol (Linux only)."""

    def test_messages_both_ways(self):
        import queue

        with tempfile.TemporaryDirectory() as tmp:
            events = queue.Queue()
            path = Path(tmp) / "c.1.sock"
            leg = converse.Leg(path, events)
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
            client = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            client.connect(str(path))
            self.assertEqual(events.get(timeout=2), ("leg_connected",))
            client.send(b"a" + b"\x00\x01" * 320)
            self.assertEqual(events.get(timeout=2), ("leg", b"a" + b"\x00\x01" * 320))
            leg.audio(b"\x01\x02" * 20000)
            self.assertEqual([len(client.recv(40000)) for _ in range(2)], [32001, 8001])
            leg.clear()
            self.assertEqual(client.recv(10), b"C")
            client.close()
            self.assertEqual(events.get(timeout=2), ("leg_closed",))
            leg.close()


if __name__ == "__main__":
    unittest.main()
