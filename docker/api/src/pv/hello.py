"""The hosted "hello" instruction document (the portal's first-call button).

``POST /v2/calls`` may name :func:`url_for` of the account as its ``url``: the
engine then fetches a fixed document from this API that says a sentence and
hangs up, so a developer can hear a first call before writing a server.

The URL addresses the API the way FreeSWITCH reaches it (``FS_API_BASE_URL``)
and carries the account SID and a signature over it. The route answers only a
request whose signature is right; it reads nothing and changes nothing.
"""
from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, Query
from fastapi.responses import Response

from auth.security import JWT_SECRET
from pv import ids
from pv.errors import PVError
from services.hosted_flows import fs_api_base_url

DOCUMENT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    "<Response>\n"
    "  <Say>Hello from Granite CRAG. Your first Programmable Voice call is working. "
    "Goodbye.</Say>\n"
    "  <Hangup/>\n"
    "</Response>\n"
)

router = APIRouter()


def _signature(account_sid: str) -> str:
    key = hashlib.sha256(b"pv-hello-document:" + JWT_SECRET.encode()).digest()
    return hmac.new(key, account_sid.encode(), hashlib.sha256).hexdigest()


def url_for(account_sid: str) -> str:
    """The hello document's URL for one account."""
    return f"{fs_api_base_url()}/v2/hello?account={account_sid}&sig={_signature(account_sid)}"


@router.api_route("/hello", methods=["GET", "POST"], include_in_schema=False)
async def hello_document(
    account: str = Query(""),
    sig: str = Query(""),
):
    if not ids.is_account_sid(account) or not hmac.compare_digest(
            sig.encode("utf-8", "replace"), _signature(account).encode()):
        raise PVError("unauthorized")
    return Response(content=DOCUMENT, media_type="text/xml")
