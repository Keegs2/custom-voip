"""Hosted call flows: where FreeSWITCH fetches them (C3) and what a flow may
contain before it is rendered to TwiML (C4).

C3 — ``FS_API_BASE_URL`` is the base FreeSWITCH uses to reach this API. The API
writes ``<FS_API_BASE_URL>/ivr/webhook/<flow_id>`` into ``api_dids.voice_url``
for a hosted flow. There is no ``http://api:8000`` literal any more; rows that
still carry it are rewritten once at startup (:func:`rewrite_legacy_webhook_urls`).

C4 — the flow JSON a customer builds is rendered to TwiML that FreeSWITCH
executes. :func:`validate_flow_config` applies the same character rules the
telephony sanitizer applies, when the flow is saved AND again immediately
before it is rendered.
"""
from __future__ import annotations

import copy
import ipaddress
import logging
import os
import re
from typing import Any, Optional

from db import database as db
from services.number_ownership import normalize_did
from services.validators import (
    UnsafeValueError, validate_callback_url, validate_flow_text,
)

logger = logging.getLogger(__name__)

#: Literal the API wrote before C3. Rewritten at startup; never written again.
LEGACY_WEBHOOK_PREFIX = "http://api:8000/ivr/webhook/"

_DEFAULT_FS_API_BASE_URL = "http://127.0.0.1:8088"


def fs_api_base_url() -> str:
    """``FS_API_BASE_URL`` without a trailing slash (validated; falls back to
    the all-in-one default when unset or malformed)."""
    raw = (os.getenv("FS_API_BASE_URL") or "").strip().rstrip("/")
    if not raw:
        return _DEFAULT_FS_API_BASE_URL
    try:
        return validate_callback_url(raw, "FS_API_BASE_URL", required=True) or _DEFAULT_FS_API_BASE_URL
    except UnsafeValueError:
        logger.error("FS_API_BASE_URL is not a valid http(s) URL; using %s",
                     _DEFAULT_FS_API_BASE_URL)
        return _DEFAULT_FS_API_BASE_URL


def ivr_webhook_url(flow_id: int) -> str:
    """The voice_url of hosted flow ``flow_id``."""
    return f"{fs_api_base_url()}/ivr/webhook/{int(flow_id)}"


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def hosted_webhook_like_patterns() -> list[str]:
    """LIKE patterns (escaped) matching a hosted-flow voice_url: the current
    base and the legacy literal."""
    return [
        _like_escape(f"{fs_api_base_url()}/ivr/webhook/") + "%",
        _like_escape(LEGACY_WEBHOOK_PREFIX) + "%",
    ]


def is_internal_url(url: Optional[str]) -> bool:
    """True when ``url`` addresses this API the way FreeSWITCH does (the base of
    C3, or the legacy literal). Only these receive ``X-Ingest-Secret``."""
    if not url:
        return False
    base = fs_api_base_url()
    return (url == base or url.startswith(base + "/") or url.startswith(base + "?")
            or url.startswith("http://api:8000/") or url == "http://api:8000")


_HOSTED_FLOW_URL_RE = re.compile(r"/ivr/webhook/(\d+)\Z")


def hosted_flow_id(url: Optional[str]) -> Optional[int]:
    """The flow id of an internal hosted-flow voice_url, or None."""
    if not url or not is_internal_url(url):
        return None
    m = _HOSTED_FLOW_URL_RE.search(url)
    return int(m.group(1)) if m else None


def _host_is_private(hostname: str) -> bool:
    h = (hostname or "").strip().lower().rstrip(".")
    if not h:
        return True
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False  # a DNS name: resolved (and re-checked) on the telephony side
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified)


def assert_public_customer_url(url: Optional[str], field: str = "url") -> None:
    """A tenant-supplied webhook URL may not address this API's internal base
    (it would be fetched with the ingest secret attached) nor a loopback /
    private / link-local host. Raises :class:`UnsafeValueError`."""
    if not url:
        return
    if is_internal_url(url):
        raise UnsafeValueError(f"{field} must not point at the platform's internal address")
    from urllib.parse import urlsplit
    if _host_is_private(urlsplit(url).hostname or ""):
        raise UnsafeValueError(f"{field} must be a public address")


