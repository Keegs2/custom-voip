"""Pure validation of a bot draft (contract B3 limits, B4 ``/validate``).

``validate_bot(draft, ctx)`` returns every problem as an :class:`Issue`
(``field`` is a path such as ``answers.routes[0].target``). It never touches
the database: the caller loads the customer facts it needs into a
:class:`CustomerContext` first.

Two severities, decided by the issue code:

* **save-blocking** (:data:`SAVE_BLOCKING_CODES`) — wrong JSON types, unknown
  keys, over-long text, too many items, characters that are never allowed. A
  ``PUT`` with any of these is refused (422) and nothing is stored.
* everything else — a missing required answer, a route to an extension that
  does not exist, a malformed phone number … — is stored as a draft (autosave
  never loses input) and blocks only ``publish``.

Character rules: the same set as ``services.validators.validate_flow_text``
(``$ { } ` | [ ]``, CR, LF, NUL and other control characters are refused).
Long free text (instructions, facts, answers) may contain line breaks and
tabs. No customer text ever becomes a dial string: routes are addressed by id,
and every target is checked against a strict shape here and again by
FreeSWITCH.
"""
from __future__ import annotations

import datetime as _dt
import functools
import math
import re
from dataclasses import dataclass, field as dc_field
from typing import Any, Optional

from services import validators
from services.bots import molds, voices

# ---------------------------------------------------------------------------
# Limits (B3)
# ---------------------------------------------------------------------------
MAX_NAME = 80
MAX_ROUTES = 20
MAX_COLLECT_GROUPS = 10
MAX_COLLECT_FIELDS = 15
MAX_FAQ = 60
MAX_FAQ_QUESTION = 200
MAX_FAQ_ANSWER = 800
MAX_HAND_OFF_PHRASES = 30
MAX_HAND_OFF_PHRASE = 60
MAX_INSTRUCTIONS = 8000
MAX_GREETING = 300
MAX_LABEL = 40
MAX_COLLECT_LABEL = 60
MAX_CHOICES = 10
MAX_CHOICE = 40
MAX_WEEKLY_ROWS = 21
MAX_HOLIDAYS = 60
MAX_TIERS = 5
MAX_SHIFTS = 20
RING_SECONDS_MIN, RING_SECONDS_MAX, RING_SECONDS_DEFAULT = 5, 120, 25
TEMPERATURE_MIN, TEMPERATURE_MAX = 0.0, 2.0

ROUTE_ID_RE = re.compile(r"^[a-z0-9_]{1,24}\Z")
#: ``on_call`` is the special route id of B5 (the people on call now).
ON_CALL_ROUTE = "on_call"
RESERVED_ROUTE_IDS = frozenset({ON_CALL_ROUTE})
RESERVED_COLLECT_FIELD_ID = "urgent"

ROUTE_KEYS = frozenset({"id", "label", "kind", "target", "ring_seconds"})
COLLECT_FIELD_KEYS = frozenset({"id", "label", "type", "required", "choices"})
COLLECT_GROUP_KEYS = frozenset({"id", "label", "fields"})
DEVELOPER_KEYS = frozenset({
    "instructions", "greeting", "routes", "collect", "confirm_before_routing",
    "allow_interrupt", "hand_off_phrases", "temperature", "completion_webhook_url",
})

#: Codes that refuse a save (PUT 422). Everything else blocks publish only.
SAVE_BLOCKING_CODES = frozenset({
    "invalid_type", "unknown_field", "too_long", "too_many", "invalid_characters",
    "invalid_voice", "invalid_mold", "not_applicable",
})

_SINGLE_LINE_BAD = validators.FORBIDDEN_TEXT_CHARS
_MULTI_LINE_BAD = validators.FORBIDDEN_TEXT_CHARS - {"\n", "\r"}
_CONTROL_SINGLE = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_MULTI = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_E164_RE = re.compile(r"^\+[1-9][0-9]{6,14}\Z")
_NANP_RE = re.compile(r"^\+1([2-9][0-9]{2})([2-9][0-9]{2})([0-9]{4})\Z")
_INTL_RE = re.compile(r"^\+([2-9][0-9]{6,14})\Z")
# 2 to 6 digits: the call engine dials an extension of at most 6 digits
# (docker/freeswitch/scripts/lib/sanitize.lua `extension`), so a longer one
# could be saved here but would never ring.
_EXTENSION_RE = re.compile(r"^[0-9]{2,6}\Z", re.ASCII)
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}\Z")
_HHMM_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]\Z")


