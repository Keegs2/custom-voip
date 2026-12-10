"""Programmable Voice flows: the pure parts (docs/PV_FLOWS_CONTRACT.md F2, F4,
F6).

The graph's shape limits and every validation code, the templates, golden
plans (the compiler) and golden documents (the renderer) for each block and
each template, the document signature, and the security fixes to the legacy
hosted flows. No database, no network.

Golden files live in ``tests/fixtures/pv_flows_golden/``; regenerate them with
``PV_FLOWS_UPDATE_GOLDEN=1`` and read the diff.

Run:  python3 -m pytest tests/test_pv_flows_unit.py -q
"""
import copy
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import pytest

import api_harness  # noqa: F401  (import path + test-only secrets)

GOLDEN = Path(__file__).parent / "fixtures" / "pv_flows_golden"
UPDATE = os.getenv("PV_FLOWS_UPDATE_GOLDEN") == "1"

OWNED = "+16175550100"
ACCOUNT = "AC" + "a" * 32
FLOW = "FL" + "b" * 32


def ctx(international=False):
    from pv.flows import graph as g
    return g.Context(owned_numbers=frozenset({OWNED}), international_enabled=international)


def node(node_id, kind, **config):
    return {"id": node_id, "type": kind, "x": 0, "y": 0, "config": config}


def edge(source, handle, target):
    return {"source": source, "handle": handle, "target": target}


def graph(nodes, edges):
    return {"schema": 1, "nodes": [node("start", "start")] + list(nodes), "edges": list(edges),
            "viewport": {"x": 0, "y": 0, "zoom": 1}}


def simple(kind, **config):
    """start -> one block -> hang up."""
    handle = {"menu": "1", "hours": "open", "caller": "match", "forward": "unanswered"}.get(kind, "next")
    if kind in ("handoff", "hangup"):
        return graph([node("n1", kind, **config)], [edge("start", "next", "n1")])
    return graph([node("n1", kind, **config), node("end", "hangup")],
                 [edge("start", "next", "n1"), edge("n1", handle, "end")])


def hello():
    return simple("say", text="Hello.")


def codes(g_, context=None):
    from pv.flows import graph as g
    return [(i["node_id"], i["field"], i["code"], i["level"])
            for i in g.validate(g_, context or ctx()).issues]


def only(g_, context=None):
    found = codes(g_, context)
    assert len(found) == 1, found
    return found[0]


EVERYTHING = graph(
    [
        node("h", "hours", tz="America/New_York",
             windows=[{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "17:00"},
                      {"days": ["sat"], "start": "10:00", "end": "24:00"}]),
        node("c", "caller", numbers=["+16175550142", "+1212"]),
        node("p", "play", url="https://cdn.example.com/vip.mp3"),
        node("z", "pause", seconds=2),
        node("menu", "menu", prompt="Press 1 for sales, 2 to leave a message & more.",
             voice="female", timeout=6, repeat=2),
        node("inv", "say", text="Sorry, that isn't a choice.", voice="male"),
        node("f", "forward", numbers=["+16175550111", "+16175550112"], ring="all", timeout=20,
             caller_id="6175550100", record=True, announce_recording=True),
        node("x", "handoff", url="https://app.example.com/voice?step=2&from=flow", method="POST"),
        node("closed", "say", text='We\'re closed. "Leave" a message.'),
        node("m", "message", prompt="After the tone.", voice="default", max_seconds=90),
        node("end", "hangup"),
        node("stray", "pause", seconds=1),
    ],
    [
        edge("start", "next", "h"),
        edge("h", "open", "c"), edge("h", "closed", "closed"),
        edge("c", "match", "p"), edge("c", "other", "menu"),
        edge("p", "next", "z"), edge("z", "next", "menu"),
        edge("menu", "1", "f"), edge("menu", "2", "m"), edge("menu", "9", "x"),
        edge("menu", "invalid", "inv"), edge("inv", "next", "menu"),
        edge("f", "unanswered", "m"),
        edge("closed", "next", "m"), edge("m", "next", "end"),
    ],
)


# ---------------------------------------------------------------------------
# F2 — shape, limits and every validation code
# ---------------------------------------------------------------------------

def test_a_complete_flow_has_only_the_warning_for_its_unused_block():
    assert codes(EVERYTHING) == [("stray", None, "unreachable", "warning")]


@pytest.mark.parametrize("bad", [
    None, [], "x", 7,
    {"nodes": [], "edges": []},                              # no schema
    {"schema": 2, "nodes": [], "edges": []},
    {"schema": True, "nodes": [], "edges": []},
    {"schema": 1, "nodes": {}, "edges": []},
    {"schema": 1, "nodes": [], "edges": {}},
    {"schema": 1, "nodes": ["x"], "edges": []},
    {"schema": 1, "nodes": [{"id": "has space", "type": "say"}], "edges": []},
    {"schema": 1, "nodes": [{"id": "a" * 33, "type": "say"}], "edges": []},
    {"schema": 1, "nodes": [{"id": 5, "type": "say"}], "edges": []},
    {"schema": 1, "nodes": [node("start", "start"), node("start", "start")], "edges": []},
    {"schema": 1, "nodes": [node("begin", "start")], "edges": []},      # start has another id
    {"schema": 1, "nodes": [node("start", "say", text="x")], "edges": []},
    {"schema": 1, "nodes": [node("start", "start"), {"id": "a", "type": "say", "config": []}],
     "edges": []},
    {"schema": 1, "nodes": [node("start", "start"), {"id": "a", "type": "hangup", "x": "left"}],
     "edges": []},
    {"schema": 1, "nodes": [node("start", "start"), {"id": "a", "type": "hangup", "label": 3}],
     "edges": []},
    {"schema": 1, "nodes": [node("start", "start")], "edges": ["x"]},
    {"schema": 1, "nodes": [node("start", "start")], "edges": [{"source": "start", "handle": 1,
                                                                "target": "start"}]},
    {"schema": 1, "nodes": [node("start", "start")], "edges": [], "viewport": {"x": "0"}},
])
def test_a_graph_that_cannot_be_read_is_bad_shape_and_refuses_the_save(bad):
    from pv.flows import graph as g
    result = g.validate(bad, ctx())
    assert "bad_shape" in {i["code"] for i in result.issues}, result.issues
    assert result.refuses_save and not result.ok


@pytest.mark.parametrize("config", [
    {"text": 5}, {"text": ["x"]}, {"text": "x", "voice": 1},
])
def test_a_setting_of_the_wrong_type_is_bad_shape(config):
    assert ("n1", next(k for k in config if not isinstance(config[k], str)), "bad_shape",
            "error") in codes(simple("say", **config))


def test_wrong_types_in_every_block_are_bad_shape():
    for kind, config, field in (
        ("pause", {"seconds": "3"}, "seconds"), ("pause", {"seconds": True}, "seconds"),
        ("play", {"url": 1}, "url"),
        ("menu", {"prompt": "x", "timeout": "5"}, "timeout"),
        ("hours", {"tz": 5, "windows": [{"days": ["mon"], "start": "09:00", "end": "10:00"}]}, "tz"),
        ("hours", {"tz": "UTC", "windows": "always"}, "windows"),
        ("hours", {"tz": "UTC", "windows": ["x"]}, "windows"),
        ("caller", {"numbers": "+1617"}, "numbers"), ("caller", {"numbers": [1617]}, "numbers"),
        ("forward", {"numbers": [16175550111]}, "numbers"),
        ("forward", {"numbers": ["+16175550111"], "record": "yes"}, "record"),
        ("forward", {"numbers": ["+16175550111"], "caller_id": 5}, "caller_id"),
        ("message", {"prompt": None, "max_seconds": [1]}, "max_seconds"),
        ("handoff", {"url": {}}, "url"),
    ):
        assert ("n1", field, "bad_shape", "error") in codes(simple(kind, **config)), (kind, config)