async def rewrite_legacy_webhook_urls() -> int:
    """Startup, idempotent: repoint ``http://api:8000/ivr/webhook/<id>`` rows at
    ``<FS_API_BASE_URL>/ivr/webhook/<id>``. Returns the number of rows changed."""
    base = fs_api_base_url()
    if f"{base}/ivr/webhook/" == LEGACY_WEBHOOK_PREFIX:
        return 0
    result = await db.execute(
        """
        UPDATE api_dids
           SET voice_url = $1::text || substr(voice_url, $2::int)
         WHERE voice_url LIKE $3::text
        """,
        f"{base}/ivr/webhook/",
        len(LEGACY_WEBHOOK_PREFIX) + 1,
        _like_escape(LEGACY_WEBHOOK_PREFIX) + "%",
    )
    try:
        count = int(str(result).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        count = 0
    return count


# ---------------------------------------------------------------------------
# C4 — hosted-flow JSON validation
# ---------------------------------------------------------------------------

class FlowValidationError(UnsafeValueError):
    """A hosted flow contains a value that may not be rendered to TwiML."""


MAX_FLOW_NODES = 500
MAX_FLOW_DEPTH = 12
MAX_ATTR_LEN = 512

_NODE_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}\Z")
_BRANCH_KEY_RE = re.compile(r"^[A-Za-z0-9*#_\-]{1,16}\Z")
_DIAL_NUMBER_RE = re.compile(r"^\+?[0-9]{2,15}\Z", re.ASCII)
_CALLER_ID_RE = re.compile(r"^\+?[0-9]{7,15}\Z", re.ASCII)
_SIP_URI_RE = re.compile(
    r"^sip:[A-Za-z0-9_.+\-]{1,64}@([A-Za-z0-9.\-]{1,253})(?::([0-9]{1,5}))?\Z", re.ASCII)
_RELATIVE_URL_RE = re.compile(r"^/[A-Za-z0-9/_\-.?=&%:+~]*\Z", re.ASCII)
_REASON_RE = re.compile(r"^[A-Za-z\-]{1,32}\Z", re.ASCII)
_METHOD_RE = re.compile(r"^(GET|POST)\Z", re.IGNORECASE)

#: node type -> the config attributes ivr._node_to_xml renders as XML attributes
RENDERED_ATTRS: dict[str, tuple[str, ...]] = {
    "say": ("voice", "language", "loop"),
    "play": ("loop",),
    "dial": ("timeout", "callerId", "record", "action", "method", "timeLimit", "hangupOnStar"),
    "gather": ("numDigits", "timeout", "finishOnKey", "input"),
    "pause": ("length",),
    "redirect": ("method",),
    "record": ("maxLength", "action", "method", "timeout", "transcribe", "playBeep",
               "finishOnKey"),
    "reject": ("reason",),
    "conference": ("muted", "startConferenceOnEnter", "endConferenceOnExit", "beep",
                   "waitUrl", "maxParticipants", "record", "video", "waitForModerator"),
}
_URL_ATTRS = frozenset({"action", "waitUrl"})


def _fail(path: str, message: str) -> "FlowValidationError":
    return FlowValidationError(f"{path}: {message}")


def _check_text(value: Any, path: str, *, max_len: int = MAX_ATTR_LEN) -> None:
    if value is None or isinstance(value, bool) or isinstance(value, (int, float)):
        return
    if not isinstance(value, str):
        raise _fail(path, "must be text")
    try:
        validate_flow_text(value, "value", max_len=max_len)
    except UnsafeValueError as e:
        raise _fail(path, str(e).replace("value ", "", 1))


def _check_url(value: Any, path: str, *, https_only: bool = False) -> None:
    """An absolute http(s) URL (https only for media) or a relative path back
    to this API. The internal base of C3 is always allowed."""
    if value is None or value == "":
        return
    if not isinstance(value, str):
        raise _fail(path, "must be a URL")
    if _RELATIVE_URL_RE.match(value):
        return
    try:
        validate_callback_url(value, "url", required=True)
    except UnsafeValueError as e:
        raise _fail(path, str(e).replace("url ", "", 1))
    if is_internal_url(value):
        return
    if https_only and not value.startswith("https://"):
        raise _fail(path, "must be an https:// URL")


def _check_sip(value: Any, path: str) -> None:
    if not isinstance(value, str):
        raise _fail(path, "must be a sip: address")
    m = _SIP_URI_RE.match(value)
    if not m:
        raise _fail(path, "must be sip:user@host[:port]")
    if m.group(2) and not (0 < int(m.group(2)) < 65536):
        raise _fail(path, "has an invalid port")
    if _host_is_private(m.group(1)):
        raise _fail(path, "must address a public host")


