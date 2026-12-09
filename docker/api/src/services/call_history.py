"""The softphone's call history: a user's own calls, seen from their side.

``cdrs.direction`` is the direction of the call relative to the PLATFORM (what
billing, reporting and the exports mean by it), and one extension-to-extension
call is ONE row (the caller's leg; ``log-b-leg`` is off): FreeSWITCH's own
``direction`` variable is ``inbound`` there, for the caller and the callee
alike. So the stored column cannot say whether the signed-in user placed or
received a call. This module derives that per user, at read time, from who the
user is in the row — it never writes to ``cdrs``:

* the user's extension (or its assigned number) is the CALLER  -> ``outbound``
* the user's extension (or its assigned number) is the CALLED party -> ``inbound``
* an inbound call the user's phone did not answer -> ``missed``

Everything here is a pure function (no DB, no FastAPI) so it is unit-testable.

Examples (extension 101, assigned number +16175550101)::

    caller_id=101  destination=102            -> outbound, remote 102
    caller_id=102  destination=101            -> inbound,  remote 102
    caller_id=101  destination=+15085551234   -> outbound, remote +15085551234
    caller_id=+15085551234 destination=6175550101 -> inbound, remote +15085551234
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional


def canonical(value: Any) -> str:
    """A comparable form of an extension or a phone number.

    ``+16175550101`` / ``16175550101`` / ``6175550101`` -> ``6175550101``;
    an extension (``101``) and anything else is returned as its digits (or the
    trimmed text when it has none), so two spellings of one party compare equal.
    """
    if value is None:
        return ""
    text = str(value).strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return text
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits


def number_variants(value: Any) -> list[str]:
    """Every spelling a party may be stored under in ``cdrs.caller_id`` /
    ``cdrs.destination`` (the SQL pre-filter; :func:`derive_entry` decides)."""
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    key = canonical(text)
    variants = {text, key}
    if len(key) == 10 and key.isdigit():
        variants.update({f"1{key}", f"+1{key}"})
    return sorted(variants)


def own_keys(extension: Any, assigned_did: Any) -> frozenset[str]:
    """The canonical identities of one softphone: its extension and number."""
    return frozenset(k for k in (canonical(extension), canonical(assigned_did)) if k)


def _bridged(row: Mapping[str, Any]) -> Optional[bool]:
    """Whether the call was connected to another party's phone.

    ``bridge_uuid`` is the peer leg's id; the ingest stores the call's own id
    there when no bridge happened. None = the row cannot say (no value).
    """
    bridge = row.get("bridge_uuid")
    if not bridge:
        return None
    return str(bridge) != str(row.get("uuid"))


def derive_entry(
    row: Mapping[str, Any],
    mine: Iterable[str],
    names: Mapping[str, str],
) -> Optional[dict]:
    """One history entry from the signed-in user's side, or None when the user
    is neither party of the row.

    ``mine``  — :func:`own_keys` of the user's softphone.
    ``names`` — canonical extension / number -> display name, for the customer.
    """
    mine = frozenset(mine)
    caller = canonical(row.get("caller_id"))
    called = canonical(row.get("destination"))

    # The caller side wins: a call I placed is outbound even when it came back
    # to me (my own number, a forward to myself).
    if caller and caller in mine:
        direction, remote_raw, remote_key = "outbound", row.get("destination"), called
    elif called and called in mine:
        direction, remote_raw, remote_key = "inbound", row.get("caller_id"), caller
    else:
        return None

    talk_seconds = int((row.get("billable_ms") or 0) // 1000)
    if direction == "outbound":
        answered = talk_seconds > 0
    else:
        bridged = _bridged(row)
        # Answered by voicemail (talk time, but never bridged to my phone) is
        # a call I missed. A row without bridge information falls back to
        # talk time.
        answered = talk_seconds > 0 if bridged is None else (bridged and talk_seconds > 0)

    return {
        "uuid": row.get("uuid"),
        "direction": direction,
        "missed": direction == "inbound" and not answered,
        "answered": answered,
        "remote_number": str(remote_raw) if remote_raw is not None else "",
        "remote_name": names.get(remote_key) if remote_key else None,
        "duration_seconds": talk_seconds if answered else 0,
        "hangup_cause": row.get("hangup_cause"),
        "start_time": row.get("start_time"),
    }