def test_too_large():
    from pv.flows import graph as g
    many = graph([node(f"n{i}", "hangup") for i in range(100)], [])          # 101 with the start
    assert only(many)[2] == "too_large"
    assert g.validate(graph([node(f"n{i}", "hangup") for i in range(99)], [])).refuses_save is False
    heavy = simple("say", text="x")
    heavy["nodes"][1]["note"] = "y" * (200 * 1024)
    assert only(heavy)[2] == "too_large"
    wired = graph([node("a", "hangup")], [edge("start", "next", "a")] * 1501)
    assert only(wired)[2] == "too_large"
    assert g.validate(many).refuses_save


def test_unknown_type_refuses_the_save():
    from pv.flows import graph as g
    for kind in ("conference", "Say", "", None, 5):
        result = g.validate(graph([{"id": "a", "type": kind, "config": {}}], []), ctx())
        assert ("a", None, "unknown_type", "error") in [
            (i["node_id"], i["field"], i["code"], i["level"]) for i in result.issues], kind
        assert result.refuses_save


@pytest.mark.parametrize("ch", list("${}\\`|[]<>") + ["\n", "\r", "\t", "\x00", "\x7f", "\x85"])
def test_forbidden_characters_in_every_customer_string(ch):
    from pv.flows import graph as g
    for g_, where in (
        (simple("say", text=f"a{ch}b"), ("n1", "text")),
        (simple("say", text="ok", voice=f"fe{ch}male"), ("n1", "voice")),
        (simple("menu", prompt=f"a{ch}b"), ("n1", "prompt")),
        (simple("message", prompt=f"a{ch}b"), ("n1", "prompt")),
        (simple("play", url=f"https://a.example.com/{ch}"), ("n1", "url")),
        (simple("handoff", url=f"https://a.example.com/{ch}"), ("n1", "url")),
        (simple("hours", tz=f"UTC{ch}", windows=[{"days": ["mon"], "start": "09:00",
                                                  "end": "10:00"}]), ("n1", "tz")),
        (simple("caller", numbers=[f"+1617{ch}"]), ("n1", "numbers")),
        (simple("forward", numbers=[f"+16175550111{ch}"]), ("n1", "numbers")),
        (simple("say", text="ok", extra=f"a{ch}b"), ("n1", "extra")),          # a key we do not know
        (simple("say", text="ok", extra={"deep": [f"a{ch}b"]}), ("n1", "extra")),
    ):
        result = g.validate(g_, ctx())
        found = [(i["node_id"], i["field"]) for i in result.issues if i["code"] == "forbidden_characters"]
        assert found == [where], (where, result.issues)
        assert result.refuses_save
    labelled = hello()
    labelled["nodes"][1]["label"] = f"My{ch}block"
    assert ("n1", "label", "forbidden_characters", "error") in codes(labelled)
    assert g.validate(labelled).refuses_save


def test_ordinary_punctuation_is_allowed():
    text = "Hi! It's 5 o'clock, \"closed\" & back at 9:00 (50% sure) — café #1 + 2 = 3?"
    assert codes(simple("say", text=text)) == []


def test_bad_edges():
    base = [node("a", "say", text="x"), node("m", "menu", prompt="x"), node("end", "hangup")]
    ok = [edge("start", "next", "a"), edge("a", "next", "m"), edge("m", "1", "end")]
    assert codes(graph(base, ok)) == []
    for extra, where in (
        (edge("ghost", "next", "a"), (None, None)),                 # from a block that is not there
        (edge("a", "next", "ghost"), ("a", "next")),                # two ways the same, see below
        (edge("m", "5", "ghost"), ("m", "5")),                      # to a block that is not there
        (edge("m", "next", "end"), ("m", "next")),                  # a handle the block does not have
        (edge("m", "A", "end"), ("m", "A")),
        (edge("end", "next", "a"), ("end", "next")),                # hang up has no way out
        (edge("m", "2", "start"), ("m", "2")),                      # nothing leads back to the start
        (edge("m", "1", "a"), ("m", "1")),                          # two edges on one (source, handle)
    ):
        found = codes(graph(base, ok + [extra]))
        assert (where[0], where[1], "bad_edge", "error") in found, (extra, found)
    from pv.flows import graph as g
    assert not g.validate(graph(base, ok + [edge("m", "5", "ghost")])).refuses_save


def test_missing_start_and_nothing_after_start():
    from pv.flows import graph as g
    assert codes({"schema": 1, "nodes": [], "edges": []}) == [(None, None, "missing_start", "error")]
    assert codes({"schema": 1, "nodes": [node("a", "hangup")], "edges": []}) == [
        (None, None, "missing_start", "error")]
    assert codes(graph([], [])) == [("start", None, "nothing_after_start", "error")]
    for g_ in ({"schema": 1, "nodes": [], "edges": []}, graph([], [])):
        result = g.validate(g_)
        assert not result.refuses_save and not result.ok


def test_required_values():
    for kind, config, field in (
        ("say", {}, "text"), ("say", {"text": ""}, "text"), ("say", {"text": "   "}, "text"),
        ("play", {}, "url"), ("pause", {}, "seconds"), ("menu", {}, "prompt"),
        ("hours", {"windows": [{"days": ["mon"], "start": "09:00", "end": "10:00"}]}, "tz"),
        ("hours", {"tz": "UTC"}, "windows"), ("hours", {"tz": "UTC", "windows": []}, "windows"),
        ("hours", {"tz": "UTC", "windows": [{"days": [], "start": "09:00", "end": "10:00"}]},
         "windows"),
        ("caller", {}, "numbers"), ("caller", {"numbers": []}, "numbers"),
        ("forward", {}, "numbers"), ("forward", {"numbers": []}, "numbers"),
        ("handoff", {}, "url"),
    ):
        assert only(simple(kind, **config)) == ("n1", field, "required", "error"), (kind, config)
    assert codes(simple("message")) == []                       # a message needs nothing
    assert codes(simple("message", prompt="")) == []


def test_too_long():
    for kind, config, field in (
        ("say", {"text": "x" * 1001}, "text"), ("menu", {"prompt": "x" * 1001}, "prompt"),
        ("message", {"prompt": "x" * 1001}, "prompt"),
        ("play", {"url": "https://a.example.com/" + "x" * 2000}, "url"),
        ("handoff", {"url": "https://a.example.com/" + "x" * 2000}, "url"),
        ("caller", {"numbers": [f"+1617555{i:04d}" for i in range(51)]}, "numbers"),
        ("forward", {"numbers": [f"+1617555{i:04d}" for i in range(11)]}, "numbers"),
        ("hours", {"tz": "UTC", "windows": [{"days": ["mon"], "start": "09:00", "end": "10:00"}] * 15},
         "windows"),
    ):
        assert ("n1", field, "too_long", "error") in codes(simple(kind, **config)), kind
    assert codes(simple("say", text="x" * 1000)) == []
    labelled = hello()
    labelled["nodes"][1]["label"] = "x" * 61
    assert only(labelled) == ("n1", "label", "too_long", "error")
    labelled["nodes"][1]["label"] = "x" * 60
    assert codes(labelled) == []


