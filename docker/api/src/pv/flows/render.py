"""Plan + what the engine reports -> one instruction document (contract F4).
Pure.

A document is the chain of blocks from one block up to and including the
first one the call waits at (a key press, a forward, a recording, a hand-off,
the end). "Business hours" and "caller is" are decided here and emit nothing.

Only the instructions and attributes of contract F4 are written, and every
value is XML-escaped. Anything that cannot be rendered raises
:class:`RenderError`; the route answers the safe-failure document.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

from pv import policy
from pv.flows import graph as g
from pv.flows.urls import START

_HEADER = '<?xml version="1.0" encoding="UTF-8"?>\n'

SAFE_FAILURE = (
    _HEADER + "<Response>\n"
    "  <Say>We're sorry, this call can't be completed right now.</Say>\n"
    "  <Hangup/>\n"
    "</Response>\n"
)

RECORDING_NOTICE = "This call may be recorded."

#: More blocks than a flow can hold: a chain that long is a loop.
_MAX_CHAIN = g.MAX_NODES + 1


class RenderError(Exception):
    """The document cannot be built (unknown block, a plan this code does not
    understand, a value that is no longer allowed)."""


@dataclass(frozen=True)
class Report:
    """What the engine's request says."""
    direction: str = "inbound"
    from_number: str = ""
    to_number: str = ""
    event: Optional[str] = None          # digits | dial | recorded
    attempt: int = 0
    digits: str = ""
    dial_status: str = ""
    now: Optional[datetime] = None       # aware; defaults to the current time


#: (block id, event, attempt) -> the absolute, signed URL the engine reports to.
ActionUrl = Callable[[str, str, int], str]


def _attrs(**values) -> str:
    return "".join(f" {name}={quoteattr(str(value))}" for name, value in values.items()
                   if value is not None)


def _say(text: str, voice: str, indent: str = "  ") -> str:
    attrs = _attrs(voice=voice if voice in ("female", "male") else None)
    return f"{indent}<Say{attrs}>{escape(text)}</Say>\n"


def _other_party(report: Report) -> str:
    """The caller on an inbound call, the called number on a call the
    customer placed. E.164."""
    raw = report.from_number if report.direction == "inbound" else report.to_number
    digits = "".join(c for c in raw if c.isascii() and c.isdigit())
    if not digits:
        return ""
    ten = policy.to_nanp(digits)
    return "+1" + ten if ten else "+" + digits


def _is_open(node: dict, now: datetime) -> bool:
    try:
        local = now.astimezone(ZoneInfo(node["tz"]))
    except Exception as exc:  # noqa: BLE001
        raise RenderError("time zone") from exc
    minute = local.hour * 60 + local.minute
    return any(local.weekday() in w["days"] and w["start"] <= minute < w["end"]
               for w in node["windows"])


def _menu(node_id: str, node: dict, attempt: int, action_url: ActionUrl) -> str:
    attrs = _attrs(numDigits=1, finishOnKey="", timeout=node["timeout"],
                   actionOnEmptyResult="true",
                   action=action_url(node_id, "digits", attempt), method="POST")
    return f"  <Gather{attrs}>\n{_say(node['prompt'], node['voice'], '    ')}  </Gather>\n"


def _forward(node_id: str, node: dict, action_url: ActionUrl) -> str:
    numbers = node["numbers"]
    if not numbers or len(numbers) > 10 or any(
            policy.is_emergency(n) or not g._E164_RE.match(n) for n in numbers):
        raise RenderError("forward numbers")
    out = ""
    if node["record"] and node["announce"]:
        out += _say(RECORDING_NOTICE, "default")
    attrs = _attrs(timeout=node["timeout"], callerId=node.get("caller_id"),
                   record="true" if node["record"] else None,
                   ringAll="true" if node["ring_all"] else None,
                   action=action_url(node_id, "dial", 0), method="POST")
    inner = "".join(f"    <Number>{escape(n)}</Number>\n" for n in numbers)
    return out + f"  <Dial{attrs}>\n{inner}  </Dial>\n"


