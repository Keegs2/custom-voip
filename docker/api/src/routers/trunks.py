"""SIP Trunk management endpoints.

Supports call path packages for managing concurrent call capacity per trunk.
CPS (call setup rate) is managed separately via cps_tiers.

Multi-tenant contract (mirrors routers/api_dids.py):
  - Reads are tenant-scoped: non-admins (customer_filter not None) only ever see
    their own customer's trunks; admins (customer_filter None) are unrestricted.
  - Cross-tenant / missing resources return 404 (never 403) so existence is not
    leaked across tenants.
  - Provisioning / billing-affecting writes (create, capacity/CPS/enabled update,
    call-path assignment, DID assignment) are admin-only (require_admin).
  - Auth-IP management (add/remove IPs) is documented customer self-service, so
    trunk OWNERS may do it, scoped to their own trunk.
"""
import ipaddress
import logging
import os
import re
from fastapi import APIRouter, HTTPException, Depends, Response
from pydantic import BaseModel, field_validator
from typing import Optional, List
from db import database as db
from db import redis_client as cache
from auth.dependencies import get_customer_filter, require_admin
from services import number_ownership

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_owned_trunk(trunk_id: int, customer_filter: int | None) -> dict:
    """Fetch a trunk enforcing tenant isolation via one indexed PK lookup. 404 if
    it does not exist OR belongs to another customer (do not leak existence
    cross-tenant). Used to gate every sub-resource (ips/dids/stats) by parent."""
    row = await db.fetch_one(
        "SELECT id, customer_id FROM sip_trunks WHERE id = $1",
        trunk_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Trunk not found")
    if customer_filter is not None and row["customer_id"] != customer_filter:
        raise HTTPException(status_code=404, detail="Trunk not found")
    return dict(row)


class TrunkCreate(BaseModel):
    customer_id: int
    trunk_name: str
    max_channels: int
    cps_limit: int = 5
    auth_type: str = "ip"  # ip, credential, both
    tech_prefix: Optional[str] = None


class TrunkUpdate(BaseModel):
    trunk_name: Optional[str] = None
    max_channels: Optional[int] = None
    cps_limit: Optional[int] = None
    enabled: Optional[bool] = None


#: trunk_auth_ips.description is VARCHAR(100) (02_schema_core.sql).
TRUNK_IP_DESCRIPTION_MAX = 100
#: Widest ranges a trunk may authenticate from (contract C6).
TRUNK_IP_MIN_PREFIX_V4 = 24
TRUNK_IP_MIN_PREFIX_V6 = 64

#: Environment variables that hold one of the platform's own addresses.
_PLATFORM_IP_ENV = (
    "EXTERNAL_SIP_IP", "EXTERNAL_RTP_IP", "TURN_EXTERNAL_IP", "TURN_HOST",
    "SBC_PROXY_IP", "SBC_PROXY_IP_FAILOVER", "SBC_INTERNAL_IP", "FREESWITCH_IP",
    "FREESWITCH_ESL_HOST",
)


def platform_networks() -> list:
    """The platform's own address ranges: ``PLATFORM_IP_RANGES`` (comma list of
    addresses / CIDRs) plus every address the environment names for the SBC,
    media server and TURN. A customer trunk may never authenticate from one."""
    nets = []
    raw = [p.strip() for p in (os.getenv("PLATFORM_IP_RANGES") or "").split(",")]
    raw += [(os.getenv(name) or "").strip() for name in _PLATFORM_IP_ENV]
    for item in raw:
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


def parse_trunk_ip(value: str):
    """Parse and validate a trunk authentication source (contract C6).

    Accepts ONE IPv4/IPv6 address, or a CIDR no wider than /24 (IPv4) / /64
    (IPv6). Refuses private, loopback, link-local, multicast, reserved and
    unspecified ranges and the platform's own ranges. Returns the
    ``ipaddress`` network; raises ``ValueError`` with a customer-readable
    message."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError("Enter an IP address, for example 203.0.113.10.")
    if "%" in text:
        raise ValueError("Enter the IPv6 address without a %zone suffix.")
    try:
        net = ipaddress.ip_network(text, strict=True)
    except ValueError:
        if "/" in text:
            raise ValueError(
                "That is not a valid range. Use the network address, for example "
                "203.0.113.0/24."
            ) from None
        raise ValueError(
            "That is not a valid IP address. Use an IPv4 address such as "
            "203.0.113.10 or an IPv6 address such as 2001:db8::10."
        ) from None
    min_prefix = TRUNK_IP_MIN_PREFIX_V4 if net.version == 4 else TRUNK_IP_MIN_PREFIX_V6
    if net.prefixlen < min_prefix:
        raise ValueError(
            f"That range is too wide. The widest range allowed is /{min_prefix}."
        )
    first, last = net.network_address, net.broadcast_address
    for addr in (first, last):
        # is_global is False for private, loopback, link-local, shared (CGNAT),
        # documentation, reserved and unspecified space.
        if (not addr.is_global) or addr.is_multicast:
            raise ValueError(
                "That address is in a private, loopback or reserved range. Enter "
                "the public address your PBX or SBC sends from."
            )
    for platform_net in platform_networks():
        if platform_net.version == net.version and platform_net.overlaps(net):
            raise ValueError("That address belongs to the platform and cannot be used.")
    return net


def canonical_trunk_ip(net) -> str:
    """Canonical text of a validated trunk source: a bare address for a single
    host, ``network/prefix`` for a range."""
    if net.prefixlen == net.max_prefixlen:
        return str(net.network_address)
    return str(net)


class TrunkIP(BaseModel):
    """Body of POST /{trunk_id}/ips — validated here so a bad value is a 422,
    never the ::inet cast / VARCHAR(100) error surfacing as a 500."""
    ip_address: str
    description: Optional[str] = None

    @field_validator("ip_address")
    @classmethod
    def validate_ip_address(cls, v: str) -> str:
        return canonical_trunk_ip(parse_trunk_ip(v))

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) > TRUNK_IP_DESCRIPTION_MAX:
            raise ValueError(
                f"Description must be {TRUNK_IP_DESCRIPTION_MAX} characters or fewer."
            )
        return v


_TRUNK_DID_RE = re.compile(r"^\+[1-9][0-9]{6,14}\Z", re.ASCII)


class TrunkDID(BaseModel):
    did: str

    @field_validator("did")
    @classmethod
    def validate_did(cls, v: str) -> str:
        """Trunk DIDs are stored as canonical +E.164, the same form as
        did_inventory / rcf_numbers / api_dids."""
        e164 = number_ownership.normalize_did(v)
        if not _TRUNK_DID_RE.match(e164):
            raise ValueError("did must be a phone number in E.164 form (e.g. +16175550100)")
        return e164


class CallPathAssign(BaseModel):
    package_id: int


@router.get("")
async def list_trunks(
    customer_id: Optional[int] = None,
    enabled: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """List SIP trunks. Non-admins are scoped to their own customer."""
    query = """
        SELECT t.id, t.trunk_name, t.customer_id, t.max_channels, t.cps_limit,
               t.auth_type, t.tech_prefix, t.enabled, t.created_at,
               c.name as customer_name,
               cpp.name as package_name, cpp.call_paths,
               (SELECT COUNT(*) FROM trunk_auth_ips WHERE trunk_id = t.id) as ip_count,
               (SELECT COUNT(*) FROM trunk_dids WHERE trunk_id = t.id) as did_count
        FROM sip_trunks t
        JOIN customers c ON t.customer_id = c.id
        LEFT JOIN call_path_packages cpp ON t.call_path_package_id = cpp.id
        WHERE 1=1
    """
    values = []
    idx = 1

    # Enforce tenant scoping for non-admins; admins may filter by customer_id.
    if customer_filter is not None:
        query += f" AND t.customer_id = ${idx}"
        values.append(customer_filter)
        idx += 1
    elif customer_id is not None:
        query += f" AND t.customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    if enabled is not None:
        query += f" AND t.enabled = ${idx}"
        values.append(enabled)
        idx += 1

    query += f" ORDER BY t.created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    results = await db.fetch_all(query, *values)
    return [dict(r) for r in results]


@router.post("")
async def create_trunk(trunk: TrunkCreate, admin: dict = Depends(require_admin)):
    """Create a new SIP trunk. Admin-only: provisioning/billing-affecting."""
    # Verify customer
    customer = await db.fetch_one(
        "SELECT id, status FROM customers WHERE id = $1",
        trunk.customer_id
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    result = await db.fetch_one(
        """
        INSERT INTO sip_trunks (customer_id, trunk_name, max_channels, cps_limit, auth_type, tech_prefix)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, trunk_name, max_channels, cps_limit, enabled, created_at
        """,
        trunk.customer_id, trunk.trunk_name, trunk.max_channels,
        trunk.cps_limit, trunk.auth_type, trunk.tech_prefix
    )
    return dict(result)


# Call Path Packages

@router.get("/call-paths")
async def list_call_path_packages():
    """List all available call path packages.

    Returns active packages sorted by sort_order for display in pricing/selection UI.
    """
    results = await db.fetch_all(
        "SELECT * FROM call_path_packages WHERE is_active = true ORDER BY sort_order"
    )
    return [dict(r) for r in results]


@router.get("/{trunk_id}")
async def get_trunk(
    trunk_id: int,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get trunk by ID with call path package info (tenant-scoped)."""
    # Ownership gate first (404 cross-tenant), then enrich.
    await _get_owned_trunk(trunk_id, customer_filter)
    result = await db.fetch_one(
        """
        SELECT t.*, c.name as customer_name,
               cpp.name as package_name, cpp.call_paths,
               (SELECT COUNT(*) FROM trunk_auth_ips WHERE trunk_id = t.id) as ip_count,
               (SELECT COUNT(*) FROM trunk_dids WHERE trunk_id = t.id) as did_count
        FROM sip_trunks t
        JOIN customers c ON t.customer_id = c.id
        LEFT JOIN call_path_packages cpp ON t.call_path_package_id = cpp.id
        WHERE t.id = $1
        """,
        trunk_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Trunk not found")
    return dict(result)


@router.put("/{trunk_id}")
async def update_trunk(trunk_id: int, trunk: TrunkUpdate, admin: dict = Depends(require_admin)):
    """Update trunk settings (capacity/CPS/enabled). Admin-only: billing-affecting."""
    updates = []
    values = []
    idx = 1

    for field, value in trunk.model_dump(exclude_none=True).items():
        updates.append(f"{field} = ${idx}")
        values.append(value)
        idx += 1

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    values.append(trunk_id)
    query = f"""
        UPDATE sip_trunks SET {', '.join(updates)}
        WHERE id = ${idx}
        RETURNING id, trunk_name, max_channels, enabled
    """

    result = await db.fetch_one(query, *values)
    if not result:
        raise HTTPException(status_code=404, detail="Trunk not found")
    return dict(result)


@router.delete("/{trunk_id}", status_code=204)
async def delete_trunk(
    trunk_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """Delete a trunk (contract C6). The trunk's owner (writer role, enforced
    by the router gate) or an admin; 404 cross-tenant.

    Its authentication IPs and DID links are removed in ONE transaction with
    the trunk row. The numbers stay assigned to the customer in inventory;
    only their link to this trunk goes."""
    await _get_owned_trunk(trunk_id, customer_filter)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            ip_rows = await conn.fetch(
                "DELETE FROM trunk_auth_ips WHERE trunk_id = $1::int "
                "RETURNING host(ip_address) AS ip",
                trunk_id,
            )
            did_rows = await conn.fetch(
                "DELETE FROM trunk_dids WHERE trunk_id = $1::int RETURNING did", trunk_id
            )
            # Inventory rows keep the customer; they no longer point at a
            # product row that is about to disappear.
            if did_rows:
                await conn.execute(
                    """
                    UPDATE did_inventory SET product_ref_id = NULL, updated_at = NOW()
                     WHERE product_type = 'trunk' AND did = ANY($1::text[])
                    """,
                    [r["did"] for r in did_rows],
                )
            result = await conn.execute(
                "DELETE FROM sip_trunks WHERE id = $1::int", trunk_id
            )
            if result == "DELETE 0":
                raise HTTPException(status_code=404, detail="Trunk not found")

    # The SBC caches trunk auth by source address.
    for r in ip_rows:
        try:
            await cache.invalidate_trunk_cache(r["ip"])
        except Exception:
            logger.debug("trunk cache invalidation failed", exc_info=True)
    logger.info("Trunk %s deleted (%d auth IPs, %d DID links)",
                trunk_id, len(ip_rows), len(did_rows))
    return Response(status_code=204)


@router.put("/{trunk_id}/call-paths")
async def assign_call_path_package(
    trunk_id: int, body: CallPathAssign, admin: dict = Depends(require_admin)
):
    """Assign a call path package to a trunk. Admin-only: capacity/billing-affecting.

    Updates the trunk's call_path_package_id and sets max_channels to match
    the package's call_paths count.

    Args:
        trunk_id: The trunk to update
        body: Contains package_id to assign
    """
    # Verify trunk exists
    trunk = await db.fetch_one(
        "SELECT id FROM sip_trunks WHERE id = $1",
        trunk_id
    )
    if not trunk:
        raise HTTPException(status_code=404, detail="Trunk not found")

    # Look up the package
    package = await db.fetch_one(
        "SELECT id, name, call_paths FROM call_path_packages WHERE id = $1 AND is_active = true",
        body.package_id
    )
    if not package:
        raise HTTPException(status_code=404, detail="Call path package not found or inactive")

    # Update trunk with the package and set max_channels to match
    result = await db.fetch_one(
        """
        UPDATE sip_trunks
        SET call_path_package_id = $1, max_channels = $2
        WHERE id = $3
        RETURNING id, trunk_name, max_channels, call_path_package_id, enabled
        """,
        body.package_id, package["call_paths"], trunk_id
    )

    return {
        **dict(result),
        "package_name": package["name"],
        "call_paths": package["call_paths"]
    }


# Trunk IPs

@router.post("/{trunk_id}/ips")
async def add_trunk_ip(
    trunk_id: int, ip: TrunkIP, customer_filter: int | None = Depends(get_customer_filter)
):
    """Add an authorized IP to a trunk. Customer self-service: trunk OWNERS (and
    admins) may manage their own trunk's auth IPs; ownership-gated (404 cross-tenant).

    Contract C6: the value is one address or a narrow CIDR in public space
    (422 otherwise), and an address that is already on ANY other trunk is a
    409 — a source address authenticates exactly one trunk, so it can never be
    shared between customers."""
    trunk = await _get_owned_trunk(trunk_id, customer_filter)
    net = ipaddress.ip_network(ip.ip_address, strict=False)

    # A carrier's signaling address is a platform range too: a trunk that
    # authenticated from it would swallow that carrier's inbound calls.
    if await _is_carrier_address(net):
        raise HTTPException(
            status_code=422,
            detail="That address belongs to the platform and cannot be used.",
        )

    # Global uniqueness, overlap-aware (&& = "contains or is contained by").
    clash = await db.fetch_one(
        """
        SELECT a.trunk_id, t.customer_id
          FROM trunk_auth_ips a
          JOIN sip_trunks t ON t.id = a.trunk_id
         WHERE a.ip_address && $1::inet
         ORDER BY (t.customer_id = $2::int) DESC
         LIMIT 1
        """,
        ip.ip_address, trunk["customer_id"],
    )
    if clash:
        if clash["trunk_id"] == trunk_id:
            raise HTTPException(status_code=409, detail="IP already exists for this trunk")
        # Never say whose trunk it is.
        raise HTTPException(status_code=409, detail="This address is already in use on another trunk")

    try:
        result = await db.fetch_one(
            """
            INSERT INTO trunk_auth_ips (trunk_id, ip_address, description)
            VALUES ($1::int, $2::inet, $3::text)
            RETURNING id, ip_address::text, description
            """,
            trunk_id, ip.ip_address, ip.description
        )
        return dict(result)
    except Exception as e:
        # uq_trunk_auth_ip_global closes the check-then-insert race.
        if "unique" in str(e).lower():
            raise HTTPException(status_code=409, detail="This address is already in use on another trunk")
        raise


async def _is_carrier_address(net) -> bool:
    """True when ``net`` covers a carrier gateway's signaling address."""
    try:
        rows = await db.fetch_all("SELECT sip_proxy FROM carrier_gateways")
    except Exception:
        logger.warning("carrier_gateways lookup failed during trunk IP validation",
                       exc_info=True)
        return False
    for r in rows:
        try:
            addr = ipaddress.ip_address(str(r["sip_proxy"]).strip())
        except ValueError:
            continue
        if addr.version == net.version and addr in net:
            return True
    return False


@router.get("/{trunk_id}/ips")
async def list_trunk_ips(
    trunk_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """List all IPs for a trunk (ownership-gated read)."""
    await _get_owned_trunk(trunk_id, customer_filter)
    results = await db.fetch_all(
        "SELECT id, ip_address::text, description FROM trunk_auth_ips WHERE trunk_id = $1",
        trunk_id
    )
    return [dict(r) for r in results]


@router.delete("/{trunk_id}/ips/{ip_id}")
async def delete_trunk_ip(
    trunk_id: int, ip_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """Remove an IP from a trunk. Customer self-service: trunk OWNERS (and admins)
    may manage their own trunk's auth IPs; ownership-gated (404 cross-tenant)."""
    await _get_owned_trunk(trunk_id, customer_filter)
    # Get IP before delete for cache invalidation
    ip_row = await db.fetch_one(
        "SELECT ip_address::text as ip FROM trunk_auth_ips WHERE id = $1 AND trunk_id = $2",
        ip_id, trunk_id
    )

    result = await db.execute(
        "DELETE FROM trunk_auth_ips WHERE id = $1 AND trunk_id = $2",
        ip_id, trunk_id
    )

    if ip_row:
        await cache.invalidate_trunk_cache(ip_row["ip"])

    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="IP not found")
    return {"status": "deleted"}


# Trunk DIDs

@router.post("/{trunk_id}/dids")
async def add_trunk_did(trunk_id: int, did: TrunkDID, admin: dict = Depends(require_admin)):
    """Assign a DID to a trunk. Admin-only: provisioning.

    Contract C6: the number must be ASSIGNED to the trunk's customer in
    inventory (a number the customer only requested — 'reserved' — or one
    held by another customer is refused). An admin may link a number that is
    not tracked in inventory at all (ported / manual)."""
    trunk = await db.fetch_one(
        "SELECT id, customer_id FROM sip_trunks WHERE id = $1::int", trunk_id
    )
    if not trunk:
        raise HTTPException(status_code=404, detail="Trunk not found")

    await number_ownership.require_assigned(did.did, trunk["customer_id"], is_admin=True)

    try:
        result = await db.fetch_one(
            """
            INSERT INTO trunk_dids (trunk_id, did)
            VALUES ($1::int, $2::text)
            RETURNING id, did
            """,
            trunk_id, did.did
        )
        return dict(result)
    except Exception as e:
        if "unique" in str(e).lower():
            raise HTTPException(status_code=409, detail="DID already assigned")
        raise


@router.delete("/{trunk_id}/dids/{did_id}", status_code=204)
async def delete_trunk_did(
    trunk_id: int, did_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """Unlink a DID from a trunk (contract C6). The trunk's owner (writer role,
    enforced by the router gate) or an admin; 404 cross-tenant. The number
    itself stays assigned to the customer in inventory."""
    await _get_owned_trunk(trunk_id, customer_filter)
    result = await db.execute(
        "DELETE FROM trunk_dids WHERE id = $1::int AND trunk_id = $2::int",
        did_id, trunk_id,
    )
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="DID not found on this trunk")
    return Response(status_code=204)


@router.get("/{trunk_id}/dids")
async def list_trunk_dids(
    trunk_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """List all DIDs for a trunk (ownership-gated read)."""
    await _get_owned_trunk(trunk_id, customer_filter)
    results = await db.fetch_all(
        "SELECT id, did FROM trunk_dids WHERE trunk_id = $1",
        trunk_id
    )
    return [dict(r) for r in results]


@router.get("/{trunk_id}/stats")
async def get_trunk_stats(
    trunk_id: int, customer_filter: int | None = Depends(get_customer_filter)
):
    """Get real-time stats for a trunk (ownership-gated read)."""
    from services.esl_client import _send_esl_command

    # Get trunk info; fold the tenant predicate into the existing lookup so a
    # non-owner gets 404 (no cross-tenant leak) without an extra round-trip.
    trunk = await db.fetch_one(
        """
        SELECT id, max_channels, cps_limit FROM sip_trunks
        WHERE id = $1 AND ($2::int IS NULL OR customer_id = $2)
        """,
        trunk_id, customer_filter
    )
    if not trunk:
        raise HTTPException(status_code=404, detail="Trunk not found")

    # Get current channel count from FreeSWITCH ESL
    # Count channels where trunk_id matches (set by Lua scripts)
    current_channels = 0
    try:
        response = await _send_esl_command("show channels as json")
        if response:
            import json
            # Parse the JSON from ESL response (skip headers)
            json_start = response.find("{")
            if json_start >= 0:
                data = json.loads(response[json_start:])
                rows = data.get("rows", [])
                # Get trunk DIDs once for matching
                trunk_dids = await db.fetch_all(
                    "SELECT did FROM trunk_dids WHERE trunk_id = $1",
                    trunk_id
                )
                did_list = [d["did"].replace("+", "") for d in (trunk_dids or [])]

                seen_calls = set()
                for row in rows:
                    if str(row.get("callstate", "")) in ("HANGUP", "DOWN"):
                        continue
                    call_uuid = row.get("call_uuid", row.get("uuid", ""))
                    if call_uuid in seen_calls:
                        continue
                    # Check all fields that might contain the trunk DID
                    fields_to_check = [
                        row.get("name", ""),
                        row.get("cid_name", ""),
                        row.get("cid_num", ""),
                        row.get("initial_cid_name", ""),
                        row.get("initial_cid_num", ""),
                        row.get("dest", ""),
                        row.get("initial_dest", ""),
                    ]
                    for field in fields_to_check:
                        clean = field.replace("+", "")
                        if any(d in clean for d in did_list):
                            current_channels += 1
                            seen_calls.add(call_uuid)
                            break
    except Exception as e:
        logger.warning(f"ESL channel count failed: {e}")

    # Get recent CDR stats
    stats = await db.fetch_one(
        """
        SELECT
            COUNT(*) as total_calls,
            COUNT(*) FILTER (WHERE answer_time IS NOT NULL) as answered_calls,
            AVG(duration_ms) FILTER (WHERE answer_time IS NOT NULL) as avg_duration_ms,
            SUM(total_cost) as total_cost
        FROM cdrs
        WHERE trunk_id = $1 AND start_time > NOW() - INTERVAL '1 hour'
        """,
        trunk_id
    )

    return {
        "trunk_id": trunk_id,
        "current_channels": current_channels or 0,
        "max_channels": trunk["max_channels"],
        "channel_utilization": f"{((current_channels or 0) / trunk['max_channels'] * 100):.1f}%",
        "cps_limit": trunk["cps_limit"],
        "last_hour": {
            "total_calls": stats["total_calls"] or 0,
            "answered_calls": stats["answered_calls"] or 0,
            "asr": f"{(stats['answered_calls'] or 0) / max(stats['total_calls'] or 1, 1) * 100:.1f}%",
            "avg_duration_sec": (stats["avg_duration_ms"] or 0) / 1000,
            # C6: cost aggregates are never returned to a tenant.
            **({"total_cost": float(stats["total_cost"] or 0)}
               if customer_filter is None else {}),
        }
    }