def test_numbers_out_of_range_and_unknown_choices():
    for kind, config, field in (
        ("pause", {"seconds": 0}, "seconds"), ("pause", {"seconds": 31}, "seconds"),
        ("pause", {"seconds": 2.5}, "seconds"),
        ("menu", {"prompt": "x", "timeout": 1}, "timeout"), ("menu", {"prompt": "x", "timeout": 31}, "timeout"),
        ("menu", {"prompt": "x", "repeat": -1}, "repeat"), ("menu", {"prompt": "x", "repeat": 6}, "repeat"),
        ("forward", {"numbers": ["+16175550111"], "timeout": 4}, "timeout"),
        ("forward", {"numbers": ["+16175550111"], "timeout": 121}, "timeout"),
        ("message", {"max_seconds": 4}, "max_seconds"), ("message", {"max_seconds": 601}, "max_seconds"),
    ):
        assert only(simple(kind, **config)) == ("n1", field, "out_of_range", "error"), (kind, config)
    for kind, config, field in (
        ("say", {"text": "x", "voice": "robot"}, "voice"),
        ("forward", {"numbers": ["+16175550111"], "ring": "randomly"}, "ring"),
        ("handoff", {"url": "https://a.example.com/x", "method": "DELETE"}, "method"),
    ):
        assert only(simple(kind, **config)) == ("n1", field, "invalid_value", "error"), (kind, config)
    for config in ({"seconds": 1}, {"seconds": 30}, {"seconds": 3.0}):
        assert codes(simple("pause", **config)) == []


def test_invalid_number():
    for kind, config, field in (
        ("forward", {"numbers": ["6175550111"]}, "numbers"),            # no +
        ("forward", {"numbers": ["+16175"]}, "numbers"),
        ("forward", {"numbers": ["+0123456789"]}, "numbers"),
        ("forward", {"numbers": ["sip:bob@example.com"]}, "numbers"),
        ("forward", {"numbers": ["+1 617 555 0111"]}, "numbers"),
        ("forward", {"numbers": ["+16175550111"], "caller_id": "anonymous"}, "caller_id"),
        ("caller", {"numbers": ["1617"]}, "numbers"), ("caller", {"numbers": ["+1"]}, "numbers"),
        ("caller", {"numbers": ["+1617*"]}, "numbers"), ("caller", {"numbers": ["+" + "1" * 16]}, "numbers"),
    ):
        assert only(simple(kind, **config)) == ("n1", field, "invalid_number", "error"), (kind, config)
    assert codes(simple("caller", numbers=["+16175550142", "+1617", "+44"])) == []


@pytest.mark.parametrize("number", ["911", "+911", "1911", "+1911", "933", "988", "+1988", "411",
                                    "+1611", "811"])
def test_emergency_and_service_numbers_are_never_accepted(number):
    assert only(simple("forward", numbers=[number])) == (
        "n1", "numbers", "emergency_not_supported", "error")
    assert only(simple("forward", numbers=[number]), ctx(international=True))[2] == "emergency_not_supported"
    assert only(simple("forward", numbers=["+16175550111", number]))[2] == "emergency_not_supported"


def test_destination_not_allowed_follows_the_customers_international_flag():
    for number in ("+19005550111", "+16179765550", "+14115550100"):          # premium, service
        for flag in (False, True):
            assert only(simple("forward", numbers=[number]), ctx(flag)) == (
                "n1", "numbers", "destination_not_allowed", "error"), number
    for number in ("+442071234567", "+18765550100"):                          # abroad
        assert only(simple("forward", numbers=[number]))[2] == "destination_not_allowed"
        assert codes(simple("forward", numbers=[number]), ctx(international=True)) == []
    assert codes(simple("forward", numbers=["+16175550111"])) == []


def test_number_not_owned():
    assert only(simple("forward", numbers=["+16175550111"], caller_id="+16175550999")) == (
        "n1", "caller_id", "number_not_owned", "error")
    for mine in (OWNED, "6175550100", "16175550100", None):
        assert codes(simple("forward", numbers=["+16175550111"], caller_id=mine)) == []


def test_invalid_url():
    for kind in ("play", "handoff"):
        for url in ("http://cdn.example.com/a.mp3", "ftp://cdn.example.com/a", "/ivr/webhook/3",
                    "cdn.example.com/a.mp3", "https://127.0.0.1/a", "https://10.0.0.8/a",
                    "https://localhost/a", "https://printer.local/a", "https://169.254.169.254/latest",
                    "http://127.0.0.1:8088/v2/hello", "https://user:pw@cdn.example.com/a",
                    "https://cdn.example.com/a b", "https://cdn.example.com/a,b",
                    "http://api:8000/ivr/webhook/1", "https://127.0.0.1:8088/x"):
            found = codes(simple(kind, url=url))
            assert ("n1", "url", "invalid_url", "error") in found, (kind, url, found)
        assert codes(simple(kind, url="https://cdn.example.com/a.mp3?v=2&x=1")) == []


def test_the_platforms_own_address_is_never_a_customer_url(monkeypatch):
    monkeypatch.setenv("FS_API_BASE_URL", "https://voice-api.example.net")
    for url in ("https://voice-api.example.net/v2/hello", "https://VOICE-API.example.net/x",
                "https://voice-api.example.net:443/x", "https://voice-api.example.net"):
        assert only(simple("handoff", url=url)) == ("n1", "url", "invalid_url", "error"), url


def test_invalid_time_and_time_zone():
    def hours(**over):
        window = {"days": ["mon"], "start": "09:00", "end": "17:00", **over}
        return simple("hours", tz="America/New_York", windows=[window])
    assert codes(hours()) == []
    assert codes(hours(end="24:00")) == []
    for over in ({"start": "9:00"}, {"start": "09:60"}, {"start": "24:00"}, {"end": "25:00"},
                 {"start": "17:00", "end": "09:00"}, {"start": "09:00", "end": "09:00"},
                 {"start": None}, {"end": 1700}, {"days": ["monday"]}, {"days": ["mon", 2]}):
        assert only(hours(**over)) == ("n1", "windows", "invalid_time", "error"), over
    window = [{"days": ["mon"], "start": "09:00", "end": "17:00"}]
    for tz in ("Mars/Olympus", "EST5", "America/New York", "../etc/passwd", "x" * 65):
        assert only(simple("hours", tz=tz, windows=window)) == (
            "n1", "tz", "invalid_time_zone", "error"), tz
    for tz in ("UTC", "Europe/London", "America/Los_Angeles"):
        assert codes(simple("hours", tz=tz, windows=window)) == []


def test_loop_without_wait():
    loop = graph([node("a", "say", text="x"), node("b", "pause", seconds=1)],
                 [edge("start", "next", "a"), edge("a", "next", "b"), edge("b", "next", "a")])
    found = codes(loop)
    assert len(found) == 1 and found[0][2:] == ("loop_without_wait", "error") and found[0][0] in "ab"
    # hours and caller decide without waiting: a loop through them alone is one too
    spin = graph([node("h", "hours", tz="UTC", windows=[{"days": ["mon"], "start": "09:00", "end": "10:00"}]),
                  node("c", "caller", numbers=["+1617"])],
                 [edge("start", "next", "h"), edge("h", "open", "c"), edge("h", "closed", "c"),
                  edge("c", "other", "h")])
    assert [c[2] for c in codes(spin)] == ["loop_without_wait"]
    itself = graph([node("a", "say", text="x")], [edge("start", "next", "a"), edge("a", "next", "a")])
    assert [c[2] for c in codes(itself)] == ["loop_without_wait"]
    # a loop that waits for the caller is what a menu is for
    for kind, config, handle in (("menu", {"prompt": "x"}, "invalid"),
                                 ("forward", {"numbers": ["+16175550111"]}, "unanswered"),
                                 ("message", {}, "next")):
        fine = graph([node("a", "say", text="x"), node("w", kind, **config)],
                     [edge("start", "next", "a"), edge("a", "next", "w"), edge("w", handle, "a")])
        assert codes(fine) == [], kind
    # an unreachable loop is unused, not an error
    away = graph([node("end", "hangup"), node("a", "say", text="x")],
                 [edge("start", "next", "end"), edge("a", "next", "a")])
    assert codes(away) == [("a", None, "unreachable", "warning")]


