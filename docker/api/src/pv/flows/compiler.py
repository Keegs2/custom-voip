"""Graph -> plan (contract F1.3). Pure, and the only writer of a plan.

A plan is what a call runs: the blocks a call can reach, with their settings
normalised and their wiring resolved to block ids. It holds nothing the
builder needs (positions, labels) and nothing the engine reads directly: the
renderer turns it into instruction documents.

``COMPILER_VERSION`` changes whenever the same graph would compile to another
plan; a published version records the one that made it.
"""
from __future__ import annotations

import hashlib
from typing import Optional

import orjson

from pv.flows import graph as g

PLAN_FORMAT = 1
COMPILER_VERSION = 1


def compile_plan(result: g.Result) -> Optional[dict]:
    """The plan of a validated graph, or None while it has an error."""
    if not result.ok:
        return None
    wiring = result.wiring
    nodes: dict[str, dict] = {}
    for node_id in result.reachable:
        if node_id == g.START_ID:
            continue
        clean = result.nodes[node_id]
        kind, config, wires = clean["type"], clean["config"], wiring.get(node_id, {})
        node: dict = {"type": kind, **config}
        if kind in ("say", "play", "pause", "message"):
            node["next"] = wires.get("next")
        elif kind == "menu":
            node["keys"] = {k: wires[k] for k in g.MENU_KEYS if k in wires}
            node["timeout_to"] = wires.get("timeout")
            node["invalid_to"] = wires.get("invalid")
        elif kind == "hours":
            node["open"], node["closed"] = wires.get("open"), wires.get("closed")
        elif kind == "caller":
            node["match"], node["other"] = wires.get("match"), wires.get("other")
        elif kind == "forward":
            node["unanswered"] = wires.get("unanswered")
        nodes[node_id] = node
    return {
        "plan": PLAN_FORMAT,
        "compiler_version": COMPILER_VERSION,
        "entry": wiring.get(g.START_ID, {}).get("next"),
        "nodes": nodes,
    }


def content_hash(plan: dict) -> str:
    """Identifies what a call would do: two graphs with the same hash behave
    the same (they may differ in layout and block names)."""
    return hashlib.sha256(orjson.dumps(plan, option=orjson.OPT_SORT_KEYS)).hexdigest()