@dataclass(frozen=True)
class Issue:
    field: str
    code: str
    message: str

    def as_dict(self) -> dict:
        return {"field": self.field, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class CustomerContext:
    """The customer facts validation and compilation need (loaded by the caller)."""
    customer_id: int
    name: str = ""
    international_calling_enabled: bool = False
    #: the customer's ACTIVE extensions
    extensions: frozenset = frozenset()


@dataclass
class BotDraft:
    """What a bot is compiled from (one row of ``bots``)."""
    mold: str
    mode: str
    name: str
    voice: str
    answers: dict = dc_field(default_factory=dict)
    developer: Optional[dict] = None
    include_transcript: bool = False
    language: str = "en-US"


def blocks_save(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.code in SAVE_BLOCKING_CODES]


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------
class _Issues:
    def __init__(self) -> None:
        self.items: list[Issue] = []

    def add(self, path: str, code: str, message: str) -> None:
        self.items.append(Issue(path, code, message))


#: Public name for collecting issues outside this module (job validation).
IssueCollector = _Issues


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (_is_int(value) or isinstance(value, float)) and math.isfinite(value)


# ---------------------------------------------------------------------------
# Text, numbers, times
# ---------------------------------------------------------------------------
def check_text(out: _Issues, value: Any, path: str, label: str, *, max_len: int,
               required: bool = False, multiline: bool = False) -> Optional[str]:
    """Check one customer string. Returns the string when it is usable."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if required:
            out.add(path, "required", f"{label} is required.")
        return None
    if not isinstance(value, str):
        out.add(path, "invalid_type", f"{label} must be text.")
        return None
    if len(value) > max_len:
        out.add(path, "too_long", f"{label} is too long (at most {max_len} characters).")
    bad = sorted(set(value) & (_MULTI_LINE_BAD if multiline else _SINGLE_LINE_BAD))
    control = (_CONTROL_MULTI if multiline else _CONTROL_SINGLE).search(value)
    if bad or control:
        shown = " ".join(c for c in bad if c.isprintable())
        hint = " Write “dollars” instead of $." if "$" in bad else ""
        what = f"these characters: {shown}" if shown else "line breaks or control characters"
        out.add(path, "invalid_characters", f"{label} can't contain {what}.{hint}")
    return value


def valid_time_zone(name: Any) -> bool:
    return isinstance(name, str) and name in _time_zones()


@functools.lru_cache(maxsize=1)
def _time_zones() -> frozenset:
    import zoneinfo
    return frozenset(zoneinfo.available_timezones())


def _minutes(hhmm: str, *, allow_24: bool = False) -> Optional[int]:
    if allow_24 and hhmm == "24:00":
        return 24 * 60
    if not isinstance(hhmm, str) or not _HHMM_RE.match(hhmm):
        return None
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def check_time(out: _Issues, value: Any, path: str, label: str, *,
               allow_24: bool = False) -> Optional[int]:
    if not isinstance(value, str):
        out.add(path, "invalid_type" if value is not None else "required",
                f"{label} must be a time like 09:00.")
        return None
    minutes = _minutes(value, allow_24=allow_24)
    if minutes is None:
        out.add(path, "invalid_time", f"{label} must be a time like 09:00 (24-hour clock).")
    return minutes


def check_time_zone(out: _Issues, value: Any, path: str) -> None:
    if value is None or value == "":
        out.add(path, "required", "Choose a time zone.")
    elif not isinstance(value, str):
        out.add(path, "invalid_type", "The time zone must be text.")
    elif not valid_time_zone(value):
        out.add(path, "invalid_time_zone", "Choose a time zone from the list.")


def check_date(out: _Issues, value: Any, path: str) -> None:
    if not isinstance(value, str):
        out.add(path, "invalid_type", "Each date must be text like 2026-12-25.")
        return
    try:
        _dt.date.fromisoformat(value)
        ok = len(value) == 10
    except ValueError:
        ok = False
    if not ok:
        out.add(path, "invalid_date", f"“{value[:20]}” is not a date like 2026-12-25.")


def classify_destination(number: str, *, international: bool) -> Optional[tuple[str, str]]:
    """None when ``number`` may be dialled, else ``(code, message)``.

    NANP: ``+1NXXNXXXXXX``; never an N11 service code (911, 411 …), 900 or a
    976 exchange. Other countries only when the customer has international
    calling."""
    m = _NANP_RE.match(number)
    if m:
        npa, nxx = m.group(1), m.group(2)
        if npa[1:] == "11" or npa == "900" or nxx == "976":
            return ("number_not_allowed", "This number can't be used as a destination.")
        return None
    if _INTL_RE.match(number):
        if international:
            return None
        return ("international_not_enabled",
                "International numbers need international calling on your account.")
    return ("invalid_format", "Enter the number with its country code, like +16175550123.")


# ---------------------------------------------------------------------------
# Shared value shapes (B3)
# ---------------------------------------------------------------------------
def _unknown_keys(out: _Issues, value: dict, allowed: frozenset, path: str) -> None:
    for key in sorted(set(value) - allowed):
        out.add(f"{path}.{key}" if isinstance(key, str) else path, "unknown_field",
                f"“{str(key)[:40]}” is not a setting here.")


def check_route(out: _Issues, route: Any, path: str, ctx: CustomerContext,
                seen_ids: set) -> Optional[str]:
    """One route. Returns its id when it has a valid one."""
    if not isinstance(route, dict):
        out.add(path, "invalid_type", "Each destination must be an object.")
        return None
    _unknown_keys(out, route, ROUTE_KEYS, path)
    rid = route.get("id")
    good_id = None
    if not isinstance(rid, str) or not rid:
        out.add(f"{path}.id", "required" if rid in (None, "") else "invalid_type",
                "Each destination needs an id.")
    elif len(rid) > 24:
        out.add(f"{path}.id", "too_long", "A destination id is at most 24 characters.")
    elif not ROUTE_ID_RE.match(rid):
        out.add(f"{path}.id", "invalid_format",
                "A destination id may use only lower-case letters, digits and _.")
    elif rid in RESERVED_ROUTE_IDS:
        out.add(f"{path}.id", "reserved_id", f"“{rid}” is reserved. Choose another id.")
    elif rid in seen_ids:
        out.add(f"{path}.id", "duplicate_id", f"Another destination already uses the id “{rid}”.")
    else:
        seen_ids.add(rid)
        good_id = rid
    check_text(out, route.get("label"), f"{path}.label", "The destination name",
               max_len=MAX_LABEL, required=True)
    kind = route.get("kind")
    target = route.get("target")
    if kind not in ("extension", "number"):
        out.add(f"{path}.kind", "invalid_choice" if kind is not None else "required",
                "Choose an extension or a phone number.")
    if target is None or target == "":
        out.add(f"{path}.target", "required", "Enter the extension or phone number to ring.")
    elif not isinstance(target, str):
        out.add(f"{path}.target", "invalid_type", "The extension or number must be text.")
    elif len(target) > 20:
        out.add(f"{path}.target", "too_long", "That extension or number is too long.")
    elif kind == "extension":
        if not _EXTENSION_RE.match(target):
            out.add(f"{path}.target", "invalid_format", "An extension is 2 to 6 digits.")
        elif target not in ctx.extensions:
            out.add(f"{path}.target", "extension_not_found",
                    f"Extension {target} is not an active extension on this account.")
    elif kind == "number":
        problem = classify_destination(target, international=ctx.international_calling_enabled)
        if problem:
            out.add(f"{path}.target", *problem)
    ring = route.get("ring_seconds")
    if ring is not None and not (_is_int(ring) and RING_SECONDS_MIN <= ring <= RING_SECONDS_MAX):
        out.add(f"{path}.ring_seconds", "invalid_value" if _is_int(ring) else "invalid_type",
                f"Ring time must be {RING_SECONDS_MIN} to {RING_SECONDS_MAX} seconds.")
    return good_id


def check_routes(out: _Issues, value: Any, path: str, label: str, ctx: CustomerContext,
                 seen_ids: set, *, required: bool, min_items: int = 0,
                 max_items: int = MAX_ROUTES) -> list[str]:
    """A list of routes; returns the valid route ids."""
    if value is None:
        value = []
    if not isinstance(value, list):
        out.add(path, "invalid_type", f"{label} must be a list.")
        return []
    if len(value) > max_items:
        out.add(path, "too_many", f"{label}: at most {max_items}.")
    if len(value) < max(min_items, 1 if required else 0):
        out.add(path, "required" if not value else "too_few",
                f"{label}: add at least {max(min_items, 1)}.")
    ids = []
    for i, route in enumerate(value):
        rid = check_route(out, route, f"{path}[{i}]", ctx, seen_ids)
        if rid:
            ids.append(rid)
    return ids


def check_collect_field(out: _Issues, value: Any, path: str, seen: set) -> None:
    if not isinstance(value, dict):
        out.add(path, "invalid_type", "Each detail must be an object.")
        return
    _unknown_keys(out, value, COLLECT_FIELD_KEYS, path)
    fid = value.get("id")
    if not isinstance(fid, str) or not fid:
        out.add(f"{path}.id", "required" if fid in (None, "") else "invalid_type",
                "Each detail needs an id.")
    elif len(fid) > 24:
        out.add(f"{path}.id", "too_long", "A detail id is at most 24 characters.")
    elif not ROUTE_ID_RE.match(fid):
        out.add(f"{path}.id", "invalid_format",
                "A detail id may use only lower-case letters, digits and _.")
    elif fid in seen:
        out.add(f"{path}.id", "duplicate_id", f"Another detail already uses the id “{fid}”.")
    else:
        seen.add(fid)
    check_text(out, value.get("label"), f"{path}.label", "The detail's name",
               max_len=MAX_COLLECT_LABEL, required=True)
    ftype = value.get("type")
    if ftype not in molds.COLLECT_FIELD_TYPES:
        out.add(f"{path}.type", "invalid_choice" if ftype is not None else "required",
                "Choose what kind of detail this is.")
    req = value.get("required")
    if req is not None and not isinstance(req, bool):
        out.add(f"{path}.required", "invalid_type", "“Required” must be yes or no.")
    choices = value.get("choices")
    if ftype == "choice":
        if not isinstance(choices, list):
            out.add(f"{path}.choices", "invalid_type" if choices is not None else "required",
                    "List the choices the caller can pick from.")
        else:
            if len(choices) > MAX_CHOICES:
                out.add(f"{path}.choices", "too_many", f"At most {MAX_CHOICES} choices.")
            if len(choices) < 2:
                out.add(f"{path}.choices", "too_few", "Give at least two choices.")
            for j, choice in enumerate(choices):
                check_text(out, choice, f"{path}.choices[{j}]", "A choice",
                           max_len=MAX_CHOICE, required=True)
    elif choices not in (None, []):
        out.add(f"{path}.choices", "not_applicable", "Only a choice detail has choices.")


def check_collect_fields(out: _Issues, value: Any, path: str, label: str, *,
                         required: bool, min_items: int = 1,
                         max_items: int = MAX_COLLECT_FIELDS) -> None:
    if value is None:
        value = []
    if not isinstance(value, list):
        out.add(path, "invalid_type", f"{label} must be a list.")
        return
    if len(value) > max_items:
        out.add(path, "too_many", f"{label}: at most {max_items}.")
    if required and len(value) < min_items:
        out.add(path, "required" if not value else "too_few",
                f"{label}: add at least {min_items}.")
    seen: set = set()
    for i, item in enumerate(value):
        check_collect_field(out, item, f"{path}[{i}]", seen)


def check_collect_groups(out: _Issues, value: Any, path: str) -> None:
    """Developer-mode ``collect``: a list of ``{id, label, fields}`` groups."""
    if value is None:
        return
    if not isinstance(value, list):
        out.add(path, "invalid_type", "Details to collect must be a list.")
        return
    if len(value) > MAX_COLLECT_GROUPS:
        out.add(path, "too_many", f"At most {MAX_COLLECT_GROUPS} groups of details.")
    seen: set = set()
    for i, group in enumerate(value):
        gpath = f"{path}[{i}]"
        if not isinstance(group, dict):
            out.add(gpath, "invalid_type", "Each group must be an object.")
            continue
        _unknown_keys(out, group, COLLECT_GROUP_KEYS, gpath)
        gid = group.get("id")
        if not isinstance(gid, str) or not ROUTE_ID_RE.match(gid or ""):
            out.add(f"{gpath}.id", "invalid_format" if gid else "required",
                    "A group id may use only lower-case letters, digits and _ (at most 24).")
        elif gid in seen:
            out.add(f"{gpath}.id", "duplicate_id", f"Another group already uses the id “{gid}”.")
        else:
            seen.add(gid)
        check_text(out, group.get("label"), f"{gpath}.label", "The group's name",
                   max_len=MAX_LABEL, required=True)
        check_collect_fields(out, group.get("fields"), f"{gpath}.fields", "Details",
                             required=True)


def check_hours(out: _Issues, value: Any, path: str, *, required: bool) -> None:
    if value is None:
        if required:
            out.add(path, "required", "Add your opening hours.")
        return
    if not isinstance(value, dict):
        out.add(path, "invalid_type", "Opening hours must be an object.")
        return
    _unknown_keys(out, value, frozenset({"time_zone", "weekly", "holidays"}), path)
    check_time_zone(out, value.get("time_zone"), f"{path}.time_zone")
    weekly = value.get("weekly")
    if not isinstance(weekly, list):
        out.add(f"{path}.weekly", "invalid_type" if weekly is not None else "required",
                "Add at least one day of opening hours.")
        weekly = []
    elif not weekly:
        out.add(f"{path}.weekly", "required", "Add at least one day of opening hours.")
    if len(weekly) > MAX_WEEKLY_ROWS:
        out.add(f"{path}.weekly", "too_many", f"At most {MAX_WEEKLY_ROWS} rows.")
    spans: dict[int, list[tuple[int, int, int]]] = {}
    for i, row in enumerate(weekly):
        rpath = f"{path}.weekly[{i}]"
        if not isinstance(row, dict):
            out.add(rpath, "invalid_type", "Each row must be an object.")
            continue
        _unknown_keys(out, row, frozenset({"day", "open", "close"}), rpath)
        day = row.get("day")
        if not (_is_int(day) and 1 <= day <= 7):
            out.add(f"{rpath}.day", "invalid_value" if _is_int(day) else "invalid_type",
                    "Day must be 1 (Monday) to 7 (Sunday).")
            day = None
        start = check_time(out, row.get("open"), f"{rpath}.open", "Opening time")
        end = check_time(out, row.get("close"), f"{rpath}.close", "Closing time", allow_24=True)
        if start is not None and end is not None and end <= start:
            out.add(f"{rpath}.close", "invalid_time", "Closing time must be after opening time.")
        elif day is not None and start is not None and end is not None:
            spans.setdefault(day, []).append((start, end, i))
    for day, rows in spans.items():
        rows.sort()
        for (s1, e1, _), (s2, _e2, j) in zip(rows, rows[1:]):
            if s2 < e1:
                out.add(f"{path}.weekly[{j}]", "invalid_time",
                        "These hours overlap another row for the same day.")
    holidays = value.get("holidays")
    if holidays is not None:
        check_holidays(out, holidays, f"{path}.holidays")


def check_holidays(out: _Issues, value: Any, path: str) -> None:
    if not isinstance(value, list):
        out.add(path, "invalid_type", "Holidays must be a list of dates.")
        return
    if len(value) > MAX_HOLIDAYS:
        out.add(path, "too_many", f"At most {MAX_HOLIDAYS} holidays.")
    for i, day in enumerate(value):
        check_date(out, day, f"{path}[{i}]")


def check_roster(out: _Issues, value: Any, path: str, route_ids: set) -> None:
    if value is None:
        out.add(path, "required", "Set up who is on call.")
        return
    if not isinstance(value, dict):
        out.add(path, "invalid_type", "The on-call roster must be an object.")
        return
    _unknown_keys(out, value, frozenset({"time_zone", "tiers", "shifts"}), path)
    check_time_zone(out, value.get("time_zone"), f"{path}.time_zone")

    def route_list(ids: Any, ipath: str) -> None:
        if not isinstance(ids, list):
            out.add(ipath, "invalid_type", "Choose the people to ring.")
            return
        if not ids:
            out.add(ipath, "required", "Choose at least one person to ring.")
        if len(ids) > MAX_ROUTES:
            out.add(ipath, "too_many", f"At most {MAX_ROUTES} people.")
        for k, rid in enumerate(ids):
            if not isinstance(rid, str):
                out.add(f"{ipath}[{k}]", "invalid_type", "Choose a person from the list.")
            elif rid not in route_ids:
                out.add(f"{ipath}[{k}]", "unknown_route",
                        f"“{rid[:24]}” is not one of your on-call people.")
        if len(set(x for x in ids if isinstance(x, str))) != len(ids):
            out.add(ipath, "duplicate_id", "Each person appears once.")

    tiers = value.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        out.add(f"{path}.tiers", "invalid_type" if tiers not in (None, []) else "required",
                "Add at least one group of people to ring.")
        tiers = tiers if isinstance(tiers, list) else []
    if len(tiers) > MAX_TIERS:
        out.add(f"{path}.tiers", "too_many", f"At most {MAX_TIERS} groups.")
    for i, tier in enumerate(tiers):
        tpath = f"{path}.tiers[{i}]"
        if not isinstance(tier, dict):
            out.add(tpath, "invalid_type", "Each group must be an object.")
            continue
        _unknown_keys(out, tier, frozenset({"label", "route_ids", "ring_seconds"}), tpath)
        check_text(out, tier.get("label"), f"{tpath}.label", "The group's name",
                   max_len=MAX_LABEL, required=True)
        route_list(tier.get("route_ids"), f"{tpath}.route_ids")
        ring = tier.get("ring_seconds")
        if ring is not None and not (_is_int(ring) and RING_SECONDS_MIN <= ring <= RING_SECONDS_MAX):
            out.add(f"{tpath}.ring_seconds", "invalid_value",
                    f"Ring time must be {RING_SECONDS_MIN} to {RING_SECONDS_MAX} seconds.")

    shifts = value.get("shifts")
    if shifts is None:
        shifts = []
    if not isinstance(shifts, list):
        out.add(f"{path}.shifts", "invalid_type", "Shifts must be a list.")
        shifts = []
    if len(shifts) > MAX_SHIFTS:
        out.add(f"{path}.shifts", "too_many", f"At most {MAX_SHIFTS} shifts.")
    for i, shift in enumerate(shifts):
        spath = f"{path}.shifts[{i}]"
        if not isinstance(shift, dict):
            out.add(spath, "invalid_type", "Each shift must be an object.")
            continue
        _unknown_keys(out, shift, frozenset({"days", "start", "end", "tier_route_ids"}), spath)
        days = shift.get("days")
        if (not isinstance(days, list) or not days
                or not all(_is_int(d) and 1 <= d <= 7 for d in days)
                or len(set(days)) != len(days)):
            out.add(f"{spath}.days", "invalid_value",
                    "Choose the days of this shift (1 = Monday … 7 = Sunday).")
        start = check_time(out, shift.get("start"), f"{spath}.start", "Start time")
        end = check_time(out, shift.get("end"), f"{spath}.end", "End time", allow_24=True)
        if start is not None and end is not None and start == end:
            out.add(f"{spath}.end", "invalid_time", "A shift must start and end at different times.")
        tiers_ids = shift.get("tier_route_ids")
        if not isinstance(tiers_ids, list) or not tiers_ids:
            out.add(f"{spath}.tier_route_ids", "required" if not tiers_ids else "invalid_type",
                    "Choose who to ring during this shift.")
            continue
        if len(tiers_ids) > MAX_TIERS:
            out.add(f"{spath}.tier_route_ids", "too_many", f"At most {MAX_TIERS} groups.")
        for k, ids in enumerate(tiers_ids):
            route_list(ids, f"{spath}.tier_route_ids[{k}]")


def check_faq_list(out: _Issues, value: Any, path: str, *, required: bool,
                   max_items: int = MAX_FAQ) -> None:
    if value is None:
        value = []
    if not isinstance(value, list):
        out.add(path, "invalid_type", "Questions and answers must be a list.")
        return
    if len(value) > max_items:
        out.add(path, "too_many", f"At most {max_items} questions.")
    if required and not value:
        out.add(path, "required", "Add at least one question and answer.")
    for i, entry in enumerate(value):
        epath = f"{path}[{i}]"
        if not isinstance(entry, dict):
            out.add(epath, "invalid_type", "Each entry must be an object.")
            continue
        _unknown_keys(out, entry, frozenset({"question", "answer"}), epath)
        check_text(out, entry.get("question"), f"{epath}.question", "The question",
                   max_len=MAX_FAQ_QUESTION, required=True)
        check_text(out, entry.get("answer"), f"{epath}.answer", "The answer",
                   max_len=MAX_FAQ_ANSWER, required=True, multiline=True)


# ---------------------------------------------------------------------------
# Guided answers — driven by the mold's field definitions
# ---------------------------------------------------------------------------
def _route_fields(mold_id: str) -> list[str]:
    return [fid for fid, f in molds.mold_fields(mold_id).items() if f["type"] == "routes"]


def _field_required(mold_id: str, fdef: dict, answers: dict) -> bool:
    """A field's own ``required``, plus the cross-field rules."""
    if fdef["id"] == "message_fields" and "take_messages" in molds.mold_fields(mold_id):
        return answers.get("take_messages") is not False
    return bool(fdef["required"])


def check_value(out: _Issues, fdef: dict, value: Any, path: str, ctx: CustomerContext,
                *, required: bool, seen_route_ids: set) -> list[str]:
    """Check one answer against its field definition. Returns route ids it defines."""
    ftype, label = fdef["type"], fdef["label"]
    max_len = fdef.get("max_length") or 300
    if ftype in ("text", "long_text"):
        check_text(out, value, path, label, max_len=max_len, required=required,
                   multiline=ftype == "long_text")
    elif ftype == "phone":
        text = check_text(out, value, path, label, max_len=20, required=required)
        if text is not None and not _E164_RE.match(text):
            out.add(path, "invalid_format", f"{label}: enter the number with its country code, "
                                            "like +16175550123.")
    elif ftype == "email":
        text = check_text(out, value, path, label, max_len=254, required=required)
        if text is not None and not _EMAIL_RE.match(text):
            out.add(path, "invalid_format", f"{label} is not an email address.")
    elif ftype == "choice":
        allowed = [o["value"] for o in fdef.get("options") or []]
        if value is None or value == "":
            if required:
                out.add(path, "required", f"Choose {label.lower()}.")
        elif not isinstance(value, str):
            out.add(path, "invalid_type", f"{label} must be one of the choices.")
        elif value not in allowed:
            out.add(path, "invalid_choice", f"{label} must be one of the choices.")
    elif ftype == "yes_no":
        if value is None:
            if required:
                out.add(path, "required", f"{label}: choose yes or no.")
        elif not isinstance(value, bool):
            out.add(path, "invalid_type", f"{label} must be yes or no.")
    elif ftype == "time_zone":
        if value is not None or required:
            check_time_zone(out, value, path)
    elif ftype == "hours":
        check_hours(out, value, path, required=required)
    elif ftype == "holidays":
        if value is not None:
            check_holidays(out, value, path)
    elif ftype == "routes":
        return check_routes(out, value, path, label, ctx, seen_route_ids, required=required,
                            min_items=fdef.get("min_items") or 0,
                            max_items=fdef.get("max_items") or MAX_ROUTES)
    elif ftype == "faq_list":
        check_faq_list(out, value, path, required=required,
                       max_items=fdef.get("max_items") or MAX_FAQ)
    elif ftype == "collect_fields":
        check_collect_fields(out, value, path, label, required=required,
                             min_items=fdef.get("min_items") or 1,
                             max_items=fdef.get("max_items") or MAX_COLLECT_FIELDS)
        # The After hours and On call bots record "urgent" themselves (the
        # compiler adds that detail); a customer detail with the same id would
        # silently replace it.
        if isinstance(value, list):
            for n, item in enumerate(value):
                if isinstance(item, dict) and item.get("id") == RESERVED_COLLECT_FIELD_ID:
                    out.add(f"{path}[{n}].id", "reserved_id",
                            "“urgent” is reserved: the bot records that itself. Choose another id.")
    elif ftype == "list":
        if value is None:
            value = []
        if not isinstance(value, list):
            out.add(path, "invalid_type", f"{label} must be a list.")
            return []
        if fdef.get("max_items") and len(value) > fdef["max_items"]:
            out.add(path, "too_many", f"{label}: at most {fdef['max_items']}.")
        if required and len(value) < (fdef.get("min_items") or 1):
            out.add(path, "required", f"{label}: add at least {fdef.get('min_items') or 1}.")
        for i, item in enumerate(value):
            check_value(out, fdef["item"], item, f"{path}[{i}]", ctx, required=True,
                        seen_route_ids=seen_route_ids)
    # on_call_roster is checked after every route field is known.
    return []


def check_answers(out: _Issues, mold_id: str, answers: Any, ctx: CustomerContext) -> None:
    fields = molds.mold_fields(mold_id)
    if not isinstance(answers, dict):
        out.add("answers", "invalid_type", "Answers must be an object.")
        return
    for key in sorted(set(answers) - set(fields), key=str):
        out.add(f"answers.{key}", "unknown_field", f"“{str(key)[:40]}” is not a question of this bot.")
    seen_route_ids: set = set()
    route_ids: dict[str, list[str]] = {}
    for fid, fdef in fields.items():
        required = _field_required(mold_id, fdef, answers)
        ids = check_value(out, fdef, answers.get(fid), f"answers.{fid}", ctx,
                          required=required, seen_route_ids=seen_route_ids)
        if fdef["type"] == "routes":
            route_ids[fid] = ids
    for fid, fdef in fields.items():
        if fdef["type"] == "on_call_roster":
            people = set(route_ids.get("people", []))
            check_roster(out, answers.get(fid), f"answers.{fid}", people)


# ---------------------------------------------------------------------------
# Developer mode
# ---------------------------------------------------------------------------
def check_developer(out: _Issues, dev: Any, ctx: CustomerContext) -> None:
    path = "developer"
    if dev is None:
        out.add(path, "required", "A custom bot needs its instructions.")
        return
    if not isinstance(dev, dict):
        out.add(path, "invalid_type", "Developer settings must be an object.")
        return
    _unknown_keys(out, dev, DEVELOPER_KEYS, path)
    check_text(out, dev.get("instructions"), f"{path}.instructions", "Instructions",
               max_len=MAX_INSTRUCTIONS, required=True, multiline=True)
    check_text(out, dev.get("greeting"), f"{path}.greeting", "Greeting", max_len=MAX_GREETING)
    check_routes(out, dev.get("routes"), f"{path}.routes", "Destinations", ctx, set(),
                 required=False)
    check_collect_groups(out, dev.get("collect"), f"{path}.collect")
    for key in ("confirm_before_routing", "allow_interrupt"):
        if dev.get(key) is not None and not isinstance(dev.get(key), bool):
            out.add(f"{path}.{key}", "invalid_type", "Must be true or false.")
    phrases = dev.get("hand_off_phrases")
    if phrases is not None:
        if not isinstance(phrases, list):
            out.add(f"{path}.hand_off_phrases", "invalid_type", "Hand-off phrases must be a list.")
        else:
            if len(phrases) > MAX_HAND_OFF_PHRASES:
                out.add(f"{path}.hand_off_phrases", "too_many",
                        f"At most {MAX_HAND_OFF_PHRASES} hand-off phrases.")
            for i, phrase in enumerate(phrases):
                check_text(out, phrase, f"{path}.hand_off_phrases[{i}]", "A hand-off phrase",
                           max_len=MAX_HAND_OFF_PHRASE, required=True)
    temp = dev.get("temperature")
    if temp is not None:
        if not _is_number(temp):
            out.add(f"{path}.temperature", "invalid_type", "Temperature must be a number or empty.")
        elif not TEMPERATURE_MIN <= float(temp) <= TEMPERATURE_MAX:
            out.add(f"{path}.temperature", "invalid_value",
                    f"Temperature must be between {TEMPERATURE_MIN:g} and {TEMPERATURE_MAX:g}.")
    url = dev.get("completion_webhook_url")
    if url not in (None, ""):
        check_webhook_url(out, url, f"{path}.completion_webhook_url")


def check_webhook_url(out: _Issues, url: Any, path: str) -> None:
    if not isinstance(url, str):
        out.add(path, "invalid_type", "The webhook URL must be text.")
        return
    if len(url) > validators.MAX_URL_LENGTH:
        out.add(path, "too_long", "The webhook URL is too long.")
        return
    try:
        clean = validators.validate_callback_url(url, "The webhook URL", required=True)
        from services import hosted_flows
        hosted_flows.assert_public_customer_url(clean, "The webhook URL")
    except validators.UnsafeValueError as exc:
        out.add(path, "invalid_url", str(exc).rstrip(".") + ".")
        return
    if not clean.lower().startswith("https://"):
        out.add(path, "invalid_url", "The webhook URL must start with https://.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def validate_bot(draft: BotDraft, ctx: CustomerContext) -> list[Issue]:
    """Every problem with ``draft``, in a stable order. Never raises."""
    out = _Issues()
    check_text(out, draft.name, "name", "Name", max_len=MAX_NAME, required=True)
    if not voices.is_voice(draft.voice):
        out.add("voice", "invalid_voice", "Choose one of the listed voices.")
    if draft.mode == "developer":
        if draft.mold != molds.CUSTOM_MOLD:
            out.add("mold", "invalid_mold", "Developer mode is for custom bots only.")
        if draft.answers:
            out.add("answers", "not_applicable", "A custom bot has no guided answers.")
        check_developer(out, draft.developer, ctx)
    elif draft.mode == "guided":
        if draft.mold not in molds.MOLDS:
            out.add("mold", "invalid_mold", "Choose one of the listed bots.")
            return out.items
        if draft.developer is not None:
            out.add("developer", "not_applicable", "Only a custom bot has developer settings.")
        check_answers(out, draft.mold, draft.answers, ctx)
    else:
        out.add("mode", "invalid_mold", "Mode must be guided or developer.")
    if not isinstance(draft.include_transcript, bool):
        out.add("include_transcript", "invalid_type", "Must be true or false.")
    return out.items