def test_unreachable_is_a_warning_and_does_not_block_publishing():
    from pv.flows import compiler, graph as g
    g_ = graph([node("end", "hangup"), node("lost", "say", text="x")], [edge("start", "next", "end")])
    result = g.validate(g_)
    assert codes(g_) == [("lost", None, "unreachable", "warning")]
    assert result.ok and "lost" not in compiler.compile_plan(result)["nodes"]


def test_only_four_codes_refuse_a_save():
    from pv.flows import graph as g
    assert g.SAVE_BLOCKING_CODES == {"bad_shape", "too_large", "unknown_type", "forbidden_characters"}
    draft = graph([node("f", "forward", numbers=["911"], caller_id="+16175550999", timeout=500),
                   node("p", "play", url="http://x.example.com/a"), node("s", "say"),
                   node("h", "hours", tz="Nowhere/Zone", windows=[{"days": ["mon"], "start": "5", "end": "4"}]),
                   node("a", "pause", seconds=1)],
                  [edge("start", "next", "f"), edge("f", "unanswered", "ghost"),
                   edge("a", "next", "a")])
    result = g.validate(draft, ctx())
    seen = {i["code"] for i in result.issues}
    assert {"emergency_not_supported", "number_not_owned", "out_of_range", "invalid_url", "required",
            "invalid_time_zone", "invalid_time", "bad_edge", "unreachable"} <= seen
    assert not result.refuses_save and not result.ok
    assert compiler_plan(draft) is None


def compiler_plan(g_, context=None):
    from pv.flows import compiler, graph as g
    return compiler.compile_plan(g.validate(g_, context or ctx()))


def test_issue_shape():
    from pv.flows import graph as g
    for i in g.validate(simple("forward", numbers=["911"]), ctx()).issues + g.validate(None).issues:
        assert set(i) == {"node_id", "field", "code", "level", "message"}
        assert i["level"] in ("error", "warning") and i["message"]
        # nothing a customer must not read
        assert not re.search(r"carrier|bandwidth|sinch|freeswitch|kamailio|sbc|twiml|node\b",
                             i["message"], re.I)


def test_validation_never_raises_on_hostile_input():
    from pv.flows import graph as g
    deep = "x"
    for _ in range(40):
        deep = {"a": [deep]}
    for bad in ({"schema": 1, "nodes": [{"id": "a", "type": "say", "config": {"text": deep}}], "edges": []},
                {"schema": 1, "nodes": [{"id": "a", "type": "hours", "config": {"tz": "\ud800"}}], "edges": []},
                {"schema": 1, "nodes": [{"id": "a", "type": "forward",
                                         "config": {"numbers": [None, {}, [], 1.5]}}], "edges": []},
                {"schema": 1, "nodes": [None, 1, [], {}], "edges": [None, 1, [], {}]},
                {"schema": 1.0, "nodes": [], "edges": [], "viewport": []}):
        g.validate(bad, ctx())


def test_name_rule():
    from pv.flows import graph as g
    assert g.check_name("  Main line ") == "Main line"
    assert g.check_name("x" * 100) == "x" * 100
    for bad in ("", "   ", "x" * 101, None, 5, "a{b}", "a\nb", "a<b>"):
        with pytest.raises(ValueError):
            g.check_name(bad)


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def test_templates_are_real_graphs_that_ask_only_for_what_the_customer_must_give():
    from pv.flows import templates
    assert templates.KEYS == ("blank", "greeting_menu", "forward", "take_message")
    assert [set(t) for t in templates.listing()] == [{"key", "name", "description"}] * 4
    assert codes(templates.graph_of("blank"), ctx()) == [("start", None, "nothing_after_start", "error")]
    assert codes(templates.graph_of("take_message")) == []
    for key in ("greeting_menu", "forward"):
        assert codes(templates.graph_of(key)) == [("forward", "numbers", "required", "error")], key
        filled = templates.graph_of(key)
        next(n for n in filled["nodes"] if n["id"] == "forward")["config"]["numbers"] = ["+16175550111"]
        assert codes(filled) == [], key
    # a copy each time: editing one flow never changes the template
    templates.graph_of("forward")["nodes"].clear()
    assert len(templates.graph_of("forward")["nodes"]) == 4


def _filled(key):
    from pv.flows import templates
    g_ = templates.graph_of(key)
    for n in g_["nodes"]:
        if n["type"] == "forward":
            n["config"]["numbers"] = ["+16175550111"]
    return g_


# ---------------------------------------------------------------------------
# Golden plans and documents
# ---------------------------------------------------------------------------

def golden(name: str, text: str) -> None:
    path = GOLDEN / name
    if UPDATE:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert path.exists(), f"missing golden file {name}: run with PV_FLOWS_UPDATE_GOLDEN=1"
    assert text == path.read_text(), f"{name} changed: regenerate with PV_FLOWS_UPDATE_GOLDEN=1 and read the diff"


def action(block, event, attempt):
    return f"http://127.0.0.1:8088/v2/flow-doc/{FLOW}/3/{block}?e={event}&a={attempt}&sig=SIG-{block}"


MONDAY_10 = datetime(2031, 3, 3, 15, 0, tzinfo=timezone.utc)        # Monday 10:00 in New York
MONDAY_20 = datetime(2031, 3, 4, 1, 0, tzinfo=timezone.utc)         # Monday 20:00 in New York
SATURDAY_23 = datetime(2031, 3, 9, 4, 30, tzinfo=timezone.utc)      # Saturday 23:30 in New York


def render_doc(plan, block="start", **report):
    from pv.flows import render
    report.setdefault("now", MONDAY_10)
    report.setdefault("from_number", "+13395550123")
    report.setdefault("to_number", OWNED)
    text = render.document(plan, block, render.Report(**report), action)
    ET.fromstring(text.split("\n", 1)[1])                    # well-formed
    return text


@pytest.mark.parametrize("name", ["everything", "greeting_menu", "forward", "take_message"])
def test_golden_plans(name):
    from pv.flows import compiler
    plan = compiler_plan(EVERYTHING if name == "everything" else _filled(name))
    assert plan is not None
    assert plan["plan"] == 1 and plan["compiler_version"] == compiler.COMPILER_VERSION
    golden(f"plan_{name}.json", json.dumps(plan, indent=2, sort_keys=True) + "\n")


def test_the_plan_is_normalised_and_holds_only_what_a_call_can_reach():
    plan = compiler_plan(EVERYTHING)
    assert plan["entry"] == "h" and "start" not in plan["nodes"] and "stray" not in plan["nodes"]
    assert plan["nodes"]["f"] == {
        "type": "forward", "numbers": ["+16175550111", "+16175550112"], "ring_all": True,
        "timeout": 20, "caller_id": OWNED, "record": True, "announce": True, "unanswered": "m"}
    assert plan["nodes"]["h"]["windows"] == [
        {"days": [0, 1, 2, 3, 4], "start": 540, "end": 1020}, {"days": [5], "start": 600, "end": 1440}]
    assert plan["nodes"]["menu"]["keys"] == {"1": "f", "2": "m", "9": "x"}
    assert plan["nodes"]["menu"]["timeout_to"] is None and plan["nodes"]["menu"]["invalid_to"] == "inv"
    # defaults are written into the plan, so a later change of a default changes no published flow
    bare = compiler_plan(graph(
        [node("m", "menu", prompt="x"), node("f", "forward", numbers=["+16175550111"]),
         node("r", "message"), node("s", "say", text="x"), node("x", "handoff", url="https://a.example.com/")],
        [edge("start", "next", "s"), edge("s", "next", "m"), edge("m", "1", "f"), edge("m", "2", "r"),
         edge("m", "3", "x")]))["nodes"]
    assert (bare["m"]["timeout"], bare["m"]["repeat"], bare["m"]["voice"]) == (5, 2, "default")
    assert (bare["f"]["timeout"], bare["f"]["ring_all"], bare["f"]["record"], bare["f"]["announce"],
            bare["f"]["caller_id"], bare["f"]["unanswered"]) == (25, True, False, True, None, None)
    assert (bare["r"]["max_seconds"], bare["r"]["prompt"], bare["r"]["next"]) == (120, "", None)
    assert bare["s"]["voice"] == "default" and bare["x"]["method"] == "POST"


