"""Where a Programmable Voice call may go (contract K4, K6; owner decision 3).

The API-side twin of ``docker/freeswitch/scripts/lib/outbound_policy.lua``
(``is_emergency`` / ``check_nanp`` / ``check_destination``): the same rules,
applied when a call is created, before anything is queued. The engine applies
them again when the call leaves. Change the two together.

* Emergency and service short codes (N11, 933, 988) are never dialled: 911 is
  not offered on Programmable Voice.
* Premium-rate NANP (NPA 900, NXX 976) is always refused.
* NANP area codes outside the United States and Canada, and every non-NANP
  number, need the customer's ``international_calling_enabled``.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from pv.errors import PVError

PREMIUM_NPAS = frozenset({"900"})
PREMIUM_NXXS = frozenset({"976"})

#: NANP area codes outside the United States and Canada (billed as
#: international). US territories are part of the United States.
NON_US_CA_NPAS = frozenset({
    "242", "246", "264", "268", "284", "345", "441", "473", "649", "658", "664",
    "721", "758", "767", "784", "809", "829", "849", "868", "869", "876",
})

_NUMBER_RE = re.compile(r"^\+?([0-9]{1,20})\Z", re.ASCII)
_NANP_RE = re.compile(r"^[2-9][0-9]{2}[2-9][0-9]{6}\Z", re.ASCII)
_SERVICE_CODE_RE = re.compile(r"^(?:[2-9]11|933|988)\Z", re.ASCII)


class Destination(NamedTuple):
    e164: str    # "+" form, stored on the call
    dial: str    # what goes in the request URI toward the SBC
    nanp: bool


def digits_of(value: object) -> str | None:
    """The digits of ``+digits`` / ``digits``, or None for anything else."""
    if not isinstance(value, str):
        return None
    m = _NUMBER_RE.match(value.strip())
    return m.group(1) if m else None


def is_emergency(value: object) -> bool:
    """N11, 933 and 988: bare, with a leading ``1`` and with a leading ``+``."""
    digits = digits_of(value)
    if digits is None:
        return False
    if len(digits) == 4 and digits[0] == "1":
        digits = digits[1:]
    return _SERVICE_CODE_RE.match(digits) is not None


def to_nanp(value: object) -> str | None:
    """The ten digits of a NANP number (``NXXNXXXXXX``, with an optional
    leading ``1`` / ``+1``), or None."""
    digits = digits_of(value)
    if digits is None:
        return None
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    return digits if _NANP_RE.match(digits) else None


def check_destination(value: object, *, international_enabled: bool) -> Destination:
    """The destination a call may be placed to. Raises 422
    ``emergency_not_supported`` or ``destination_not_allowed``."""
    if is_emergency(value):
        raise PVError("emergency_not_supported")
    ten = to_nanp(value)
    if ten is not None:
        npa, nxx = ten[:3], ten[3:6]
        if npa[1:] == "11":
            raise PVError("destination_not_allowed", "Service codes cannot be called.")
        if npa in PREMIUM_NPAS or nxx in PREMIUM_NXXS:
            raise PVError("destination_not_allowed", "Premium-rate numbers cannot be called.")
        if npa in NON_US_CA_NPAS and international_enabled is not True:
            raise PVError("destination_not_allowed",
                          "International calling is not enabled for this account.")
        return Destination(e164="+1" + ten, dial=ten, nanp=True)
    digits = digits_of(value)
    if digits is None:
        raise PVError("destination_not_allowed", "'to' is not a phone number.")
    if international_enabled is not True:
        raise PVError("destination_not_allowed",
                      "International calling is not enabled for this account.")
    if not 8 <= len(digits) <= 15 or digits[0] in "01":
        raise PVError("destination_not_allowed", "'to' is not a valid E.164 number.")
    return Destination(e164="+" + digits, dial=digits, nanp=False)
