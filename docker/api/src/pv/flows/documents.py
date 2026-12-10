"""The document route the call engine fetches (contract F4).

``/v2/flow-doc/<FL…>`` (a number: the live version is chosen now) and
``/v2/flow-doc/<FL…>/<version>/<block>`` (everything after: the version the
call started on). The route carries no API credential; it answers only a
request that

* presents the ingest secret (``X-Ingest-Secret``: only the engine has it),
* carries the right signature for exactly this flow, version and block, and
* names, as ``AccountSid``, the customer the flow belongs to.

Any failure is the same 404. Once the request is trusted, a document that
cannot be built is the safe-failure document (200), never an error: the
caller hears an apology instead of silence.
"""
from __future__ import annotations

import hmac
import logging
from typing import Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import Response

from auth.ingest import INGEST_SECRET_HEADER, secret_matches
from pv import ids
from pv.errors import PVError
from pv.flows import graph as g, render, store, urls

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

#: The engine's requests are a handful of short form fields.
_MAX_BODY_BYTES = 16 * 1024


def _not_found() -> PVError:
    return PVError("not_found")


async def _fields(request: Request) -> dict[str, str]:
    """The engine's parameters: the form body of a POST, the query of a GET."""
    if request.method != "POST":
        return {k: v for k, v in request.query_params.items()}
    size = 0
    chunks = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_BODY_BYTES:
            raise _not_found()
        chunks.append(chunk)
    try:
        parsed = parse_qs(b"".join(chunks).decode("utf-8"), keep_blank_values=True,
                          max_num_fields=64)
    except (UnicodeDecodeError, ValueError):
        raise _not_found() from None
    return {k: v[0] for k, v in parsed.items()}


async def _serve(request: Request, flow_id: str, version: Optional[int], node: str) -> Response:
    if not secret_matches(request.headers.get(INGEST_SECRET_HEADER)):
        raise _not_found()
    if not urls.is_flow_id(flow_id) or not g.NODE_ID_RE.match(node):
        raise _not_found()
    found = await store.plan_for_document(flow_id, version)
    if found is None:
        raise _not_found()
    account_sid = found["account_sid"]
    sig = request.query_params.get("sig", "")
    if not urls.signature_ok(sig, account_sid, flow_id,
                             urls.LIVE if version is None else version, node):
        raise _not_found()
    fields = await _fields(request)
    claimed = fields.get("AccountSid", "")
    if not ids.is_account_sid(claimed) or not hmac.compare_digest(
            claimed.encode(), account_sid.encode()):
        raise _not_found()

    # From here on the request is the engine's, inside a call of this customer.
    pinned, plan = found["version"], found["plan"]
    if pinned is None or plan is None:
        logger.warning("Flow %s has nothing to run for version %s", flow_id, version)
        return Response(content=render.SAFE_FAILURE, media_type="text/xml")
    event = request.query_params.get("e")
    attempt = request.query_params.get("a", "0")
    report = render.Report(
        direction=fields.get("Direction", "inbound"),
        from_number=fields.get("From", ""),
        to_number=fields.get("To", ""),
        event=event if event in urls.EVENTS else None,
        attempt=int(attempt) if attempt.isascii() and attempt.isdigit() and len(attempt) <= 2 else 99,
        digits=fields.get("Digits", ""),
        dial_status=fields.get("DialCallStatus", ""),
    )
    try:
        if event is not None and event not in urls.EVENTS:
            raise render.RenderError("unknown event")
        document = render.document(
            plan, node, report,
            lambda block, what, n: urls.action_url(account_sid, flow_id, pinned, block, what, n))
    except render.RenderError as exc:
        logger.error("Flow %s version %s could not be rendered at %s: %s",
                     flow_id, pinned, node, exc)
        document = render.SAFE_FAILURE
    return Response(content=document, media_type="text/xml")


@router.api_route("/flow-doc/{flow_id}", methods=["GET", "POST"])
async def number_document(request: Request, flow_id: str):
    return await _serve(request, flow_id, None, urls.START)


@router.api_route("/flow-doc/{flow_id}/{version}/{node}", methods=["GET", "POST"])
async def call_document(request: Request, flow_id: str, version: str, node: str):
    if not (version.isascii() and version.isdigit() and len(version) <= 9):
        raise _not_found()
    return await _serve(request, flow_id, int(version), node)
