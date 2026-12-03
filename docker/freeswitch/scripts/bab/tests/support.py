"""Shared test fixtures: a plan as the API compiler writes it (contract B5), the call script's
envelope, and stand-ins for the audio leg and the service link (as in the reference's tests)."""

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path

from bab import config, converse, live_wire
from bab.plan import read_plan

SECRET_NUMBER = "+16175550123"
"""A route target. It must never appear in anything sent to the model."""


def plan_doc(**changes) -> dict:
    doc = {
        "plan_version": 1,
        "bot_id": 12,
        "version": 3,
        "customer_id": 1,
        "mold": "receptionist",
        "direction": "inbound",
        "language": "en-US",
        "voice": "Kore",
        "model": None,
        "temperature": None,
        "instructions": "You are the receptionist for Acme. Be brief.",
        "greeting": "Thanks for calling Acme, how can I help?",
        "confirm_before_routing": False,
        "allow_interrupt": True,
        "hand_off_phrases": ["representative", "Operator"],
        "routes": [
            {"id": "sales", "label": "Sales", "kind": "extension", "target": "101", "ring_seconds": 25},
            {"id": "front_desk", "label": "Front desk", "kind": "number", "target": SECRET_NUMBER, "ring_seconds": 20},
        ],
        "fallback_route": "front_desk",
        "collect": [
            {
                "id": "message",
                "label": "Take a message",
                "fields": [
                    {"id": "caller_name", "label": "Caller's name", "type": "text", "required": True, "choices": None},
                    {"id": "callback", "label": "Callback number", "type": "phone", "required": True, "choices": None},
                    {"id": "email", "label": "Email", "type": "email", "required": False, "choices": None},
                    {"id": "urgent", "label": "Urgent", "type": "yes_no", "required": False, "choices": None},
                    {"id": "topic", "label": "Topic", "type": "choice", "required": False, "choices": ["Billing", "Support"]},
                ],
            }
        ],
        "hours": None,
        "open_route": None,
        "on_call": None,
        "outbound": None,
    }
    doc.update(changes)
    return doc


def envelope(plan: dict | None = None, **changes) -> dict:
    env = {
        "envelope_version": 1,
        "conversation_id": "15286521-27ee-4aca-9b28-c45b049decf9",
        "segment": 1,
        "mode": "talk",
        "direction": "inbound",
        "test": False,
        "failed_route": None,
        "recap": [],
        "contact": None,
        "plan": copy.deepcopy(plan if plan is not None else plan_doc()),
    }
    env.update(changes)
    return env


def settings(tmp: str, **env) -> config.Settings:
    values = {
        "BAB_ENABLED": "true",
        "BAB_PROJECT": "sandbox-project-1",
        "BAB_DIR": tmp,
        "BAB_TOKEN_SOURCE": "file:///nowhere",
    }
    values.update(env)
    return config.settings(values)


class StubLeg:
    def __init__(self):
        self.sent = []

    def audio(self, pcm):
        self.sent.append(("audio", len(pcm)))

    def clear(self):
        self.sent.append(("clear",))

    def wake(self):
        self.sent.append(("wake",))

    def close(self):
        pass


class StubLink:
    def __init__(self, number=1):
        self.number, self.ready, self.sent, self.closed = number, True, [], False
        self.opened = self.last_rx = time.monotonic()

    def send(self, text):
        self.sent.append(json.loads(text))

    def close(self):
        self.closed = True


def event(kind, **fields):
    return live_wire.Event(kind, **fields)


class Clock:
    """The helper's `time`, which a test can move forward."""

    def __init__(self):
        self.ahead = 0.0

    def monotonic(self):
        return time.monotonic() + self.ahead

    def time(self):
        return time.time() + self.ahead

    def sleep(self, seconds):
        time.sleep(seconds)


class Driver(unittest.TestCase):
    """Drives one Conversation directly (no socket, no service), as the reference's tests do."""

    PLAN = staticmethod(plan_doc)
    ENVELOPE: dict = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        converse.time = self.clock
        self.addCleanup(lambda: setattr(converse, "time", time))
        self.settings = settings(self.tmp.name)
        plan = read_plan(envelope(self.PLAN(), **self.ENVELOPE), confirm_default=True)
        self.talk = converse.Conversation(self.settings, plan, Path(self.tmp.name) / "c.1")
        self.talk.leg, self.talk.active = StubLeg(), StubLink()
        self.talk.handle_event(("leg_connected",))

    def wait(self, seconds):
        self.clock.ahead += seconds

    def link(self, *events):
        self.talk.handle_event(("link", self.talk.active.number, list(events)))

    def leg(self, message):
        self.talk.handle_event(("leg", message))

    def call(self, name, call_id="c1", **args):
        """One function call from the model; returns the helper's answer (None when it sent none)."""
        before = len(self.talk.active.sent)
        self.link(event("tool_call", call_id=call_id, name=name, args=args))
        if len(self.talk.active.sent) == before:
            return None
        answer = self.talk.active.sent[-1]["toolResponse"]["functionResponses"][0]
        self.assertEqual((answer["id"], answer["name"]), (call_id, name))
        return answer["response"]

    def route(self, route_id, mood="neutral"):
        return self.call(live_wire.ROUTE, route_id=route_id, caller_mood=mood)

    def result_text(self):
        self.talk.leg_connected = False
        original = converse.leave_nothing
        converse.leave_nothing = lambda base, grace: None
        self.addCleanup(lambda: setattr(converse, "leave_nothing", original))
        self.talk.finish()
        return (Path(self.tmp.name) / "c.1.result").read_text()
