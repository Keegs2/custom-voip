"""The flow graph: its shape and its validation (contract F2). Pure.

``validate(graph, ctx)`` returns a :class:`Result`: the issues, and the
graph reduced to what the compiler needs (cleaned block settings with their
defaults applied, and the wiring). Nothing here reads the database: what
depends on the customer (their numbers, the international flag) comes in
through :class:`Context`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional
from zoneinfo import ZoneInfo

import orjson

from pv import policy
from pv.errors import PVError
from services import hosted_flows
from services.number_ownership import normalize_did
from services.validators import UnsafeValueError, validate_callback_url

SCHEMA = 1

MAX_NODES = 100
MAX_EDGES = 1500
MAX_GRAPH_BYTES = 200 * 1024
MAX_LABEL = 60
MAX_TEXT = 1000
MAX_URL = 2000
MAX_NAME = 100

NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}\Z", re.ASCII)
START_ID = "start"

#: Characters no customer string may contain: the telephony sanitizer's set
#: plus angle brackets. Control characters are refused as well.
FORBIDDEN_CHARS = frozenset("${}\\`|[]<>")

MENU_KEYS = ("0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "#")
VOICES = ("default", "female", "male")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
RINGS = ("all", "in_order")
METHODS = ("POST", "GET")

#: Block type -> the handles an edge may leave it by.
HANDLES: dict[str, tuple[str, ...]] = {
    "start": ("next",),
    "say": ("next",),
    "play": ("next",),
    "pause": ("next",),
    "menu": MENU_KEYS + ("timeout", "invalid"),
    "hours": ("open", "closed"),
    "caller": ("match", "other"),
    "forward": ("unanswered",),
    "message": ("next",),
    "handoff": (),
    "hangup": (),
}
TYPES = tuple(HANDLES)

#: Blocks at which a call waits for somebody. A cycle needs one.
WAITING_TYPES = frozenset({"menu", "forward", "message"})

#: Codes that make a save fail (422). Everything else is kept as a draft.
SAVE_BLOCKING_CODES = frozenset({"bad_shape", "too_large", "unknown_type", "forbidden_characters"})

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])\Z", re.ASCII)
_TZ_RE = re.compile(r"^[A-Za-z0-9_+\-/]{1,64}\Z", re.ASCII)
_E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}\Z", re.ASCII)
_PREFIX_RE = re.compile(r"^\+[0-9]{2,15}\Z", re.ASCII)
_PHONE_LIKE_RE = re.compile(r"^\+?[0-9]{7,15}\Z", re.ASCII)


@dataclass(frozen=True)
class Context:
    """What validation needs to know about the customer."""
    owned_numbers: frozenset = frozenset()     # E.164, the numbers assigned to them
    international_enabled: bool = False


@dataclass
class Result:
    issues: list[dict] = field(default_factory=list)
    #: node id -> {"type", "config"} with defaults applied (well-formed nodes only)
    nodes: dict[str, dict] = field(default_factory=dict)
    #: node id -> {handle: target id}
    wiring: dict[str, dict[str, str]] = field(default_factory=dict)
    #: ids reachable from the start block, in a stable order
    reachable: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[dict]:
        return [i for i in self.issues if i["level"] == "error"]

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def refuses_save(self) -> bool:
        return any(i["code"] in SAVE_BLOCKING_CODES for i in self.issues)


def issue(code: str, message: str, node_id: Optional[str] = None,
          field_name: Optional[str] = None, level: str = "error") -> dict:
    return {"node_id": node_id, "field": field_name, "code": code, "level": level,
            "message": message}


def has_forbidden_characters(value: str) -> bool:
    """The text rule of contract F2, for every customer string."""
    return any(c in FORBIDDEN_CHARS or ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f for c in value)


def check_name(value: Any) -> str:
    """A flow's name, trimmed. Raises ValueError with a customer-readable
    message."""
    if not isinstance(value, str):
        raise ValueError("name: must be text")
    name = value.strip()
    if not 1 <= len(name) <= MAX_NAME:
        raise ValueError(f"name: must be 1 to {MAX_NAME} characters")
    if has_forbidden_characters(name):
        raise ValueError("name: contains characters that are not allowed")
    return name


def public_https_url(value: str) -> Optional[str]:
    """None when ``value`` is a public https URL the platform may fetch for a
    customer; otherwise why not (a customer-readable sentence)."""
    try:
        validate_callback_url(value, "The address", required=True)
        hosted_flows.assert_public_customer_url(value, "The address")
    except UnsafeValueError as exc:
        return str(exc)
    if not value.startswith("https://"):
        return "The address must start with https://"
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _strings(value: Any, depth: int = 0):
    """Every string inside a JSON value (keys included). Nesting deeper than
    anything the builder writes counts as a string that is not allowed, so
    nothing can hide below the depth that is read."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        if depth >= 8:
            yield "\x00"
        elif isinstance(value, dict):
            for key, inner in value.items():
                if isinstance(key, str):
                    yield key
                yield from _strings(inner, depth + 1)
        else:
            for inner in value:
                yield from _strings(inner, depth + 1)


