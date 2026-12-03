"""How values are SAID on a call — pure helpers used by the instruction text.

The model follows the system text literally, so anything the bot may read out
(opening hours, a call-back number) is written the way a person would say it,
not the way a database stores it.
"""
from __future__ import annotations

import datetime as _dt
import re

DAY_NAMES = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday",
             5: "Friday", 6: "Saturday", 7: "Sunday"}

_US_ZONES = {
    "America/New_York": "Eastern time",
    "America/Detroit": "Eastern time",
    "America/Chicago": "Central time",
    "America/Denver": "Mountain time",
    "America/Phoenix": "Arizona time",
    "America/Los_Angeles": "Pacific time",
    "America/Anchorage": "Alaska time",
    "Pacific/Honolulu": "Hawaii time",
    "America/Puerto_Rico": "Atlantic time",
}

_DIGIT_WORDS = "zero one two three four five six seven eight nine".split()


def spoken_time(hhmm: str) -> str:
    """``"09:00"`` -> ``"9 a.m."``, ``"17:30"`` -> ``"5:30 p.m."``,
    ``"12:00"`` -> ``"noon"``, ``"00:00"`` / ``"24:00"`` -> ``"midnight"``."""
    hours, minutes = (int(part) for part in hhmm.split(":"))
    if minutes == 0 and hours in (0, 24):
        return "midnight"
    if minutes == 0 and hours == 12:
        return "noon"
    suffix = "a.m." if hours < 12 or hours == 24 else "p.m."
    shown = hours % 12 or 12
    return f"{shown} {suffix}" if minutes == 0 else f"{shown}:{minutes:02d} {suffix}"


def spoken_zone(tz_name: str) -> str:
    if tz_name in _US_ZONES:
        return _US_ZONES[tz_name]
    city = tz_name.rsplit("/", 1)[-1].replace("_", " ")
    return f"{city} time"


def spoken_date(iso_date: str) -> str:
    """``"2026-12-25"`` -> ``"Friday, December 25, 2026"``."""
    d = _dt.date.fromisoformat(iso_date)
    return f"{DAY_NAMES[d.isoweekday()]}, {d.strftime('%B')} {d.day}, {d.year}"


def _day_span(days: list[int]) -> str:
    """Consecutive runs of ISO weekdays as words: [1,2,3,4,5,7] ->
    ``"Monday to Friday and Sunday"``."""
    runs: list[list[int]] = []
    for day in sorted(set(days)):
        if runs and day == runs[-1][-1] + 1:
            runs[-1].append(day)
        else:
            runs.append([day])
    parts = []
    for run in runs:
        if len(run) >= 3:
            parts.append(f"{DAY_NAMES[run[0]]} to {DAY_NAMES[run[-1]]}")
        else:
            parts.extend(DAY_NAMES[d] for d in run)
    return join_words(parts)


def join_words(parts: list[str], conjunction: str = "and") -> str:
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + f" {conjunction} " + parts[-1]


def spoken_hours(hours: dict) -> str:
    """A weekly schedule as one spoken sentence, days with the same times
    grouped: ``"Monday to Friday, 9 a.m. to 5 p.m.; Saturday, 10 a.m. to noon;
    closed on Sunday (Eastern time)."`` plus the holidays, if any."""
    by_day: dict[int, list[tuple[str, str]]] = {}
    for row in hours.get("weekly") or []:
        by_day.setdefault(int(row["day"]), []).append((row["open"], row["close"]))
    groups: dict[tuple, list[int]] = {}
    for day in range(1, 8):
        spans = tuple(sorted(by_day.get(day, [])))
        if spans:
            groups.setdefault(spans, []).append(day)
    pieces = []
    for spans, days in sorted(groups.items(), key=lambda item: item[1][0]):
        times = join_words([f"{spoken_time(o)} to {spoken_time(c)}" for o, c in spans])
        pieces.append(f"{_day_span(days)}, {times}")
    closed = [d for d in range(1, 8) if d not in by_day]
    if closed:
        pieces.append(f"closed on {_day_span(closed)}")
    sentence = "; ".join(pieces) if pieces else "no regular opening hours"
    sentence += f" ({spoken_zone(hours.get('time_zone') or 'UTC')})."
    holidays = sorted(set(hours.get("holidays") or []))
    if holidays:
        sentence += " Also closed on " + join_words([spoken_date(h) for h in holidays]) + "."
    return sentence


def spoken_phone(e164: str) -> str:
    """A NANP number digit by digit in its natural groups:
    ``"+16175550123"`` -> ``"six one seven, five five five, zero one two three"``."""
    digits = re.sub(r"\D", "", e164 or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        groups = [digits[:3], digits[3:6], digits[6:]]
    else:
        groups = [digits[i:i + 3] for i in range(0, len(digits), 3)]
    return ", ".join(" ".join(_DIGIT_WORDS[int(d)] for d in g) for g in groups if g)


def written_phone(e164: str) -> str:
    """``"+16175550123"`` -> ``"(617) 555-0123"`` (other numbers unchanged)."""
    digits = re.sub(r"\D", "", e164 or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return e164