def test_the_content_hash_ignores_layout_and_names_and_follows_behaviour():
    from pv.flows import compiler
    base = compiler.content_hash(compiler_plan(EVERYTHING))
    moved = copy.deepcopy(EVERYTHING)
    for n in moved["nodes"]:
        n["x"], n["y"], n["label"] = 999, -5, "Renamed"
    moved["viewport"] = {"x": 40, "y": 2, "zoom": 0.5}
    moved["nodes"].reverse()
    moved["edges"].reverse()
    assert compiler.content_hash(compiler_plan(moved)) == base
    changed = copy.deepcopy(EVERYTHING)
    next(n for n in changed["nodes"] if n["id"] == "z")["config"]["seconds"] = 3
    assert compiler.content_hash(compiler_plan(changed)) != base


DOCUMENTS = [
    # name, block, what the engine reports
    ("start_open_known_caller", "start", {"from_number": "+16175550142"}),
    ("start_open_prefix_caller", "start", {"from_number": "12125550000"}),
    ("start_open_other_caller", "start", {}),
    ("start_closed", "start", {"now": MONDAY_20}),
    ("start_saturday_late", "start", {"now": SATURDAY_23}),
    ("start_placed_call_tests_the_called_number", "start",
     {"direction": "outbound-api", "from_number": OWNED, "to_number": "+16175550142"}),
    ("menu_key_1_forward", "menu", {"event": "digits", "digits": "1"}),
    ("menu_key_2_message", "menu", {"event": "digits", "digits": "2"}),
    ("menu_key_9_handoff", "menu", {"event": "digits", "digits": "9"}),
    ("menu_wrong_key", "menu", {"event": "digits", "digits": "5"}),
    ("menu_no_key_first_time", "menu", {"event": "digits", "digits": "", "attempt": 0}),
    ("menu_no_key_second_time", "menu", {"event": "digits", "digits": "", "attempt": 1}),
    ("menu_no_key_gives_up", "menu", {"event": "digits", "digits": "", "attempt": 2}),
    ("forward_answered_then_ended", "f", {"event": "dial", "dial_status": "completed"}),
    ("forward_no_answer", "f", {"event": "dial", "dial_status": "no-answer"}),
    ("message_recorded", "m", {"event": "recorded"}),
]


@pytest.mark.parametrize("name,block,report", DOCUMENTS, ids=[d[0] for d in DOCUMENTS])
def test_golden_documents_of_every_block(name, block, report):
    golden(f"doc_{name}.xml", render_doc(compiler_plan(EVERYTHING), block, **report))


@pytest.mark.parametrize("key", ["greeting_menu", "forward", "take_message"])
def test_golden_documents_of_every_template(key):
    plan = compiler_plan(_filled(key))
    golden(f"doc_template_{key}_start.xml", render_doc(plan))
    if key == "greeting_menu":
        golden("doc_template_greeting_menu_key_1.xml",
               render_doc(plan, "menu", event="digits", digits="1"))
        golden("doc_template_greeting_menu_key_2.xml",
               render_doc(plan, "menu", event="digits", digits="2"))
    if key != "take_message":
        golden(f"doc_template_{key}_unanswered.xml",
               render_doc(plan, "forward", event="dial", dial_status="busy"))
    golden(f"doc_template_{key}_recorded.xml", render_doc(plan, "message", event="recorded"))


def elements(text):
    return [(e.tag, dict(e.attrib), (e.text or "").strip()) for e in ET.fromstring(text.split("\n", 1)[1])]


def test_a_document_ends_at_the_first_block_the_call_waits_at():
    plan = compiler_plan(EVERYTHING)
    assert [e[0] for e in elements(render_doc(plan, from_number="+16175550142"))] == ["Play", "Pause", "Gather"]
    assert [e[0] for e in elements(render_doc(plan))] == ["Gather"]
    assert [e[0] for e in elements(render_doc(plan, now=MONDAY_20))] == ["Say", "Say", "Record", "Redirect"]
    assert [e[0] for e in elements(render_doc(plan, "menu", event="digits", digits="9"))] == ["Redirect"]
    # a chain that ends with nothing wired ends the call
    open_end = compiler_plan(graph([node("s", "say", text="Bye.")], [edge("start", "next", "s")]))
    assert [e[0] for e in elements(render_doc(open_end))] == ["Say", "Hangup"]


def test_only_the_contracts_instructions_and_attributes_are_ever_written():
    allowed = {
        "Say": {"voice"}, "Play": set(), "Pause": {"length"}, "Hangup": set(),
        "Gather": {"numDigits", "finishOnKey", "timeout", "actionOnEmptyResult", "action", "method"},
        "Dial": {"timeout", "callerId", "record", "ringAll", "action", "method"}, "Number": set(),
        "Record": {"maxLength", "playBeep", "finishOnKey", "timeout", "action", "method"},
        "Redirect": {"method"}, "Response": set(),
    }
    plan = compiler_plan(EVERYTHING)
    for _, block, report in DOCUMENTS:
        root = ET.fromstring(render_doc(plan, block, **report).split("\n", 1)[1])
        for element in root.iter():
            assert element.tag in allowed, element.tag
            assert set(element.attrib) <= allowed[element.tag], (element.tag, element.attrib)


def test_menu_gather_and_its_repeats():
    plan = compiler_plan(EVERYTHING)
    (tag, attrs, _), = elements(render_doc(plan))
    assert tag == "Gather" and attrs == {
        "numDigits": "1", "finishOnKey": "", "timeout": "6", "actionOnEmptyResult": "true",
        "action": action("menu", "digits", 0), "method": "POST"}
    # no key and nothing wired for it: asked again with the attempt counted, `repeat` times
    for attempt, expected in ((0, 1), (1, 2)):
        (tag, attrs, _), = elements(render_doc(plan, "menu", event="digits", digits="", attempt=attempt))
        assert tag == "Gather" and attrs["action"] == action("menu", "digits", expected)
    for attempt in (2, 3, 99):
        assert elements(render_doc(plan, "menu", event="digits", digits="", attempt=attempt)) == [
            ("Hangup", {}, "")]
    # a wrong key follows `invalid` when it is wired (here: say sorry, ask again from zero)
    (say, _, text), (tag, attrs, _) = elements(render_doc(plan, "menu", event="digits", digits="7", attempt=1))
    assert (say, text, tag) == ("Say", "Sorry, that isn't a choice.", "Gather")
    assert attrs["action"] == action("menu", "digits", 0)
    # `#` and `*` are ordinary keys; more than one digit counts as its first
    keyed = compiler_plan(graph(
        [node("m", "menu", prompt="x", repeat=0), node("a", "say", text="hash"), node("b", "say", text="star")],
        [edge("start", "next", "m"), edge("m", "#", "a"), edge("m", "*", "b")]))
    assert elements(render_doc(keyed, "m", event="digits", digits="#"))[0][2] == "hash"
    assert elements(render_doc(keyed, "m", event="digits", digits="*9"))[0][2] == "star"
    assert elements(render_doc(keyed, "m", event="digits", digits="4")) == [("Hangup", {}, "")]   # repeat 0
    assert elements(render_doc(keyed, "m", event="digits", digits="")) == [("Hangup", {}, "")]