class _Node:
    """Collects the issues of one block and reads its settings."""

    def __init__(self, node_id: str, config: dict, issues: list[dict]):
        self.id = node_id
        self.config = config
        self.issues = issues

    def add(self, code: str, field_name: Optional[str], message: str, level: str = "error") -> None:
        self.issues.append(issue(code, message, self.id, field_name, level))

    def text(self, name: str, *, low: int, high: int, what: str) -> Optional[str]:
        value = self.config.get(name)
        if value is None:
            value = ""
        if not isinstance(value, str):
            self.add("bad_shape", name, f"{what} must be text.")
            return None
        if has_forbidden_characters(value):
            return None                       # reported by the scan of every string
        if len(value) > high:
            self.add("too_long", name, f"{what} can be at most {high} characters.")
            return None
        if len(value.strip()) < low:
            self.add("required", name, f"{what} is needed.")
            return None
        return value

    def whole(self, name: str, *, low: int, high: int, default: Optional[int],
              what: str) -> Optional[int]:
        value = self.config.get(name)
        if value is None:
            if default is None:
                self.add("required", name, f"{what} is needed.")
            return default
        if not _is_number(value):
            self.add("bad_shape", name, f"{what} must be a number.")
            return None
        if int(value) != value or not low <= value <= high:
            self.add("out_of_range", name, f"{what} must be a whole number from {low} to {high}.")
            return None
        return int(value)

    def choice(self, name: str, options: tuple, default: str, what: str) -> Optional[str]:
        value = self.config.get(name)
        if value is None:
            return default
        if not isinstance(value, str):
            self.add("bad_shape", name, f"{what} must be text.")
            return None
        if value not in options:
            self.add("invalid_value", name, f"{what} must be one of: {', '.join(options)}.")
            return None
        return value

    def flag(self, name: str, default: bool, what: str) -> Optional[bool]:
        value = self.config.get(name)
        if value is None:
            return default
        if not isinstance(value, bool):
            self.add("bad_shape", name, f"{what} must be true or false.")
            return None
        return value

    def url(self, name: str, what: str) -> Optional[str]:
        value = self.config.get(name)
        if value is None:
            value = ""
        if not isinstance(value, str):
            self.add("bad_shape", name, f"{what} must be text.")
            return None
        if has_forbidden_characters(value):
            return None
        if not value.strip():
            self.add("required", name, f"{what} is needed.")
            return None
        if len(value) > MAX_URL:
            self.add("too_long", name, f"{what} can be at most {MAX_URL} characters.")
            return None
        if public_https_url(value) is not None:
            self.add("invalid_url", name,
                     f"{what} must be a public https:// address.")
            return None
        return value

    def items(self, name: str, *, high: int, what: str) -> Optional[list]:
        value = self.config.get(name)
        if value is None:
            value = []
        if not isinstance(value, list):
            self.add("bad_shape", name, f"{what} must be a list.")
            return None
        if len(value) > high:
            self.add("too_long", name, f"{what} can hold at most {high} entries.")
            return None
        if not value:
            self.add("required", name, f"{what} is needed.")
            return None
        return value


