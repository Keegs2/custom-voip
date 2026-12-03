"""FreeSWITCH mod_xml_curl gateway endpoints.

FreeSWITCH's mod_xml_curl POSTs to the API whenever it needs a dynamic XML
document for a binding. The gateway URL is configured in
``docker/freeswitch/conf/autoload_configs/xml_curl.conf.xml`` and bound to the
``directory`` section.

DIRECTORY (contract C1, docs/UNIFIED_REMEDIATION_CONTRACTS.md)
---------------------------------------------------------------
``POST /freeswitch/directory`` serves the softphone identity of every
provisioned extension:

* domain   ``customer_<customer_id>.voiceplatform.local``
* user id  the extension number
* password ``extensions.sip_password`` (never the voicemail PIN)

Auth: HTTP Basic, username ``freeswitch``, password = ``INGEST_SHARED_SECRET``
(xml_curl ``gateway-credentials`` + ``auth-scheme=basic``), compared in
constant time. The route is exempt from the JWT middleware.

CARRIER-GRADE CONTRACT — never return anything but HTTP 200 to mod_xml_curl.
Any other status makes mod_xml_curl log an ERROR on every call. Missing or
wrong credentials, an unknown user or domain, a disabled extension, a
suspended customer, a non-directory section and ANY internal error all answer
HTTP 200 with the canonical "not found" document — never a non-200, never a
hint about which of those it was.

The SIP password is read from the database for each request and is never
cached, logged or echoed anywhere else.
"""
import logging
import re
from typing import Optional
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Request, Response

from auth.ingest import basic_secret_matches, ingest_secret_configured
from db import database as db
from services import sip_credentials

logger = logging.getLogger(__name__)

router = APIRouter()

# Canonical FreeSWITCH "not found" document. Returning this with HTTP 200 tells
# mod_xml_curl there is no dynamic match WITHOUT logging an HTTP error.
FS_NOT_FOUND_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
    '<document type="freeswitch/xml">\n'
    '  <section name="result">\n'
    '    <result status="not found"/>\n'
    '  </section>\n'
    '</document>\n'
)

# mod_xml_curl expects text/xml.
_XML_MEDIA_TYPE = "text/xml; charset=utf-8"

#: HTTP Basic username FreeSWITCH presents (contract C1).
DIRECTORY_BASIC_USER = "freeswitch"

_DOMAIN_RE = re.compile(r"^customer_([0-9]{1,9})\.voiceplatform\.local\Z", re.ASCII)
_USER_RE = re.compile(r"^[0-9]{2,10}\Z", re.ASCII)

_logged_unconfigured = False


def _not_found_response() -> Response:
    """Return the canonical FS not-found document with HTTP 200 + text/xml."""
    return Response(
        content=FS_NOT_FOUND_XML,
        status_code=200,
        media_type=_XML_MEDIA_TYPE,
        headers={"Cache-Control": "no-store"},
    )


def _xml_response(body: str) -> Response:
    return Response(
        content=body,
        status_code=200,
        media_type=_XML_MEDIA_TYPE,
        headers={"Cache-Control": "no-store"},
    )


def _basic_auth_ok(request: Request) -> bool:
    """True iff the request carries ``Authorization: Basic`` for user
    ``freeswitch`` with the ingest secret as password (constant time).

    False when the secret is not configured (fail closed), the header is
    missing/malformed, or either part is wrong."""
    global _logged_unconfigured
    if not ingest_secret_configured():
        if not _logged_unconfigured:
            logger.error(
                "INGEST_SHARED_SECRET is unset or too short — the FreeSWITCH "
                "directory answers 'not found' for every request (fail closed)."
            )
            _logged_unconfigured = True
        return False
    return basic_secret_matches(request.headers.get("authorization"))


def _attr(value) -> str:
    """XML attribute value, quoted and escaped (& < > and both quote kinds)."""
    return quoteattr("" if value is None else str(value))


def render_domain_xml(domain: str, user_xml: str = "") -> str:
    """The directory document for ``domain`` (optionally with one user)."""
    return (
        '<document type="freeswitch/xml"><section name="directory">\n'
        f'  <domain name={_attr(domain)}>\n'
        f'{user_xml}'
        '  </domain>\n'
        '</section></document>\n'
    )


def render_user_xml(*, domain: str, extension: str, sip_password: str,
                    voicemail_pin: Optional[str], customer_id: int,
                    extension_id: int, display_name: str,
                    outbound_caller_id: Optional[str]) -> str:
    """The contract C1 user document. Every value is XML-escaped."""
    user_xml = (
        f'    <user id={_attr(extension)}>\n'
        '      <params>\n'
        f'        <param name="password" value={_attr(sip_password)}/>\n'
        f'        <param name="vm-password" value={_attr(voicemail_pin or "")}/>\n'
        # mod_verto grants a signed-in softphone ONLY the JSON-RPC methods named
        # here ("login" alone otherwise — every verto.invite is then refused with
        # -32601 "Invalid Method, Missing Method or Permission Denied").
        # "verto" covers the verto.* call methods (invite/answer/bye/modify/info);
        # no jsapi/fsapi permission is granted. Event channels: the customer's
        # own conference and presence channels only.
        '        <param name="jsonrpc-allowed-methods" value="verto"/>\n'
        '        <param name="jsonrpc-allowed-event-channels" value="conference,presence"/>\n'
        '      </params>\n'
        '      <variables>\n'
        '        <variable name="user_context" value="default"/>\n'
        f'        <variable name="customer_id" value={_attr(customer_id)}/>\n'
        f'        <variable name="customer_domain" value={_attr(domain)}/>\n'
        f'        <variable name="extension_id" value={_attr(extension_id)}/>\n'
        f'        <variable name="effective_caller_id_name" value={_attr(display_name)}/>\n'
        f'        <variable name="effective_caller_id_number" value={_attr(extension)}/>\n'
        f'        <variable name="outbound_caller_id_number" value={_attr(outbound_caller_id or "")}/>\n'
        '        <variable name="toll_allow" value="domestic"/>\n'
        '      </variables>\n'
        '    </user>\n'
    )
    return render_domain_xml(domain, user_xml)