def _validate_node(node: Any, path: str, depth: int, counter: list[int],
                   owned: Optional[set[str]]) -> None:
    if depth > MAX_FLOW_DEPTH:
        raise _fail(path, f"flow is nested too deeply (max {MAX_FLOW_DEPTH})")
    if not isinstance(node, dict):
        raise _fail(path, "each step must be an object")
    counter[0] += 1
    if counter[0] > MAX_FLOW_NODES:
        raise _fail(path, f"flow has too many steps (max {MAX_FLOW_NODES})")

    ntype = node.get("type", "")
    if not isinstance(ntype, str):
        raise _fail(path, "type must be text")
    ntype = ntype.lower()
    config = node.get("config", {})
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise _fail(path, "config must be an object")

    node_id = node.get("id")
    if ntype == "gather" and node_id not in (None, ""):
        # The id is rendered into the Gather action URL.
        if not isinstance(node_id, str) or not _NODE_ID_RE.match(node_id):
            raise _fail(f"{path}.id", "may contain only letters, digits, _ . -")

    for attr in RENDERED_ATTRS.get(ntype, ()):
        value = config.get(attr)
        apath = f"{path}.config.{attr}"
        if attr in _URL_ATTRS:
            _check_url(value, apath)
        elif attr == "method":
            if value not in (None, "") and not (isinstance(value, str) and _METHOD_RE.match(value)):
                raise _fail(apath, "must be GET or POST")
        elif attr == "reason":
            if value not in (None, "") and not (isinstance(value, str) and _REASON_RE.match(value)):
                raise _fail(apath, "is not a valid reject reason")
        elif attr == "callerId":
            if value not in (None, ""):
                if not isinstance(value, str) or not _CALLER_ID_RE.match(value):
                    raise _fail(apath, "must be a phone number")
                if owned is not None and normalize_did(value) not in owned:
                    raise _fail(apath, "must be a number assigned to this account")
        else:
            _check_text(value, apath)

    if ntype == "say":
        _check_text(config.get("text"), f"{path}.config.text", max_len=4000)
    elif ntype == "play":
        _check_url(config.get("url"), f"{path}.config.url", https_only=True)
    elif ntype == "redirect":
        _check_url(config.get("url"), f"{path}.config.url")
    elif ntype == "dial":
        number = config.get("number")
        if number not in (None, ""):
            if not isinstance(number, str) or not _DIAL_NUMBER_RE.match(number):
                raise _fail(f"{path}.config.number", "must be digits (optionally starting with +)")
        sip = config.get("sip")
        if sip not in (None, ""):
            _check_sip(sip, f"{path}.config.sip")
    elif ntype == "conference":
        for key in ("room", "name", "roomName", "text"):
            _check_text(config.get(key), f"{path}.config.{key}", max_len=128)

    prompt = node.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, list):
            raise _fail(f"{path}.prompt", "must be a list")
        for i, child in enumerate(prompt):
            _validate_node(child, f"{path}.prompt[{i}]", depth + 1, counter, owned)

    branches = node.get("branches")
    if branches is not None:
        if not isinstance(branches, dict):
            raise _fail(f"{path}.branches", "must be an object")
        for key, children in branches.items():
            if not isinstance(key, str) or not _BRANCH_KEY_RE.match(key):
                raise _fail(f"{path}.branches", "has an invalid branch key")
            if children is None:
                continue
            if not isinstance(children, list):
                raise _fail(f"{path}.branches.{key}", "must be a list")
            for i, child in enumerate(children):
                _validate_node(child, f"{path}.branches.{key}[{i}]", depth + 1, counter, owned)


def validate_flow_config(flow_config: Any, owned_numbers: Optional[set[str]] = None) -> None:
    """Validate a hosted flow (the ``{"nodes": [...]}`` tree) against C4.

    ``owned_numbers`` (normalized E.164) enables the caller-ID ownership rule:
    a ``<Dial callerId>`` must be a number the flow's customer owns. Pass None
    to check shape and characters only. Raises :class:`FlowValidationError`.
    """
    if not isinstance(flow_config, dict):
        raise FlowValidationError("flow_config must be an object")
    nodes = flow_config.get("nodes", [])
    if nodes is None:
        return
    if not isinstance(nodes, list):
        raise FlowValidationError("flow_config.nodes must be a list")
    counter = [0]
    for i, node in enumerate(nodes):
        _validate_node(node, f"nodes[{i}]", 1, counter, owned_numbers)


def _strip_unowned(node: Any, owned: set[str]) -> None:
    if not isinstance(node, dict):
        return
    config = node.get("config")
    if isinstance(config, dict) and str(node.get("type", "")).lower() == "dial":
        cid = config.get("callerId")
        if cid and normalize_did(str(cid)) not in owned:
            config.pop("callerId", None)
    for child in node.get("prompt") or []:
        _strip_unowned(child, owned)
    branches = node.get("branches")
    if isinstance(branches, dict):
        for children in branches.values():
            for child in children or []:
                _strip_unowned(child, owned)


def strip_unowned_caller_ids(flow_config: dict, owned_numbers: set[str]) -> dict:
    """Render-time caller-ID rule: return a copy of the flow with every
    ``<Dial callerId>`` the customer does not own REMOVED, so the telephony
    side falls back to the customer's own API number for that call."""
    out = copy.deepcopy(flow_config)
    for node in out.get("nodes") or []:
        _strip_unowned(node, owned_numbers)
    return out