def _clean_say(n: _Node, ctx: Context) -> Optional[dict]:
    text = n.text("text", low=1, high=MAX_TEXT, what="The message")
    voice = n.choice("voice", VOICES, "default", "The voice")
    return None if text is None or voice is None else {"text": text, "voice": voice}


def _clean_play(n: _Node, ctx: Context) -> Optional[dict]:
    url = n.url("url", "The audio address")
    return None if url is None else {"url": url}


def _clean_pause(n: _Node, ctx: Context) -> Optional[dict]:
    seconds = n.whole("seconds", low=1, high=30, default=None, what="The pause")
    return None if seconds is None else {"seconds": seconds}


def _clean_menu(n: _Node, ctx: Context) -> Optional[dict]:
    prompt = n.text("prompt", low=1, high=MAX_TEXT, what="The question")
    voice = n.choice("voice", VOICES, "default", "The voice")
    timeout = n.whole("timeout", low=2, high=30, default=5, what="The wait for a key")
    repeat = n.whole("repeat", low=0, high=5, default=2, what="The number of repeats")
    if None in (prompt, voice, timeout, repeat):
        return None
    return {"prompt": prompt, "voice": voice, "timeout": timeout, "repeat": repeat}


def _minutes(value: Any, *, end: bool) -> Optional[int]:
    if not isinstance(value, str):
        return None
    if end and value == "24:00":
        return 24 * 60
    m = _TIME_RE.match(value)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def _clean_hours(n: _Node, ctx: Context) -> Optional[dict]:
    ok = True
    tz = n.config.get("tz")
    if tz is None or tz == "":
        n.add("required", "tz", "A time zone is needed.")
        ok = False
    elif not isinstance(tz, str):
        n.add("bad_shape", "tz", "The time zone must be text.")
        ok = False
    elif not has_forbidden_characters(tz):
        known = bool(_TZ_RE.match(tz))
        if known:
            try:
                ZoneInfo(tz)
            except Exception:  # noqa: BLE001 — any failure means "not a zone we know"
                known = False
        if not known:
            n.add("invalid_time_zone", "tz", "The time zone is not one we know.")
            ok = False
    else:
        ok = False

    windows = n.items("windows", high=14, what="The opening hours")
    clean: list[dict] = []
    if windows is None:
        return None
    for window in windows:
        if not isinstance(window, dict) or not isinstance(window.get("days", []), list):
            n.add("bad_shape", "windows", "Each opening time needs days, a start and an end.")
            return None
        days = window.get("days") or []
        if not days:
            n.add("required", "windows", "Each opening time needs at least one day.")
            ok = False
            continue
        if not all(isinstance(d, str) and d in DAYS for d in days):
            n.add("invalid_time", "windows", "Days are mon, tue, wed, thu, fri, sat or sun.")
            ok = False
            continue
        start = _minutes(window.get("start"), end=False)
        end = _minutes(window.get("end"), end=True)
        if start is None or end is None:
            n.add("invalid_time", "windows", "Times are written like 09:00 and 17:00.")
            ok = False
            continue
        if start >= end:
            n.add("invalid_time", "windows", "An opening time must end after it starts.")
            ok = False
            continue
        clean.append({"days": sorted({DAYS.index(d) for d in days}), "start": start, "end": end})
    return {"tz": tz, "windows": clean} if ok else None