def _message(node_id: str, node: dict, action_url: ActionUrl) -> str:
    out = _say(node["prompt"], node["voice"]) if node["prompt"] else ""
    after = action_url(node_id, "recorded", 0)
    attrs = _attrs(maxLength=node["max_seconds"], playBeep="true", finishOnKey="#", timeout=5,
                   action=after, method="POST")
    # The engine reports to the action only when something was recorded. With
    # nothing recorded it runs the next instruction of this document, so the
    # same continuation follows as a redirect: the flow goes on either way.
    return (out + f"  <Record{attrs}/>\n"
            + f"  <Redirect{_attrs(method='POST')}>{escape(after)}</Redirect>\n")


def _public(url: str) -> str:
    if g.public_https_url(url) is not None:
        raise RenderError("address")
    return url


def _chain(plan: dict, node_id: Optional[str], report: Report, action_url: ActionUrl,
           now: datetime) -> str:
    """The instructions from ``node_id`` to the first block the call waits at."""
    nodes = plan["nodes"]
    out = ""
    for _ in range(_MAX_CHAIN):
        if node_id is None:
            return out + "  <Hangup/>\n"
        node = nodes.get(node_id)
        if node is None:
            raise RenderError("unknown block")
        kind = node["type"]
        if kind == "say":
            out += _say(node["text"], node["voice"])
            node_id = node["next"]
        elif kind == "play":
            out += f"  <Play>{escape(_public(node['url']))}</Play>\n"
            node_id = node["next"]
        elif kind == "pause":
            out += f"  <Pause{_attrs(length=node['seconds'])}/>\n"
            node_id = node["next"]
        elif kind == "hours":
            node_id = node["open"] if _is_open(node, now) else node["closed"]
        elif kind == "caller":
            other = _other_party(report)
            hit = bool(other) and any(other.startswith(n) for n in node["numbers"])
            node_id = node["match"] if hit else node["other"]
        elif kind == "menu":
            return out + _menu(node_id, node, 0, action_url)
        elif kind == "forward":
            return out + _forward(node_id, node, action_url)
        elif kind == "message":
            return out + _message(node_id, node, action_url)
        elif kind == "handoff":
            method = node["method"] if node["method"] in g.METHODS else "POST"
            return out + f"  <Redirect{_attrs(method=method)}>{escape(_public(node['url']))}</Redirect>\n"
        elif kind == "hangup":
            return out + "  <Hangup/>\n"
        else:
            raise RenderError("unknown kind of block")
    raise RenderError("the flow never waits")


def document(plan: dict, node_id: str, report: Report, action_url: ActionUrl) -> str:
    """The document for a request about ``node_id`` (``start`` = the beginning
    of the flow). Raises :class:`RenderError`."""
    try:
        return _HEADER + "<Response>\n" + _body(plan, node_id, report, action_url) + "</Response>\n"
    except RenderError:
        raise
    except Exception as exc:  # noqa: BLE001 — a plan this code cannot read is a render failure
        raise RenderError(type(exc).__name__) from exc


def _body(plan: dict, node_id: str, report: Report, action_url: ActionUrl) -> str:
    if not isinstance(plan, dict) or plan.get("plan") != 1:
        raise RenderError("unknown plan format")
    now = report.now or datetime.now(timezone.utc)
    if node_id == START:
        if report.event is not None:
            raise RenderError("the start reports nothing")
        return _chain(plan, plan["entry"], report, action_url, now)
    node = plan["nodes"].get(node_id)
    if node is None:
        raise RenderError("unknown block")
    kind, event = node["type"], report.event
    if event is None:
        return _chain(plan, node_id, report, action_url, now)
    if event == "digits" and kind == "menu":
        key = report.digits[:1]
        if key == "":
            target = node["timeout_to"]
        elif key in node["keys"]:
            return _chain(plan, node["keys"][key], report, action_url, now)
        else:
            target = node["invalid_to"]
        if target is not None:
            return _chain(plan, target, report, action_url, now)
        # Nothing wired for this: ask again, at most `repeat` times in a row.
        if 0 <= report.attempt < node["repeat"]:
            return _menu(node_id, node, report.attempt + 1, action_url)
        return "  <Hangup/>\n"
    if event == "dial" and kind == "forward":
        if report.dial_status == "completed":
            return "  <Hangup/>\n"
        return _chain(plan, node["unanswered"], report, action_url, now)
    if event == "recorded" and kind == "message":
        return _chain(plan, node["next"], report, action_url, now)
    raise RenderError("this block does not report that")