def test_forward_documents():
    plan = compiler_plan(EVERYTHING)
    notice, dial = elements(render_doc(plan, "menu", event="digits", digits="1"))
    assert notice == ("Say", {}, "This call may be recorded.")
    assert dial[1] == {"timeout": "20", "callerId": OWNED, "record": "true", "ringAll": "true",
                       "action": action("f", "dial", 0), "method": "POST"}
    root = ET.fromstring(render_doc(plan, "menu", event="digits", digits="1").split("\n", 1)[1])
    assert [n.text for n in root.find("Dial")] == ["+16175550111", "+16175550112"]

    def forward(**config):
        g_ = graph([node("f", "forward", numbers=["+16175550111", "+16175550112"], **config),
                    node("s", "say", text="Nobody home.")],
                   [edge("start", "next", "f"), edge("f", "unanswered", "s")])
        return compiler_plan(g_)
    # in order, no recording, the call's own number: none of the optional attributes
    (tag, attrs, _), = elements(render_doc(forward(ring="in_order")))
    assert tag == "Dial" and attrs == {"timeout": "25", "action": action("f", "dial", 0), "method": "POST"}
    # recording without the announcement
    (tag, attrs, _), = elements(render_doc(forward(record=True, announce_recording=False)))
    assert tag == "Dial" and attrs["record"] == "true" and attrs["ringAll"] == "true"
    # the announcement is for a recorded call only
    assert [e[0] for e in elements(render_doc(forward(record=False, announce_recording=True)))] == ["Dial"]

    # completed ends the call; anything else, a missing or an unknown status included, follows `unanswered`
    assert elements(render_doc(forward(), "f", event="dial", dial_status="completed")) == [("Hangup", {}, "")]
    for status in ("busy", "no-answer", "failed", "canceled", "", "something-new", "COMPLETED"):
        assert elements(render_doc(forward(), "f", event="dial", dial_status=status)) == [
            ("Say", {}, "Nobody home."), ("Hangup", {}, "")], status
    unwired = compiler_plan(graph([node("f", "forward", numbers=["+16175550111"])],
                                  [edge("start", "next", "f")]))
    assert elements(render_doc(unwired, "f", event="dial", dial_status="busy")) == [("Hangup", {}, "")]


def test_message_document_goes_on_whether_or_not_anything_was_recorded():
    """The engine reports to a <Record> action only when something was
    recorded; with nothing recorded it runs the next instruction. The same
    continuation follows as a <Redirect>, so `next` is followed either way."""
    plan = compiler_plan(graph(
        [node("m", "message", prompt="After the tone.", voice="female", max_seconds=45),
         node("s", "say", text="Thanks.")],
        [edge("start", "next", "m"), edge("m", "next", "s")]))
    say, record, redirect = elements(render_doc(plan))
    assert say == ("Say", {"voice": "female"}, "After the tone.")
    after = action("m", "recorded", 0)
    assert record == ("Record", {"maxLength": "45", "playBeep": "true", "finishOnKey": "#",
                                 "timeout": "5", "action": after, "method": "POST"}, "")
    assert redirect == ("Redirect", {"method": "POST"}, after)
    # both ways arrive at the same request, which follows `next`
    assert elements(render_doc(plan, "m", event="recorded")) == [("Say", {}, "Thanks."), ("Hangup", {}, "")]
    # no prompt: straight to the beep
    silent = compiler_plan(graph([node("m", "message", prompt="")], [edge("start", "next", "m")]))
    assert [e[0] for e in elements(render_doc(silent))] == ["Record", "Redirect"]
    assert elements(render_doc(silent, "m", event="recorded")) == [("Hangup", {}, "")]


def test_voices():
    for voice, attrs in (("default", {}), ("female", {"voice": "female"}), ("male", {"voice": "male"})):
        plan = compiler_plan(simple("say", text="x", voice=voice))
        assert elements(render_doc(plan))[0] == ("Say", attrs, "x")


def test_everything_is_xml_escaped():
    text = "Tom & Jerry's \"5 o'clock\" show"
    plan = compiler_plan(graph(
        [node("s", "say", text=text), node("m", "menu", prompt=text),
         node("x", "handoff", url="https://app.example.com/v?a=1&b=2", method="GET")],
        [edge("start", "next", "s"), edge("s", "next", "m"), edge("m", "1", "x")]))
    raw = render_doc(plan)
    assert "Tom &amp; Jerry" in raw and "&amp;a=0&amp;sig=" in raw and " & " not in raw
    assert elements(raw)[0][2] == text
    assert ET.fromstring(raw.split("\n", 1)[1]).find("Gather/Say").text == text
    raw = render_doc(plan, "m", event="digits", digits="1")
    assert "a=1&amp;b=2" in raw
    assert elements(raw) == [("Redirect", {"method": "GET"}, "https://app.example.com/v?a=1&b=2")]


def test_hours_are_decided_in_the_flows_time_zone():
    plan = compiler_plan(graph(
        [node("h", "hours", tz="America/Los_Angeles",
              windows=[{"days": ["mon"], "start": "09:00", "end": "17:00"}]),
         node("o", "say", text="open"), node("c", "say", text="closed")],
        [edge("start", "next", "h"), edge("h", "open", "o"), edge("h", "closed", "c")]))
    for now, expected in (
        (datetime(2031, 3, 3, 17, 0, tzinfo=timezone.utc), "open"),       # Monday 09:00 in LA: starts
        (datetime(2031, 3, 3, 16, 59, tzinfo=timezone.utc), "closed"),
        (datetime(2031, 3, 4, 0, 59, tzinfo=timezone.utc), "open"),       # Monday 16:59 in LA
        (datetime(2031, 3, 4, 1, 0, tzinfo=timezone.utc), "closed"),      # 17:00: the end is not open
        (datetime(2031, 3, 4, 17, 0, tzinfo=timezone.utc), "closed"),     # Tuesday
    ):
        assert elements(render_doc(plan, now=now))[0][2] == expected, now
    # an unwired side ends the call
    one_sided = compiler_plan(graph(
        [node("h", "hours", tz="UTC", windows=[{"days": ["mon"], "start": "00:00", "end": "24:00"}]),
         node("o", "say", text="open")],
        [edge("start", "next", "h"), edge("h", "open", "o")]))
    assert elements(render_doc(one_sided, now=MONDAY_20 + (MONDAY_20 - MONDAY_10))) == [("Hangup", {}, "")]


def test_caller_tests_the_other_party():
    plan = compiler_plan(graph(
        [node("c", "caller", numbers=["+16175550142", "+44"]),
         node("y", "say", text="match"), node("n", "say", text="other")],
        [edge("start", "next", "c"), edge("c", "match", "y"), edge("c", "other", "n")]))

    def said(**report):
        return elements(render_doc(plan, **report))[0][2]
    assert said(from_number="+16175550142") == "match"
    assert said(from_number="6175550142") == "match" and said(from_number="16175550142") == "match"
    assert said(from_number="+442071234567") == "match"
    assert said(from_number="+16175550143") == "other"
    assert said(from_number="") == "other" and said(from_number="anonymous") == "other"
    # a call the customer placed: the called number is the other party, never their own number
    assert said(direction="outbound-api", from_number="+16175550142", to_number="+13395550000") == "other"
    assert said(direction="outbound-api", from_number="+13395550000", to_number="+16175550142") == "match"


def test_what_cannot_be_rendered_raises_and_the_safe_failure_document_is_fixed():
    from pv.flows import render
    plan = compiler_plan(EVERYTHING)
    for block, report in (
        ("ghost", {}), ("menu", {"event": "dial"}), ("f", {"event": "digits"}),
        ("m", {"event": "dial"}), ("end", {"event": "recorded"}), ("start", {"event": "digits"}),
        ("p", {"event": "digits", "digits": "1"}),
    ):
        with pytest.raises(render.RenderError):
            render.document(plan, block, render.Report(now=MONDAY_10, **report), action)
    for broken in ({}, {"plan": 2, "entry": "h", "nodes": {}}, None, "x",
                   {"plan": 1, "entry": "a", "nodes": {"a": {"type": "say"}}},
                   {"plan": 1, "entry": "a", "nodes": {"a": {"type": "teleport"}}},
                   {"plan": 1, "entry": "a", "nodes": {"a": {"type": "say", "text": "x", "voice": "default",
                                                              "next": "a"}}},          # never waits
                   {"plan": 1, "entry": "a", "nodes": {"a": {"type": "hours", "tz": "No/Zone", "windows": [],
                                                              "open": None, "closed": None}}}):
        with pytest.raises(render.RenderError):
            render.document(broken, "start", render.Report(now=MONDAY_10), action)
    assert elements(render.SAFE_FAILURE) == [
        ("Say", {}, "We're sorry, this call can't be completed right now."), ("Hangup", {}, "")]


