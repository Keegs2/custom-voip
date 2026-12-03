"""Which numbers the demo will dial.

``POST /v1/calls`` is public and paid with free test tokens, so this module is
the toll-fraud guard: United States and Canada only, never an emergency or
service code, never a premium, toll-free or non-geographic number. The ESL
driver adds its allow-list on top (``EslDriver.validate_destination``).
"""
from __future__ import annotations

import re

from ..contracts import DestinationRejected

_INPUT = re.compile(r"^\+?[0-9 ().\-]{1,32}\Z")
_NANP_NATIONAL = re.compile(r"^([2-9][0-9]{2})([2-9][0-9]{2})([0-9]{4})\Z")

#: Dialled as three digits, with or without a country code in front.
_EMERGENCY = frozenset({"911", "933", "988", "112"})

_TOLL_FREE = frozenset(
    {"800", "822", "833", "844", "855", "866", "877", "880", "881", "882",
     "883", "884", "885", "886", "887", "888", "889"}
)

#: Personal-communication, carrier-specific and government codes: no fixed
#: place, no predictable price.
_NON_GEOGRAPHIC = frozenset(
    {"500", "521", "522", "523", "524", "525", "526", "527", "528", "529",
     "532", "533", "535", "538", "542", "543", "544", "545", "546", "547",
     "549", "550", "552", "553", "554", "556", "558", "566", "569", "577",
     "578", "588", "589", "600", "622", "633", "644", "655", "677", "688",
     "700", "710"}
)

#: Countries that share +1 with the United States and Canada. They are
#: international destinations at international prices, and the classic
#: targets of call-back fraud.
_OTHER_NANP_COUNTRIES = frozenset(
    {"242", "246", "264", "268", "284", "345", "441", "473", "649", "658",
     "664", "721", "758", "767", "784", "809", "829", "849", "868", "869",
     "876"}
)


def _is_n11(code: str) -> bool:
    return len(code) == 3 and code[0] in "23456789" and code[1:] == "11"


def canonical_nanp(to: object) -> str:
    """Return ``+1NXXNXXXXXX`` or raise ``DestinationRejected``.

    Accepts E.164, and the same number written as 10 or 11 digits with the
    usual separators. Anything else is refused, never guessed at.
    """
    text = to.strip(" ") if isinstance(to, str) else ""
    if not _INPUT.match(text):
        raise DestinationRejected("invalid_number", "The number must be in E.164 form, for example +16175550123.")
    has_plus = text.startswith("+")
    digits = re.sub(r"[^0-9]", "", text)

    if digits in _EMERGENCY:
        raise DestinationRejected("emergency", "Emergency numbers cannot be called from this demo.")
    if not has_plus and digits.startswith("011"):
        raise DestinationRejected("international", "Only numbers in the United States and Canada can be called.")
    if has_plus and not digits.startswith("1"):
        if 8 <= len(digits) <= 15:
            raise DestinationRejected("international", "Only numbers in the United States and Canada can be called.")
        raise DestinationRejected("invalid_number", "The number is not a valid E.164 number.")

    if digits.startswith("1") and (has_plus or len(digits) != 10):
        national = digits[1:]
    else:
        national = digits

    if national in _EMERGENCY or national.startswith("911"):
        raise DestinationRejected("emergency", "Emergency numbers cannot be called from this demo.")
    if _is_n11(national):
        raise DestinationRejected("not_allowed", "Three-digit service codes cannot be called.")

    match = _NANP_NATIONAL.match(national)
    if not match:
        raise DestinationRejected("invalid_number", "The number is not a valid United States or Canada number.")
    area, exchange, line = match.groups()

    if _is_n11(area):
        raise DestinationRejected("invalid_number", "The number is not a valid United States or Canada number.")
    if area == "900" or exchange == "976" or (exchange == "555" and line == "1212"):
        raise DestinationRejected("premium", "Premium-rate and directory numbers cannot be called.")
    if area in _TOLL_FREE:
        raise DestinationRejected("not_allowed", "Toll-free numbers cannot be called from this demo.")
    if area in _NON_GEOGRAPHIC:
        raise DestinationRejected("not_allowed", "Non-geographic numbers cannot be called from this demo.")
    if area in _OTHER_NANP_COUNTRIES:
        raise DestinationRejected("international", "Only numbers in the United States and Canada can be called.")
    if _is_n11(exchange):
        raise DestinationRejected("not_allowed", "Service-code exchanges cannot be called.")

    return f"+1{area}{exchange}{line}"