def _clean_caller(n: _Node, ctx: Context) -> Optional[dict]:
    numbers = n.items("numbers", high=50, what="The list of numbers")
    if numbers is None:
        return None
    clean: list[str] = []
    for value in numbers:
        if not isinstance(value, str):
            n.add("bad_shape", "numbers", "Each number must be text.")
            return None
        if not _PREFIX_RE.match(value):
            n.add("invalid_number", "numbers",
                  "Write a full number like +16175550100, or the start of one like +1617.")
            return None
        if value not in clean:
            clean.append(value)
    return {"numbers": clean}


def _clean_forward(n: _Node, ctx: Context) -> Optional[dict]:
    ok = True
    numbers = n.items("numbers", high=10, what="The number to forward to")
    clean: list[str] = []
    if numbers is None:
        ok = False
    else:
        for value in numbers:
            if not isinstance(value, str):
                n.add("bad_shape", "numbers", "Each number must be text.")
                return None
            if policy.is_emergency(value):
                n.add("emergency_not_supported", "numbers",
                      "Emergency numbers can't be dialled from a flow.")
                ok = False
                continue
            if not _E164_RE.match(value):
                n.add("invalid_number", "numbers",
                      "Write the number in full, like +16175550100.")
                ok = False
                continue
            try:
                destination = policy.check_destination(
                    value, international_enabled=ctx.international_enabled)
            except PVError as exc:
                code = exc.code if exc.code == "emergency_not_supported" else "destination_not_allowed"
                n.add(code, "numbers",
                      "Emergency numbers can't be dialled from a flow."
                      if code == "emergency_not_supported" else exc.message)
                ok = False
                continue
            if destination.e164 not in clean:
                clean.append(destination.e164)

    ring = n.choice("ring", RINGS, "all", "How the numbers ring")
    timeout = n.whole("timeout", low=5, high=120, default=25, what="The ring time")
    record = n.flag("record", False, "Recording")
    announce = n.flag("announce_recording", True, "The recording announcement")

    caller_id = n.config.get("caller_id")
    if caller_id is not None:
        if not isinstance(caller_id, str):
            n.add("bad_shape", "caller_id", "The caller ID must be one of your numbers.")
            return None
        if not _PHONE_LIKE_RE.match(caller_id):
            n.add("invalid_number", "caller_id", "The caller ID must be one of your numbers.")
            ok = False
        elif normalize_did(caller_id) not in ctx.owned_numbers:
            n.add("number_not_owned", "caller_id",
                  "The caller ID must be a number assigned to your account.")
            ok = False
        else:
            caller_id = normalize_did(caller_id)

    if not ok or None in (ring, timeout, record, announce):
        return None
    return {"numbers": clean, "ring_all": ring == "all", "timeout": timeout,
            "caller_id": caller_id, "record": record, "announce": announce}


def _clean_message(n: _Node, ctx: Context) -> Optional[dict]:
    prompt = n.text("prompt", low=0, high=MAX_TEXT, what="The greeting")
    voice = n.choice("voice", VOICES, "default", "The voice")
    seconds = n.whole("max_seconds", low=5, high=600, default=120, what="The longest message")
    if None in (prompt, voice, seconds):
        return None
    return {"prompt": prompt.strip(), "voice": voice, "max_seconds": seconds}


def _clean_handoff(n: _Node, ctx: Context) -> Optional[dict]:
    url = n.url("url", "Your server's address")
    method = n.choice("method", METHODS, "POST", "The method")
    return None if url is None or method is None else {"url": url, "method": method}


def _clean_nothing(n: _Node, ctx: Context) -> Optional[dict]:
    return {}


_CLEANERS = {
    "start": _clean_nothing, "say": _clean_say, "play": _clean_play, "pause": _clean_pause,
    "menu": _clean_menu, "hours": _clean_hours, "caller": _clean_caller,
    "forward": _clean_forward, "message": _clean_message, "handoff": _clean_handoff,
    "hangup": _clean_nothing,
}