def test_a_stored_plan_is_checked_again_when_it_is_rendered():
    """A plan is written by the server, but what it names is checked again at
    use: an address that is not public any more, a number that must never be
    dialled."""
    from pv.flows import render
    plan = compiler_plan(graph(
        [node("m", "menu", prompt="x"), node("p", "play", url="https://cdn.example.com/a.mp3"),
         node("x", "handoff", url="https://app.example.com/v"),
         node("f", "forward", numbers=["+16175550111"])],
        [edge("start", "next", "m"), edge("m", "1", "p"), edge("m", "2", "x"), edge("m", "3", "f")]))
    plan["nodes"]["p"]["url"] = "http://127.0.0.1:8088/v2/hello"
    plan["nodes"]["x"]["url"] = "https://10.0.0.8/internal"
    plan["nodes"]["f"]["numbers"] = ["911"]
    for key in "123":
        with pytest.raises(render.RenderError):
            render_doc(plan, "m", event="digits", digits=key)


# ---------------------------------------------------------------------------
# F4 — URLs and the signature
# ---------------------------------------------------------------------------

def test_document_urls_and_signature(monkeypatch):
    from pv import hello
    from pv.flows import urls
    monkeypatch.setenv("FS_API_BASE_URL", "http://10.0.0.9:8088/")
    sig = urls.signature(ACCOUNT, FLOW, "live", "start")
    assert re.fullmatch(r"[0-9a-f]{64}", sig)
    assert urls.number_url(ACCOUNT, FLOW) == f"http://10.0.0.9:8088/v2/flow-doc/{FLOW}?sig={sig}"
    assert urls.call_url(ACCOUNT, FLOW, 4) == (
        f"http://10.0.0.9:8088/v2/flow-doc/{FLOW}/4/start?sig={urls.signature(ACCOUNT, FLOW, 4, 'start')}")
    assert urls.action_url(ACCOUNT, FLOW, 4, "n7", "digits", 2) == (
        f"http://10.0.0.9:8088/v2/flow-doc/{FLOW}/4/n7?e=digits&a=2&sig={urls.signature(ACCOUNT, FLOW, 4, 'n7')}")
    # the signature covers the account, the flow, the version and the block
    others = {urls.signature("AC" + "c" * 32, FLOW, 4, "n7"), urls.signature(ACCOUNT, "FL" + "c" * 32, 4, "n7"),
              urls.signature(ACCOUNT, FLOW, 5, "n7"), urls.signature(ACCOUNT, FLOW, 4, "n8"),
              urls.signature(ACCOUNT, FLOW, "live", "n7"), urls.signature(ACCOUNT, FLOW, 0, "n7")}
    assert len(others) == 6 and urls.signature(ACCOUNT, FLOW, 4, "n7") not in others
    assert urls.signature_ok(urls.signature(ACCOUNT, FLOW, 4, "n7"), ACCOUNT, FLOW, 4, "n7")
    good = urls.signature(ACCOUNT, FLOW, 4, "n7")
    for bad in ("", "x", sig, good[:-1] + ("0" if good[-1] != "0" else "1"), good.upper(), "é" * 64):
        assert not urls.signature_ok(bad, ACCOUNT, FLOW, 4, "n7"), bad
    # its own key: the hello document's signature of the same account opens nothing here
    assert hello._signature(ACCOUNT) not in {sig, urls.signature(ACCOUNT, FLOW, 4, "start")}
    assert urls.is_flow_id(urls.new_flow_id()) and urls.new_flow_id() != urls.new_flow_id()
    for bad in ("FL" + "B" * 32, "FL" + "b" * 31, "CA" + "b" * 32, None, 5, "FL" + "b" * 32 + "\n"):
        assert not urls.is_flow_id(bad)
    assert urls.flow_id_in(urls.number_url(ACCOUNT, FLOW)) == FLOW
    assert urls.flow_id_in("https://app.example.com/voice") is None


# ---------------------------------------------------------------------------
# F6 — security fixes to the legacy hosted flows
# ---------------------------------------------------------------------------

def _legacy(*nodes):
    return {"nodes": list(nodes)}


@pytest.mark.parametrize("node_,needle", [
    # a customer-authored URL is never relative ...
    ({"type": "redirect", "config": {"url": "/ivr/webhook/3"}}, "relative"),
    ({"type": "redirect", "config": {"url": "/voicemail/pin/verify"}}, "relative"),
    ({"type": "dial", "config": {"number": "+16175550101", "action": "/ivr/webhook/3?gather_id=g"}}, "relative"),
    ({"type": "record", "config": {"action": "/recordings/ingest"}}, "relative"),
    ({"type": "conference", "config": {"room": "a", "waitUrl": "/x"}}, "relative"),
    ({"type": "play", "config": {"url": "/media/a.wav"}}, "relative"),
    # ... never on the platform's own API base ...
    ({"type": "redirect", "config": {"url": "http://127.0.0.1:8088/ivr/webhook/3"}}, "internal"),
    ({"type": "redirect", "config": {"url": "http://127.0.0.1:8088/voicemail/pin/verify"}}, "internal"),
    ({"type": "redirect", "config": {"url": "http://api:8000/ivr/webhook/3"}}, "internal"),
    ({"type": "redirect", "config": {"url": "HTTP://127.0.0.1:8088/x"}}, "internal"),
    ({"type": "dial", "config": {"number": "+16175550101", "action": "http://127.0.0.1:8088/x"}}, "internal"),
    ({"type": "record", "config": {"action": "http://127.0.0.1:8088/x"}}, "internal"),
    ({"type": "conference", "config": {"room": "a", "waitUrl": "http://127.0.0.1:8088/x"}}, "internal"),
    # ... and never a private host
    ({"type": "redirect", "config": {"url": "https://10.0.0.8/x"}}, "public"),
    ({"type": "redirect", "config": {"url": "http://localhost:9000/x"}}, "public"),
    ({"type": "dial", "config": {"number": "+16175550101", "action": "https://192.168.1.5/x"}}, "public"),
    ({"type": "record", "config": {"action": "https://169.254.169.254/latest/meta-data"}}, "public"),
    ({"type": "play", "config": {"url": "https://printer.local/a.wav"}}, "public"),
    ({"type": "gather", "config": {}, "branches": {"1": [
        {"type": "redirect", "config": {"url": "http://127.0.0.1:8088/x"}}]}}, "internal"),
])
def test_f6_customer_urls_in_a_legacy_flow_are_absolute_and_public(node_, needle):
    from services.hosted_flows import FlowValidationError, validate_flow_config
    with pytest.raises(FlowValidationError) as exc:
        validate_flow_config(_legacy(node_))               # the same call runs at save and at render
    assert needle in str(exc.value).lower()