async def _directory_document(form) -> Optional[str]:
    """Build the directory document for a mod_xml_curl request, or None for
    "not found"."""
    section = str(form.get("section") or "")
    if section != "directory":
        return None

    # Values are matched EXACTLY as sent (no trimming): anything that is not a
    # clean extension number / customer domain is "not found".
    user = str(form.get("user") or "")
    # A domain-only lookup may carry the domain in key_value
    # (tag_name=domain, key_name=name) instead of ``domain``.
    domain = str(form.get("domain") or "").lower()
    if not domain and str(form.get("tag_name") or "") == "domain":
        domain = str(form.get("key_value") or "").lower()

    m = _DOMAIN_RE.match(domain)
    if not m:
        return None
    customer_id = int(m.group(1))

    if not user:
        # FreeSWITCH asks for the domain itself: it exists iff the customer does.
        cust = await db.fetch_one(
            "SELECT id FROM customers WHERE id = $1::int AND status = 'active'",
            customer_id,
        )
        return render_domain_xml(domain) if cust else None

    if not _USER_RE.match(user):
        return None

    row = await db.fetch_one(
        """
        SELECT e.id, e.extension, e.sip_password, e.voicemail_pin,
               e.display_name, e.assigned_did,
               (inv.id IS NOT NULL) AS did_is_assigned
          FROM extensions e
          JOIN customers c ON c.id = e.customer_id
          LEFT JOIN did_inventory inv
                 ON inv.did = e.assigned_did
                AND inv.customer_id = e.customer_id
                AND inv.status = 'assigned'
         WHERE e.extension = $1::text
           AND e.customer_id = $2::int
           AND e.status = 'active'
           AND c.status = 'active'
        """,
        user, customer_id,
    )
    if not row:
        return None

    sip_password = row["sip_password"]
    if not sip_password or len(sip_password) < sip_credentials.MIN_SIP_PASSWORD_CHARS:
        # A row created before the backfill ran: give it a real password now
        # rather than ever falling back to the PIN.
        sip_password = await sip_credentials.ensure_sip_password(row["id"])
    if not sip_password:
        return None

    # The caller ID an extension may present on the PSTN is its assigned DID
    # ONLY while that number is still assigned to the customer in inventory.
    # Empty -> the telephony side rejects PSTN calls from this extension.
    outbound = row["assigned_did"] if (row["assigned_did"] and row["did_is_assigned"]) else ""

    return render_user_xml(
        domain=domain,
        extension=row["extension"],
        sip_password=sip_password,
        voicemail_pin=row["voicemail_pin"],
        customer_id=customer_id,
        extension_id=row["id"],
        display_name=row["display_name"] or row["extension"],
        outbound_caller_id=outbound,
    )


@router.post("/directory")
async def freeswitch_directory(request: Request) -> Response:
    """Directory binding — softphone identity (contract C1).

    Always HTTP 200. See the module docstring for the full rule set."""
    try:
        if not _basic_auth_ok(request):
            return _not_found_response()
        form = await request.form()
        document = await _directory_document(form)
        if document is None:
            return _not_found_response()
        return _xml_response(document)
    except Exception:  # noqa: BLE001 — never a non-200 to mod_xml_curl
        logger.exception("FreeSWITCH directory lookup failed")
        return _not_found_response()


@router.get("/directory")
async def freeswitch_directory_get(request: Request) -> Response:
    """mod_xml_curl uses POST; a GET never returns directory data."""
    return _not_found_response()


@router.post("/dialplan")
@router.get("/dialplan")
async def freeswitch_dialplan(request: Request) -> Response:
    """Dialplan binding. The dialplan is static XML; no dynamic dialplan is
    served. Returns not-found so FS uses local config."""
    return _not_found_response()


@router.post("/configuration")
@router.get("/configuration")
async def freeswitch_configuration(request: Request) -> Response:
    """Configuration binding. No dynamic module config is served via xml_curl.
    Returns not-found so FS uses its local autoload_configs."""
    return _not_found_response()


# Catch-all: any other section FreeSWITCH binds (languages, phrases, ...) must
# also get HTTP 200 + not-found, never a bare 404.
@router.post("/{section}")
@router.get("/{section}")
async def freeswitch_catch_all(section: str, request: Request) -> Response:
    """Fallback for any unmodeled xml_curl section. Always HTTP 200 +
    not-found so mod_xml_curl never logs an HTTP error."""
    return _not_found_response()
