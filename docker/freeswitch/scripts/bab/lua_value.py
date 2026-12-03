"""Write a JSON-like value as a Lua literal (the helper's result file).

Ported from the Granite IVR engine (agent/granite_ivr/catalog.py `to_lua`). The call script loads
the file as text with an empty environment, so it can only ever be data. The output is ASCII:
every byte outside printable ASCII is written as a decimal escape, so a transcript in any
language survives byte for byte.
"""

import math
import re

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_KEYWORDS = frozenset(
    "and break do else elseif end false for function global goto if in local nil not or "
    "repeat return then true until while".split()
)


def lua_string(value: str) -> str:
    out = ['"']
    for byte in value.encode("utf-8", "replace"):
        char = chr(byte)
        if char in '"\\':
            out.append("\\" + char)
        elif 32 <= byte < 127:
            out.append(char)
        else:
            out.append(f"\\{byte:03d}")
    out.append('"')
    return "".join(out)


def to_lua(value: object) -> str:
    """A Lua literal for a JSON value. Object keys that are not identifiers use ["..."]."""
    if value is None:
        return "nil"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value) if math.isfinite(value) else "nil"
    if isinstance(value, str):
        return lua_string(value)
    if isinstance(value, (list, tuple)):
        return "{" + ", ".join(to_lua(item) for item in value) + "}"
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            name = str(key)
            if _IDENT.fullmatch(name) and name not in _KEYWORDS:
                parts.append(f"{name} = {to_lua(item)}")
            else:
                parts.append(f"[{lua_string(name)}] = {to_lua(item)}")
        return "{" + ", ".join(parts) + "}"
    raise TypeError(f"cannot write {type(value).__name__} as Lua")