def test_f6_a_legitimate_legacy_flow_still_validates_and_renders_its_own_gather_action():
    from routers import ivr
    from services.hosted_flows import validate_flow_config
    flow = _legacy(
        {"type": "say", "config": {"text": "Press 1.", "loop": 2}},
        {"type": "gather", "id": "g_1", "config": {"numDigits": 1, "timeout": "5"},
         "prompt": [{"type": "play", "config": {"url": "https://cdn.example.com/menu.wav"}}],
         "branches": {"1": [{"type": "dial", "config": {
             "number": "+16175550101", "timeout": 20, "action": "https://app.example.com/after"}}],
             "2": [{"type": "redirect", "config": {"url": "https://app.example.com/next", "method": "POST"}}]}},
        {"type": "record", "config": {"maxLength": 60, "action": "https://app.example.com/rec"}},
    )
    validate_flow_config(flow, {"+16175550100"}, international=False)
    xml = ivr.generate_xml(flow, 12)
    # the action the SERVER writes is relative to itself and was never the customer's to choose
    assert 'action="/ivr/webhook/12?gather_id=g_1"' in xml


@pytest.mark.parametrize("number", ["911", "+1911", "1911", "933", "988", "411", "+1611"])
def test_f6_legacy_dial_targets_never_reach_an_emergency_number(number):
    from services.hosted_flows import FlowValidationError, validate_flow_config
    for international in (None, False, True):             # at render (None) and at save
        with pytest.raises(FlowValidationError) as exc:
            validate_flow_config(_legacy({"type": "dial", "config": {"number": number}}),
                                 international=international)
        assert "emergency" in str(exc.value)


def test_f6_legacy_dial_targets_get_the_destination_policy_at_save():
    from services.hosted_flows import FlowValidationError, validate_flow_config

    def check(number, international):
        validate_flow_config(_legacy({"type": "gather", "config": {}, "branches": {"1": [
            {"type": "dial", "config": {"number": number}}]}}), international=international)
    for number in ("+19005550111", "+16179765550"):
        for flag in (False, True):
            with pytest.raises(FlowValidationError):
                check(number, flag)
    with pytest.raises(FlowValidationError) as exc:
        check("+442071234567", False)
    assert "nternational" in str(exc.value)
    check("+442071234567", True)
    check("+16175550101", False)
    check("+442071234567", None)                 # shape only (render): the engine applies the policy


@pytest.mark.parametrize("node_", [
    {"type": "say", "config": {"text": "x", "loop": 21}},
    {"type": "say", "config": {"text": "x", "loop": "many"}},
    {"type": "say", "config": {"text": "x", "loop": True}},
    {"type": "play", "config": {"url": "https://a.example.com/a.wav", "loop": -1}},
    {"type": "dial", "config": {"number": "+16175550101", "timeout": 0}},
    {"type": "dial", "config": {"number": "+16175550101", "timeout": 601}},
    {"type": "dial", "config": {"number": "+16175550101", "timeout": "20; rm"}},
    {"type": "dial", "config": {"number": "+16175550101", "timeLimit": 14401}},
    {"type": "dial", "config": {"number": "+16175550101", "timeLimit": 1.5}},
    {"type": "gather", "config": {"numDigits": 0}},
    {"type": "gather", "config": {"numDigits": 33}},
    {"type": "gather", "config": {"timeout": 121}},
    {"type": "gather", "config": {"timeout": [5]}},
    {"type": "pause", "config": {"length": 601}},
    {"type": "pause", "config": {"length": "1e3"}},
    {"type": "record", "config": {"maxLength": 3601}},
    {"type": "record", "config": {"maxLength": 0}},
    {"type": "record", "config": {"timeout": 121}},
    {"type": "conference", "config": {"room": "a", "maxParticipants": 1}},
    {"type": "conference", "config": {"room": "a", "maxParticipants": 100000}},
])
def test_f6_numeric_attributes_are_typed_and_bounded(node_):
    from services.hosted_flows import FlowValidationError, validate_flow_config
    with pytest.raises(FlowValidationError) as exc:
        validate_flow_config(_legacy(node_))
    assert "whole number" in str(exc.value) or "between" in str(exc.value)


def test_f6_numeric_attributes_accept_numbers_and_their_text():
    from services.hosted_flows import validate_flow_config
    validate_flow_config(_legacy(
        {"type": "say", "config": {"text": "x", "loop": 1}},
        {"type": "dial", "config": {"number": "+16175550101", "timeout": "20", "timeLimit": 3600}},
        {"type": "gather", "config": {"numDigits": "1", "timeout": 5}},
        {"type": "pause", "config": {"length": 0}}, {"type": "pause", "config": {"length": ""}},
        {"type": "record", "config": {"maxLength": "120", "timeout": None}},
        {"type": "conference", "config": {"room": "a", "maxParticipants": 10}},
    ))


def test_f6_only_the_exact_hosted_flow_url_counts_as_a_hosted_flow(monkeypatch):
    """`hosted_flow_id` used to search the whole URL for `/ivr/webhook/<n>`
    at its end, so a query string could smuggle a customer's own flow id onto
    any path of this API."""
    from services import hosted_flows as hf
    monkeypatch.setenv("FS_API_BASE_URL", "http://127.0.0.1:8088")
    assert hf.hosted_flow_id("http://127.0.0.1:8088/ivr/webhook/12") == 12
    for bad in (
        "http://127.0.0.1:8088/voicemail/pin/verify?x=/ivr/webhook/12",         # smuggled in the query
        "http://127.0.0.1:8088/recordings/ingest?next=/ivr/webhook/12",
        "http://127.0.0.1:8088/x/ivr/webhook/12",                               # a path prefix
        "http://127.0.0.1:8088/v1/ivr/webhook/12",
        "http://127.0.0.1:8088//ivr/webhook/12",
        "http://127.0.0.1:8088/ivr/webhook/12?gather_id=g",
        "http://127.0.0.1:8088/ivr/webhook/12#x",
        "http://127.0.0.1:8088/ivr/webhook/12/",
        "http://127.0.0.1:8088/ivr/webhook/12\n",
        "http://127.0.0.1:8088/ivr/webhook/",
        "http://127.0.0.1:8088/ivr/webhook/1x",
        "http://user@127.0.0.1:8088/ivr/webhook/12",
        "http://127.0.0.1:8088@evil.example.com/ivr/webhook/12",
        "https://127.0.0.1:8088/ivr/webhook/12",
        "http://127.0.0.1:80880/ivr/webhook/12",
        "http://api:8000/ivr/webhook/12",                    # the legacy literal is not accepted from anyone
        "https://example.com/ivr/webhook/12",
        f"http://127.0.0.1:8088/v2/flow-doc/{FLOW}?sig=x&y=/ivr/webhook/12",
        None, "", 12,
    ):
        assert hf.hosted_flow_id(bad) is None, bad


def test_f6_internal_is_decided_on_the_parsed_address(monkeypatch):
    from services import hosted_flows as hf
    monkeypatch.setenv("FS_API_BASE_URL", "http://voice-api:8088")
    for internal in (
        "http://voice-api:8088", "http://voice-api:8088/", "http://voice-api:8088/any/path?x=1",
        "http://voice-api:8088#frag", "http://VOICE-API:8088/x", "HTTP://voice-api:8088/x",
        "http://voice-api.:8088/x", "http://user:pw@voice-api:8088/x",
        "http://api:8000", "http://api:8000/x", "http://API:8000/ivr/webhook/1", "http://api:8000?x=1",
    ):
        assert hf.is_internal_url(internal), internal
        with pytest.raises(hf.UnsafeValueError):
            hf.assert_public_customer_url(internal, "voice_url")
    for external in ("https://voice-api:8088/x", "http://voice-api:80880/x", "http://voice-api/x",
                     "http://voice-api.example.com:8088/x", "http://voice-api:8088@example.com/x",
                     "https://example.com/?u=http://voice-api:8088/", "http://api:8001/x",
                     "https://api:8000/x", "", None, "not a url"):
        assert not hf.is_internal_url(external), external
    monkeypatch.setenv("FS_API_BASE_URL", "http://voice-api")          # the default port
    assert hf.is_internal_url("http://voice-api:80/x") and hf.is_internal_url("http://voice-api/x")
