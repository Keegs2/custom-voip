"""The starting points a new flow can be made from (contract F3).

Each is a real graph. Where a value only the customer has is needed (the
number to forward to), it is left empty, and validation says so on that block.
"""
from __future__ import annotations

import copy
from typing import Optional


def _node(node_id: str, kind: str, x: int, y: int, label: Optional[str] = None,
          **config) -> dict:
    node = {"id": node_id, "type": kind, "x": x, "y": y, "config": config}
    if label:
        node["label"] = label
    return node


def _edge(source: str, handle: str, target: str) -> dict:
    return {"source": source, "handle": handle, "target": target}


_VIEWPORT = {"x": 0, "y": 0, "zoom": 1}
_START = _node("start", "start", 80, 200)

_TEMPLATES: dict[str, dict] = {
    "blank": {
        "name": "Blank",
        "description": "Start from nothing and add your own blocks.",
        "graph": {"schema": 1, "nodes": [_START], "edges": [], "viewport": _VIEWPORT},
    },
    "greeting_menu": {
        "name": "Greeting and menu",
        "description": "Greet the caller, then let them press 1 to reach someone "
                       "or 2 to leave a message.",
        "graph": {
            "schema": 1,
            "nodes": [
                _START,
                _node("greeting", "say", 320, 200, "Greeting",
                      text="Thanks for calling.", voice="default"),
                _node("menu", "menu", 560, 200, "Menu",
                      prompt="To speak with someone, press 1. To leave a message, press 2.",
                      voice="default", timeout=5, repeat=2),
                _node("forward", "forward", 820, 100, "Forward the call",
                      numbers=[], ring="all", timeout=25, caller_id=None, record=False,
                      announce_recording=True),
                _node("message", "message", 820, 320, "Take a message",
                      prompt="Please leave a message after the tone.", voice="default",
                      max_seconds=120),
                _node("goodbye", "say", 1080, 320, "Goodbye",
                      text="Thank you. Goodbye.", voice="default"),
                _node("end", "hangup", 1320, 320),
            ],
            "edges": [
                _edge("start", "next", "greeting"),
                _edge("greeting", "next", "menu"),
                _edge("menu", "1", "forward"),
                _edge("menu", "2", "message"),
                _edge("forward", "unanswered", "message"),
                _edge("message", "next", "goodbye"),
                _edge("goodbye", "next", "end"),
            ],
            "viewport": _VIEWPORT,
        },
    },
    "forward": {
        "name": "Forward calls",
        "description": "Ring one or more phones. If nobody answers, take a message.",
        "graph": {
            "schema": 1,
            "nodes": [
                _START,
                _node("forward", "forward", 320, 200, "Forward the call",
                      numbers=[], ring="all", timeout=25, caller_id=None, record=False,
                      announce_recording=True),
                _node("message", "message", 580, 200, "Take a message",
                      prompt="Sorry, nobody can take your call right now. "
                             "Please leave a message after the tone.",
                      voice="default", max_seconds=120),
                _node("end", "hangup", 840, 200),
            ],
            "edges": [
                _edge("start", "next", "forward"),
                _edge("forward", "unanswered", "message"),
                _edge("message", "next", "end"),
            ],
            "viewport": _VIEWPORT,
        },
    },
    "take_message": {
        "name": "Take a message",
        "description": "Play a greeting and record what the caller says.",
        "graph": {
            "schema": 1,
            "nodes": [
                _START,
                _node("message", "message", 320, 200, "Take a message",
                      prompt="Thanks for calling. Please leave a message after the tone.",
                      voice="default", max_seconds=120),
                _node("goodbye", "say", 580, 200, "Goodbye",
                      text="Thank you. Goodbye.", voice="default"),
                _node("end", "hangup", 840, 200),
            ],
            "edges": [
                _edge("start", "next", "message"),
                _edge("message", "next", "goodbye"),
                _edge("goodbye", "next", "end"),
            ],
            "viewport": _VIEWPORT,
        },
    },
}

KEYS = tuple(_TEMPLATES)
DEFAULT = "blank"


def listing() -> list[dict]:
    return [{"key": key, "name": t["name"], "description": t["description"]}
            for key, t in _TEMPLATES.items()]


def graph_of(key: str) -> dict:
    """A fresh copy of a template's graph. KeyError for an unknown key."""
    return copy.deepcopy(_TEMPLATES[key]["graph"])