def validate(graph: Any, ctx: Context = Context()) -> Result:
    """Check a graph. Never raises for anything a customer can send."""
    result = Result()
    issues = result.issues

    if not isinstance(graph, dict):
        issues.append(issue("bad_shape", "The flow could not be read."))
        return result
    try:
        size = len(orjson.dumps(graph))
    except (TypeError, orjson.JSONEncodeError):
        issues.append(issue("bad_shape", "The flow could not be read."))
        return result
    if size > MAX_GRAPH_BYTES:
        issues.append(issue("too_large", "The flow is too large."))
        return result
    if graph.get("schema") != SCHEMA or isinstance(graph.get("schema"), bool):
        issues.append(issue("bad_shape", "The flow was made by a version of the builder "
                                         "this service does not know."))
        return result
    nodes, edges = graph.get("nodes"), graph.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        issues.append(issue("bad_shape", "The flow could not be read."))
        return result
    if len(nodes) > MAX_NODES:
        issues.append(issue("too_large", f"A flow can hold at most {MAX_NODES} blocks."))
        return result
    if len(edges) > MAX_EDGES:
        issues.append(issue("too_large", "The flow has too many connections."))
        return result
    viewport = graph.get("viewport")
    if viewport is not None and not (
            isinstance(viewport, dict)
            and all(isinstance(k, str) and _is_number(v) for k, v in viewport.items())
            and len(viewport) <= 8):
        issues.append(issue("bad_shape", "The flow could not be read.", field_name="viewport"))
    for key, value in graph.items():
        if key not in ("schema", "nodes", "edges", "viewport") and any(
                has_forbidden_characters(s) for s in _strings({key: value})):
            issues.append(issue("forbidden_characters",
                                "The flow contains characters that are not allowed."))
            break

    # --- blocks ---------------------------------------------------------------
    types: dict[str, str] = {}
    shape_ok = True
    for index, node in enumerate(nodes):
        node_id = node.get("id") if isinstance(node, dict) else None
        if not isinstance(node_id, str) or not NODE_ID_RE.match(node_id):
            issues.append(issue("bad_shape", f"Block {index + 1} could not be read."))
            shape_ok = False
            continue
        if node_id in types:
            issues.append(issue("bad_shape", "Two blocks share one id.", node_id))
            shape_ok = False
            continue
        node_type = node.get("type")
        if not isinstance(node_type, str) or node_type not in HANDLES:
            types[node_id] = ""
            issues.append(issue("unknown_type", "This kind of block is not known.", node_id))
            shape_ok = False
            continue
        types[node_id] = node_type

        for name in ("x", "y"):
            if node.get(name) is not None and not _is_number(node.get(name)):
                issues.append(issue("bad_shape", "The block's position could not be read.",
                                    node_id, name))
                shape_ok = False
        label = node.get("label")
        if label is not None:
            if not isinstance(label, str):
                issues.append(issue("bad_shape", "The block's name must be text.", node_id, "label"))
                shape_ok = False
            elif has_forbidden_characters(label):
                issues.append(issue("forbidden_characters",
                                    "The block's name contains characters that are not allowed.",
                                    node_id, "label"))
            elif len(label) > MAX_LABEL:
                issues.append(issue("too_long", f"A block's name can be at most {MAX_LABEL} "
                                                "characters.", node_id, "label"))
        config = node.get("config")
        if config is None:
            config = {}
        if not isinstance(config, dict):
            issues.append(issue("bad_shape", "The block's settings could not be read.", node_id))
            shape_ok = False
            continue
        for key, value in config.items():
            if any(has_forbidden_characters(s) for s in _strings({key: value})):
                issues.append(issue(
                    "forbidden_characters",
                    "This contains characters that are not allowed: "
                    "$ { } \\ ` | [ ] < > and line breaks.",
                    node_id, key if isinstance(key, str) and not has_forbidden_characters(key)
                    else None))
        for key, value in node.items():
            if key not in ("id", "type", "x", "y", "label", "config") and any(
                    has_forbidden_characters(s) for s in _strings({key: value})):
                issues.append(issue("forbidden_characters",
                                    "The block contains characters that are not allowed.", node_id))

        if node_type == "start" and node_id != START_ID:
            issues.append(issue("bad_shape", "The start block could not be read.", node_id))
            shape_ok = False
            continue
        if node_type != "start" and node_id == START_ID:
            issues.append(issue("bad_shape", "The start block could not be read.", node_id))
            shape_ok = False
            continue
        clean = _CLEANERS[node_type](_Node(node_id, config, issues), ctx)
        if clean is not None:
            result.nodes[node_id] = {"type": node_type, "config": clean}

    if shape_ok and types.get(START_ID) != "start":
        issues.append(issue("missing_start", "The flow has no start."))

    # --- connections ----------------------------------------------------------
    wiring: dict[str, dict[str, str]] = {}
    for edge in edges:
        if not (isinstance(edge, dict) and all(
                isinstance(edge.get(k), str) and len(edge[k]) <= 32
                for k in ("source", "handle", "target"))):
            issues.append(issue("bad_shape", "A connection could not be read."))
            continue
        source, handle, target = edge["source"], edge["handle"], edge["target"]
        if any(has_forbidden_characters(s) for s in _strings(edge)):
            issues.append(issue("forbidden_characters",
                                "A connection contains characters that are not allowed."))
            continue
        if not types.get(source):
            issues.append(issue("bad_edge", "A connection starts at a block that is not there."))
            continue
        if handle not in HANDLES[types[source]]:
            issues.append(issue("bad_edge", "A connection leaves this block in a way it "
                                            "does not have.", source, handle))
            continue
        if not types.get(target):
            issues.append(issue("bad_edge", "A connection leads to a block that is not there.",
                                source, handle))
            continue
        if target == START_ID:
            issues.append(issue("bad_edge", "Nothing can lead back to the start.", source, handle))
            continue
        if handle in wiring.get(source, {}):
            issues.append(issue("bad_edge", "Two connections leave this block the same way.",
                                source, handle))
            continue
        wiring.setdefault(source, {})[handle] = target
    result.wiring = wiring

    # --- the whole flow -------------------------------------------------------
    if types.get(START_ID) == "start":
        if "next" not in wiring.get(START_ID, {}):
            issues.append(issue("nothing_after_start", "Connect the start to a first block.",
                                START_ID))
        seen: list[str] = [START_ID]
        marked = {START_ID}
        position = 0
        while position < len(seen):
            for handle in HANDLES[types[seen[position]]]:
                target = wiring.get(seen[position], {}).get(handle)
                if target is not None and target not in marked:
                    marked.add(target)
                    seen.append(target)
            position += 1
        result.reachable = seen
        for node_id, node_type in types.items():
            if node_type and node_id not in marked:
                issues.append(issue("unreachable", "No path leads to this block, so it is "
                                                   "never used.", node_id, level="warning"))
        looping = _loop_without_wait(seen, types, wiring)
        if looping is not None:
            issues.append(issue(
                "loop_without_wait",
                "These blocks lead back to themselves without ever waiting for the caller. "
                "Put a key press, a forward or a message in the loop.", looping))
    return result


def _loop_without_wait(reachable: list[str], types: dict[str, str],
                       wiring: dict[str, dict[str, str]]) -> Optional[str]:
    """A block on a cycle that passes through no waiting block, or None."""
    passing = [n for n in reachable if types[n] not in WAITING_TYPES]
    allowed = set(passing)
    state: dict[str, int] = {}            # 1 = on the current path, 2 = done
    for root in passing:
        if root in state:
            continue
        stack = [(root, iter(sorted(wiring.get(root, {}).values())))]
        state[root] = 1
        while stack:
            node, targets = stack[-1]
            for target in targets:
                if target not in allowed:
                    continue
                if state.get(target) == 1:
                    return target
                if target not in state:
                    state[target] = 1
                    stack.append((target, iter(sorted(wiring.get(target, {}).values()))))
                    break
            else:
                state[node] = 2
                stack.pop()
    return None
