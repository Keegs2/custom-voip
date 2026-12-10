"""Where the engine fetches a flow's documents (contract F4).

Every URL is on the platform API base (``FS_API_BASE_URL``), absolute, written
by the server and signed: HMAC-SHA256 over the account SID, the flow id, the
version and the block, with a key derived from the JWT secret (its own label,
so a signature of the hello document is not one of these).
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Optional, Union

from auth.security import JWT_SECRET
from services.hosted_flows import fs_api_base_url

PATH_PREFIX = "/v2/flow-doc/"
FLOW_ID_RE = re.compile(r"^FL[0-9a-f]{32}\Z")
#: The version word of a number's start URL: whatever is live when it is fetched.
LIVE = "live"
START = "start"
EVENTS = ("digits", "dial", "recorded")


def new_flow_id() -> str:
    return "FL" + secrets.token_hex(16)


def is_flow_id(value: object) -> bool:
    return isinstance(value, str) and FLOW_ID_RE.match(value) is not None


def signature(account_sid: str, flow_id: str, version: Union[int, str], node: str) -> str:
    key = hashlib.sha256(b"pv-flow-document:" + JWT_SECRET.encode()).digest()
    message = f"{account_sid}:{flow_id}:{version}:{node}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def signature_ok(provided: str, account_sid: str, flow_id: str, version: Union[int, str],
                 node: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8", "replace"),
                               signature(account_sid, flow_id, version, node).encode())


def number_url(account_sid: str, flow_id: str) -> str:
    """What a number that runs the flow has as its voice URL. No version: the
    live one is chosen when a call arrives."""
    return (f"{fs_api_base_url()}{PATH_PREFIX}{flow_id}"
            f"?sig={signature(account_sid, flow_id, LIVE, START)}")


def call_url(account_sid: str, flow_id: str, version: int) -> str:
    """The voice URL of a call placed with the flow, pinned to a version
    (0 = the draft)."""
    return (f"{fs_api_base_url()}{PATH_PREFIX}{flow_id}/{int(version)}/{START}"
            f"?sig={signature(account_sid, flow_id, int(version), START)}")


def action_url(account_sid: str, flow_id: str, version: int, node: str,
               event: Optional[str] = None, attempt: int = 0) -> str:
    """Where the engine reports what happened at a block."""
    query = f"e={event}&a={int(attempt)}&" if event else ""
    return (f"{fs_api_base_url()}{PATH_PREFIX}{flow_id}/{int(version)}/{node}"
            f"?{query}sig={signature(account_sid, flow_id, int(version), node)}")


def is_flow_document_url(url: Optional[str]) -> bool:
    """True for any URL that names a flow document, on whatever base."""
    return bool(url) and PATH_PREFIX in url


def flow_id_in(url: Optional[str]) -> Optional[str]:
    """The flow id inside a flow document URL, or None."""
    if not url:
        return None
    _, sep, rest = url.partition(PATH_PREFIX)
    candidate = rest[:34]
    return candidate if sep and is_flow_id(candidate) else None
