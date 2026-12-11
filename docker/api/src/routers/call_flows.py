"""Universal Call Flow Builder — product-agnostic flow store (admin-only).

The Call Flow Builder edits one portable node-graph (the CallFlowDoc, see
docs/CALL_FLOW_BUILDER_PLAN.md §2.2) per product. This router is the CRUD/publish
surface over the generalized ``call_flows`` table (migration 27): the editable
graph (``flow_graph``) is the source of truth, ``compiled`` holds the compiled
product artifact, and ``status``/``version`` track the draft→publish lifecycle.

The RUNTIME is unchanged. On publish, the (client-side, P0) compiler's output is
written into the existing per-product sink — for ``ivr``/``api`` that is an
``ivr_flows`` row, so ``/ivr/{sink_ref}/xml`` + ``api_voice.lua`` serve the flow
with ZERO runtime change. ``sink_ref`` records the published sink row id.

Every endpoint is admin-only (``require_admin``). All flow-graph fields are
JSONB in / JSON out, stored verbatim. Conventions mirror ivr.py /
number_inventory.py: asyncpg positional ``$N`` params with explicit ``::jsonb``
casts (PgBouncer transaction mode → ``statement_cache_size=0``).
"""
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator

from db import database as db
from db import redis_client as cache
from auth.dependencies import require_admin
# REUSE the exact matchers + TwiML renderer the live runtime uses — do NOT
# reimplement schedule/caller/first-match logic here (see ivr.py).
from routers.ivr import _first_match, generate_xml
from services import hosted_flows
from services import number_ownership

logger = logging.getLogger(__name__)

router = APIRouter()

# Products that map cleanly onto the builder. Mirrors the table CHECK constraint.
VALID_PRODUCTS = {"ivr", "rcf", "trunk", "api", "conference", "ucaas"}

# Products whose publish writes the existing IVR sink (ivr_flows.flow_config).
# "conference" compiles to an IVR node tree (greeting -> <Conference> verb) that
# the P1 IVR runtime already executes, so it publishes through the identical sink
# path as ivr/api (ivr_flows row + DID voice_url repoint), no other change.
IVR_SINK_PRODUCTS = {"ivr", "api", "conference"}

# Column projection for every CallFlow read/return (matches the CallFlow JSON).
_COLUMNS = (
    "id, product, name, customer_id, entry, flow_graph, compiled, "
    "status, version, sink_ref, created_at, updated_at"
)

_JSON_FIELDS = ("entry", "flow_graph", "compiled")


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _serialize(row: Any) -> dict:
    """Convert a call_flows row into the CallFlow JSON shape.

    asyncpg may hand back JSONB columns as either ``str`` or already-decoded
    objects depending on codecs; normalize the JSON fields to objects so the
    wire contract is stable.
    """
    out = dict(row)
    for field in _JSON_FIELDS:
        val = out.get(field)
        if isinstance(val, str):
            out[field] = json.loads(val)
    return out


def _first_leg_dest(rule: Any) -> Optional[str]:
    """Best-effort extract a destination string from a rich-RCF rule's first
    ring leg, used only to satisfy rcf_numbers.forward_to NOT NULL on INSERT.

    The rich contract is ``{match, ring}``; ``ring`` may carry the leg(s) as a
    bare string, a list of strings, a list of ``{to,...}`` objects, or an object
    with a ``legs`` list. Returns the first usable ``to`` string or None when no
    destination can be derived (caller falls back to a sentinel).
    """
    if not isinstance(rule, dict):
        return None
    ring = rule.get("ring")
    candidates: list = []
    if isinstance(ring, str):
        candidates = [ring]
    elif isinstance(ring, list):
        candidates = ring
    elif isinstance(ring, dict):
        legs = ring.get("legs")
        candidates = legs if isinstance(legs, list) else [ring]
    for leg in candidates:
        if isinstance(leg, str) and leg:
            return leg
        if isinstance(leg, dict):
            to = leg.get("to")
            if isinstance(to, str) and to:
                return to
    return None


# ---------------------------------------------------------------------------
# Publish overwrite-guard (RCF) — compare live routing vs what's about to publish
# ---------------------------------------------------------------------------

def _norm_str(v: Any) -> str:
    """Normalize a forward-destination-ish value to a trimmed string for
    comparison: None -> "", anything else -> ``str(v).strip()``. So a NULL/blank
    DB value and an absent compiled key both collapse to "" and compare equal."""
    if v is None:
        return ""
    return str(v).strip()


def _norm_int(v: Any, default: int) -> Any:
    """Normalize an int-ish value: None -> ``default``, otherwise coerce to int
    (so a DB ``30`` and a compiled ``"30"`` compare equal). Uncoercible values
    are returned as-is so a genuine mismatch still trips the guard."""
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def _rcf_divergence_detail(
    did: str, existing: Any, compiled: dict, is_rich: bool
) -> Optional[str]:
    """Return a human-readable 409 detail when publishing ``compiled`` would
    MATERIALLY change the live ``rcf_numbers`` row for ``did``, else None.

    ``existing`` is the row (forward_to, ring_timeout, pass_caller_id,
    max_channels, routing_plan). Material divergence is:
      - a mode change: existing has a non-null routing_plan (rich) but the new
        artifact is flat (no ``rules``), or vice-versa; OR
      - simple-vs-simple: any of forward_to / ring_timeout / pass_caller_id /
        max_channels differs after type normalization.
    An unchanged hydrate->republish returns None (no false positive). Rich-vs-rich
    is out of scope today (returns None) — only simple fields + mode are guarded.
    """
    existing_is_rich = existing["routing_plan"] is not None

    # Mode change (simple <-> rich) is always material.
    if existing_is_rich != is_rich:
        cur = (
            "a multi-rule routing plan" if existing_is_rich
            else f"forward to {_norm_str(existing['forward_to']) or '(unset)'}"
        )
        new = (
            "a multi-rule routing plan" if is_rich
            else f"forward to {_norm_str(compiled.get('forward_to')) or '(unset)'}"
        )
        return (
            f"{did} currently uses {cur}. Publishing will change it to {new}. "
            "Confirm to overwrite."
        )

    # Both rich: not guarded (only simple-mode fields are compared today).
    if is_rich:
        return None

    # Simple-vs-simple: normalize types so an unchanged republish does NOT trip.
    # Defaults mirror the publish writer + rcf_numbers column defaults.
    cur_forward = _norm_str(existing["forward_to"])
    new_forward = _norm_str(compiled.get("forward_to"))
    cur_ring = _norm_int(existing["ring_timeout"], 30)
    new_ring = _norm_int(compiled.get("ring_timeout"), 30)
    cur_pass = bool(existing["pass_caller_id"])
    new_pass = bool(compiled.get("pass_caller_id", True))
    cur_max = _norm_int(existing["max_channels"], 0)
    new_max = _norm_int(compiled.get("max_channels"), 0)

    if (cur_forward, cur_ring, cur_pass, cur_max) == (
        new_forward, new_ring, new_pass, new_max
    ):
        return None  # No material difference — proceed silently.

    # Lead with forward_to (the headline the operator cares about), then list any
    # other changed fields so the confirmation message is fully descriptive.
    detail = (
        f"{did} currently forwards to {cur_forward or '(unset)'}. "
        f"Publishing will change it to {new_forward or '(unset)'}. "
    )
    extra = []
    if cur_ring != new_ring:
        extra.append(f"ring_timeout {cur_ring} -> {new_ring}")
    if cur_pass != new_pass:
        extra.append(f"pass_caller_id {cur_pass} -> {new_pass}")
    if cur_max != new_max:
        extra.append(f"max_channels {cur_max} -> {new_max}")
    if extra:
        detail += "Also changing: " + ", ".join(extra) + ". "
    detail += "Confirm to overwrite."
    return detail


# ---------------------------------------------------------------------------
# Pydantic models (inline, Pydantic V2)
# ---------------------------------------------------------------------------

class CallFlowCreate(BaseModel):
    product: str
    name: str
    customer_id: Optional[int] = None
    entry: dict = {}
    flow_graph: dict
    compiled: Optional[dict] = None

    @field_validator("product")
    @classmethod
    def _valid_product(cls, v: str) -> str:
        if v not in VALID_PRODUCTS:
            raise ValueError(
                f"product must be one of {sorted(VALID_PRODUCTS)}"
            )
        return v


class CallFlowUpdate(BaseModel):
    name: Optional[str] = None
    entry: Optional[dict] = None
    flow_graph: dict
    compiled: Optional[dict] = None


class CallFlowPublish(BaseModel):
    compiled: dict
    # Overwrite guard (RCF only, today): when False (default), publishing a flow
    # whose target already has a MATERIALLY DIFFERENT live routing config is
    # rejected with 409 so an operator can't silently clobber a line's existing
    # forwarding. Set True to confirm and overwrite. No effect on non-RCF products.
    overwrite_existing: bool = False


# ---------------------------------------------------------------------------
# CRUD endpoints
# ---------------------------------------------------------------------------

@router.get("")
async def list_call_flows(
    product: Optional[str] = None,
    customer_id: Optional[int] = None,
    limit: int = 100,
    offset: int = 0,
    admin: dict = Depends(require_admin),
):
    """List call flows, optionally filtered by product and customer_id."""
    query = f"SELECT {_COLUMNS}, COUNT(*) OVER() AS total_count FROM call_flows WHERE 1=1"
    values: list[Any] = []
    idx = 1

    if product is not None:
        query += f" AND product = ${idx}"
        values.append(product)
        idx += 1
    if customer_id is not None:
        query += f" AND customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    query += f" ORDER BY updated_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    rows = await db.fetch_all(query, *values)
    total = rows[0]["total_count"] if rows else 0
    items = []
    for r in rows:
        item = _serialize(r)
        item.pop("total_count", None)
        items.append(item)
    return {"items": items, "total": total}


@router.post("")
async def create_call_flow(
    flow: CallFlowCreate,
    admin: dict = Depends(require_admin),
):
    """Create a new draft call flow (status='draft', version=1)."""
    if flow.customer_id is not None:
        customer = await db.fetch_one(
            "SELECT id FROM customers WHERE id = $1", flow.customer_id
        )
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")

    row = await db.fetch_one(
        f"""
        INSERT INTO call_flows (product, name, customer_id, entry, flow_graph, compiled)
        VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6::jsonb)
        RETURNING {_COLUMNS}
        """,
        flow.product,
        flow.name,
        flow.customer_id,
        json.dumps(flow.entry),
        json.dumps(flow.flow_graph),
        json.dumps(flow.compiled) if flow.compiled is not None else None,
    )
    return _serialize(row)


@router.get("/{flow_id}")
async def get_call_flow(
    flow_id: int,
    admin: dict = Depends(require_admin),
):
    """Get a single call flow by id."""
    row = await db.fetch_one(
        f"SELECT {_COLUMNS} FROM call_flows WHERE id = $1", flow_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Call flow not found")
    return _serialize(row)


@router.put("/{flow_id}")
async def update_call_flow(
    flow_id: int,
    flow: CallFlowUpdate,
    admin: dict = Depends(require_admin),
):
    """Update a draft call flow. Stays 'draft'; bumps version."""
    existing = await db.fetch_one(
        "SELECT id FROM call_flows WHERE id = $1", flow_id
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Call flow not found")

    updates = ["flow_graph = $1::jsonb"]
    values: list[Any] = [json.dumps(flow.flow_graph)]
    idx = 2

    if flow.name is not None:
        updates.append(f"name = ${idx}")
        values.append(flow.name)
        idx += 1
    if flow.entry is not None:
        updates.append(f"entry = ${idx}::jsonb")
        values.append(json.dumps(flow.entry))
        idx += 1
    if flow.compiled is not None:
        updates.append(f"compiled = ${idx}::jsonb")
        values.append(json.dumps(flow.compiled))
        idx += 1

    updates.append("status = 'draft'")
    updates.append("version = version + 1")
    updates.append("updated_at = now()")
    values.append(flow_id)

    row = await db.fetch_one(
        f"UPDATE call_flows SET {', '.join(updates)} WHERE id = ${idx} RETURNING {_COLUMNS}",
        *values,
    )
    return _serialize(row)


@router.post("/{flow_id}/publish")
async def publish_call_flow(
    flow_id: int,
    body: CallFlowPublish,
    admin: dict = Depends(require_admin),
):
    """Publish a call flow: write the compiled artifact to the product sink,
    then mark the flow 'published' and record sink_ref.

    For ivr/api: upsert an ``ivr_flows`` row (``flow_config`` = compiled) so the
    existing runtime (``/ivr/{sink_ref}/xml`` + ``api_voice.lua``) serves it with
    no change. For other products: persist ``compiled`` + mark published; the
    sink write is a documented TODO (P2+) — their runtimes are NOT touched here.

    The ivr_flows upsert + call_flows update run in one transaction.
    """
    flow = await db.fetch_one(
        "SELECT id, product, name, customer_id, entry, sink_ref FROM call_flows WHERE id = $1",
        flow_id,
    )
    if not flow:
        raise HTTPException(status_code=404, detail="Call flow not found")

    product = flow["product"]
    name = flow["name"]
    customer_id = flow["customer_id"]
    sink_ref = flow["sink_ref"]
    compiled_json = json.dumps(body.compiled)

    # Resolve a DID from the entry binding, if present (entry kind='did').
    entry = flow["entry"]
    if isinstance(entry, str):
        entry = json.loads(entry) if entry else {}
    did = None
    if isinstance(entry, dict) and entry.get("kind") == "did":
        did = entry.get("did")

    # C4: a flow that publishes to the IVR sink is rendered to TwiML that
    # FreeSWITCH executes. Validate it (character rules + caller-ID ownership
    # for the flow's customer) BEFORE it is written to the sink.
    if product in IVR_SINK_PRODUCTS and customer_id is not None:
        try:
            owned = await number_ownership.owned_numbers(customer_id)
            hosted_flows.validate_flow_config(
                body.compiled, owned,
                international=await hosted_flows.international_enabled(customer_id))
        except hosted_flows.FlowValidationError as e:
            raise HTTPException(status_code=422, detail=f"Invalid flow: {e}")

    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if product in IVR_SINK_PRODUCTS:
                # ivr_flows.customer_id is NOT NULL — require an owning customer.
                if customer_id is None:
                    raise HTTPException(
                        status_code=400,
                        detail="customer_id is required to publish an ivr/api flow to the IVR sink",
                    )
                if sink_ref is not None:
                    updated_sink = await conn.fetchrow(
                        """
                        UPDATE ivr_flows
                        SET flow_config = $1::jsonb, name = $2, customer_id = $3,
                            did = COALESCE($4, did), is_active = true, updated_at = NOW()
                        WHERE id = $5
                        RETURNING id
                        """,
                        compiled_json, name, customer_id, did, sink_ref,
                    )
                    if updated_sink is None:
                        # Sink row referenced by sink_ref no longer exists — recreate.
                        sink_ref = None
                if sink_ref is None:
                    new_sink = await conn.fetchrow(
                        """
                        INSERT INTO ivr_flows (customer_id, did, name, flow_config)
                        VALUES ($1, $2, $3, $4::jsonb)
                        RETURNING id
                        """,
                        customer_id, did, name, compiled_json,
                    )
                    sink_ref = new_sink["id"]

                # P1 FIX (verified P0 bug): repoint the bound DID's voice_url at
                # the IVR webhook so a freshly published ivr/api flow is actually
                # reachable. Mirrors ivr.py:_update_did_voice_url EXACTLY (same
                # URL format) so inbound routing behaves identically. Done inside
                # this same transaction. ivr DIDs may have no api_dids row →
                # UPDATE 0 → log + skip (never 500).
                if did:
                    # C3: the base FreeSWITCH uses to reach this API
                    # (FS_API_BASE_URL). Scoped to the flow's customer so a
                    # flow can never repoint another customer's number.
                    webhook_url = hosted_flows.ivr_webhook_url(sink_ref)
                    upd = await conn.execute(
                        "UPDATE api_dids SET voice_url = $1::text "
                        "WHERE did = $2::text AND customer_id = $3::int",
                        webhook_url, did, customer_id,
                    )
                    if upd == "UPDATE 0":
                        logger.info(
                            "publish flow %s: DID %s is not an API number of the "
                            "flow's customer; voice_url not repointed (sink_ref=%s)",
                            flow_id, did, sink_ref,
                        )
                    else:
                        logger.info(
                            "publish flow %s: DID %s voice_url -> %s",
                            flow_id, did, webhook_url,
                        )
            elif product == "rcf":
                # RCF sink = the existing rcf_numbers row the FreeSWITCH Lua
                # already reads. DUAL-MODE publish (CALL_FLOW_BUILDER_PLAN §12):
                #
                #  - SIMPLE (compiled has `forward_to`, NO `rules` key): the FLAT
                #    artifact {forward_to, ring_timeout?, pass_caller_id?,
                #    max_channels?}. Writes the flat columns AND sets
                #    routing_plan = NULL so the runtime takes the legacy single-
                #    forward path. RCF stays simple (§0.1): forward + ring-timeout
                #    + pass-CID + concurrent-cap only. NO failover_to — §12
                #    verified rcf_numbers.failover_to is DEAD code (never read).
                #
                #  - RICH (compiled has a `rules` key): the rich artifact
                #    {rules:[{match,ring}], fallback:{type,to?}} (snake_case) is
                #    stored verbatim in rcf_numbers.routing_plan (migration 30).
                #    A non-NULL routing_plan tells the runtime to evaluate the
                #    ordered rules instead of forward_to.
                #
                # Mode is detected purely by the presence of the `rules` key, per
                # the frontend/telephony contract.
                if not did:
                    raise HTTPException(
                        status_code=400,
                        detail="entry DID is required to publish an rcf flow",
                    )
                if customer_id is None:
                    raise HTTPException(
                        status_code=400,
                        detail="customer_id is required to publish an rcf flow",
                    )

                is_rich = "rules" in body.compiled

                # OVERWRITE GUARD: before writing the sink, refuse to silently
                # clobber an EXISTING live rcf_numbers config that materially
                # differs from what's about to be published. Skipped when there is
                # no existing row, when nothing material changed, or when the
                # operator passed overwrite_existing=True. Read inside the same
                # transaction/connection that does the upsert for a consistent view.
                if not body.overwrite_existing:
                    existing_rcf = await conn.fetchrow(
                        """
                        SELECT forward_to, ring_timeout, pass_caller_id,
                               max_channels, routing_plan
                        FROM rcf_numbers WHERE did = $1
                        """,
                        did,
                    )
                    if existing_rcf is not None:
                        divergence = _rcf_divergence_detail(
                            did, existing_rcf, body.compiled, is_rich
                        )
                        if divergence is not None:
                            raise HTTPException(status_code=409, detail=divergence)

                if not is_rich:
                    # ---- SIMPLE MODE -------------------------------------------
                    forward_to = body.compiled.get("forward_to")
                    if not forward_to:
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.forward_to is required to publish a simple rcf flow",
                        )
                    # Defaults mirror rcf.py / the rcf_numbers column defaults.
                    ring_timeout = body.compiled.get("ring_timeout", 30)
                    pass_caller_id = body.compiled.get("pass_caller_id", True)
                    max_channels = body.compiled.get("max_channels", 0)

                    # routing_plan is explicitly forced to NULL on both INSERT and
                    # CONFLICT so re-publishing a DID as simple clears any prior
                    # rich plan and the runtime resumes the legacy forward path.
                    rcf_row = await conn.fetchrow(
                        """
                        INSERT INTO rcf_numbers
                            (did, customer_id, name, forward_to, ring_timeout,
                             pass_caller_id, max_channels, routing_plan)
                        VALUES ($1, $2::int, $3, $4, $5::int, $6::bool, $7::int, NULL)
                        ON CONFLICT (did) DO UPDATE SET
                            forward_to = EXCLUDED.forward_to,
                            ring_timeout = EXCLUDED.ring_timeout,
                            pass_caller_id = EXCLUDED.pass_caller_id,
                            max_channels = EXCLUDED.max_channels,
                            customer_id = EXCLUDED.customer_id,
                            name = EXCLUDED.name,
                            routing_plan = NULL
                        RETURNING id
                        """,
                        did, customer_id, name, forward_to, ring_timeout,
                        pass_caller_id, max_channels,
                    )
                    sink_ref = rcf_row["id"]
                    logger.info(
                        "publish flow %s: rcf_numbers SIMPLE upsert did=%s -> "
                        "forward_to=%s (sink_ref=%s)",
                        flow_id, did, forward_to, sink_ref,
                    )
                else:
                    # ---- RICH MODE ---------------------------------------------
                    # Validate: rules is a non-empty list and fallback is present.
                    rules = body.compiled.get("rules")
                    if not isinstance(rules, list) or len(rules) == 0:
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.rules must be a non-empty array",
                        )
                    fallback = body.compiled.get("fallback")
                    if not isinstance(fallback, dict):
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.fallback object is required for a rich rcf flow",
                        )

                    # rcf_numbers.forward_to is NOT NULL (02_schema_core.sql:31),
                    # so an INSERT must supply a value even though the runtime
                    # ignores it whenever routing_plan IS NOT NULL. DECISION:
                    #   - INSERT: derive a placeholder destination from the first
                    #     rule's first ring leg (best-effort) so the row is valid
                    #     and human-legible; fall back to "see_routing_plan" if no
                    #     destination can be extracted from the rule shape.
                    #   - CONFLICT: do NOT touch forward_to — keep whatever the
                    #     row already had (the column is omitted from DO UPDATE),
                    #     since routing_plan now drives routing.
                    placeholder = _first_leg_dest(rules[0]) or "see_routing_plan"

                    rcf_row = await conn.fetchrow(
                        """
                        INSERT INTO rcf_numbers
                            (did, customer_id, name, forward_to, routing_plan)
                        VALUES ($1, $2::int, $3, $4, $5::jsonb)
                        ON CONFLICT (did) DO UPDATE SET
                            routing_plan = EXCLUDED.routing_plan,
                            customer_id = EXCLUDED.customer_id,
                            name = EXCLUDED.name
                        RETURNING id
                        """,
                        did, customer_id, name, placeholder, compiled_json,
                    )
                    sink_ref = rcf_row["id"]
                    logger.info(
                        "publish flow %s: rcf_numbers RICH upsert did=%s -> "
                        "routing_plan rules=%d fallback=%s (forward_to placeholder=%s, "
                        "sink_ref=%s)",
                        flow_id, did, len(rules), fallback.get("type"),
                        placeholder, sink_ref,
                    )
            elif product == "ucaas":
                # UCaaS Find-Me/Follow-Me sink = the extension's ring_plan column
                # (migration 28). The compiled artifact is the FLAT ring plan
                # (CALL_FLOW_BUILDER_PLAN §12 contract, snake_case keys exactly):
                #   {strategy, ring_timeout, legs:[{to, timeout?}], fallback}
                # The FreeSWITCH Lua reads extensions.ring_plan per call (PG, no
                # Redis cache for extensions today) so there is NO cache step.
                if not did:
                    raise HTTPException(
                        status_code=400,
                        detail="entry DID is required to publish a ucaas flow",
                    )
                # Resolve the target extension by the entry DID. The DID must
                # already be assigned to an extension (extensions.assigned_did).
                ext_row = await conn.fetchrow(
                    "SELECT id FROM extensions WHERE assigned_did = $1", did,
                )
                if ext_row is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"no extension is assigned DID {did}; "
                               "assign the DID to an extension before publishing",
                    )
                ext_id = ext_row["id"]

                # Validate the compiled ring plan: strategy + non-empty legs.
                strategy = body.compiled.get("strategy")
                if strategy not in ("sequential", "parallel"):
                    raise HTTPException(
                        status_code=400,
                        detail="compiled.strategy must be 'sequential' or 'parallel'",
                    )
                legs = body.compiled.get("legs")
                if not isinstance(legs, list) or len(legs) == 0:
                    raise HTTPException(
                        status_code=400,
                        detail="compiled.legs must be a non-empty array",
                    )

                await conn.execute(
                    "UPDATE extensions SET ring_plan = $1::jsonb WHERE id = $2",
                    compiled_json, ext_id,
                )
                sink_ref = ext_id
                logger.info(
                    "publish flow %s: extensions.ring_plan set did=%s ext_id=%s "
                    "strategy=%s legs=%d (sink_ref=%s)",
                    flow_id, did, ext_id, strategy, len(legs), sink_ref,
                )
            elif product == "trunk":
                # SIP-trunk inbound sink = trunk_dids.route_plan (migration 29).
                # DUAL-MODE publish, mirroring the rcf branch above. Mode is
                # detected purely by the presence of the `rules` key:
                #
                #  - SIMPLE (compiled has NO `rules` key): the FLAT route plan
                #    (CALL_FLOW_BUILDER_PLAN §12 contract, snake_case keys exactly):
                #      {strategy:"failover"|"parallel", timeout:int,
                #       endpoints:[{to, timeout?}]}
                #    Stored verbatim in trunk_dids.route_plan.
                #
                #  - RICH (compiled HAS a `rules` key): the rich artifact
                #      {rules:[{match,strategy,timeout,endpoints:[{to,timeout?}]}]}
                #    Stored verbatim in the SAME trunk_dids.route_plan column. A
                #    rules-keyed plan tells the runtime to evaluate the ordered
                #    match rules instead of the single flat route plan.
                #
                # Either mode writes route_plan verbatim (compiled_json) to the
                # same column. The FreeSWITCH Lua reads trunk_dids per call (PG
                # lookup; there is NO Redis cache for trunk_dids today — unlike
                # rcf_numbers) so there is NO cache-invalidation step here.
                if not did:
                    raise HTTPException(
                        status_code=400,
                        detail="entry DID is required to publish a trunk flow",
                    )
                # Resolve the trunk DID row by the entry DID. The DID must already
                # be assigned to a trunk (trunk_dids row exists). Mode-independent.
                td_row = await conn.fetchrow(
                    "SELECT id FROM trunk_dids WHERE did = $1", did,
                )
                if td_row is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"no trunk is assigned DID {did}; "
                               "assign the DID to a trunk before publishing",
                    )
                td_id = td_row["id"]

                is_rich = "rules" in body.compiled

                if not is_rich:
                    # ---- SIMPLE MODE -------------------------------------------
                    # Validate the flat route plan: strategy + non-empty endpoints.
                    strategy = body.compiled.get("strategy")
                    if strategy not in ("failover", "parallel"):
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.strategy must be 'failover' or 'parallel'",
                        )
                    endpoints = body.compiled.get("endpoints")
                    if not isinstance(endpoints, list) or len(endpoints) == 0:
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.endpoints must be a non-empty array",
                        )
                    await conn.execute(
                        "UPDATE trunk_dids SET route_plan = $1::jsonb WHERE id = $2",
                        compiled_json, td_id,
                    )
                    sink_ref = td_id
                    logger.info(
                        "publish flow %s: trunk_dids.route_plan SIMPLE set did=%s "
                        "td_id=%s strategy=%s endpoints=%d (sink_ref=%s)",
                        flow_id, did, td_id, strategy, len(endpoints), sink_ref,
                    )
                else:
                    # ---- RICH MODE ---------------------------------------------
                    # Validate: rules is a non-empty list. Stored verbatim.
                    rules = body.compiled.get("rules")
                    if not isinstance(rules, list) or len(rules) == 0:
                        raise HTTPException(
                            status_code=400,
                            detail="compiled.rules must be a non-empty array",
                        )
                    await conn.execute(
                        "UPDATE trunk_dids SET route_plan = $1::jsonb WHERE id = $2",
                        compiled_json, td_id,
                    )
                    sink_ref = td_id
                    logger.info(
                        "publish flow %s: trunk_dids.route_plan RICH set did=%s "
                        "td_id=%s rules=%d (sink_ref=%s)",
                        flow_id, did, td_id, len(rules), sink_ref,
                    )
            # else: other non-IVR products — no sink write yet (P2+ TODO).
            # compiled is still persisted on call_flows below so it is not lost.

            row = await conn.fetchrow(
                f"""
                UPDATE call_flows
                SET compiled = $1::jsonb, status = 'published', sink_ref = $2,
                    updated_at = now()
                WHERE id = $3
                RETURNING {_COLUMNS}
                """,
                compiled_json, sink_ref, flow_id,
            )

            # Snapshot this publish into call_flow_versions (migration 31) inside
            # the SAME transaction so a snapshot exists iff the publish committed.
            # Product-agnostic: every product records history here. `version` is a
            # per-flow monotonic publish counter (independent of call_flows.version,
            # which counts draft revisions). flow_graph + compiled are read back
            # from the row just updated above — call_flows.compiled now holds the
            # freshly published artifact — so no extra marshalling and the snapshot
            # is guaranteed to match what went live.
            await conn.execute(
                """
                INSERT INTO call_flow_versions (flow_id, version, flow_graph, compiled)
                SELECT
                    $1::int,
                    (SELECT COALESCE(MAX(version), 0) + 1
                       FROM call_flow_versions WHERE flow_id = $1::int),
                    flow_graph,
                    compiled
                FROM call_flows
                WHERE id = $1::int
                """,
                flow_id,
            )

    # After commit, invalidate the FreeSWITCH RCF route cache exactly like
    # rcf.py (update_rcf, rcf.py:335) so the new forward_to is picked up on the
    # next call. No-op when Redis is unavailable.
    if product == "rcf" and did:
        await cache.invalidate_rcf_cache(did)
        logger.info("publish flow %s: rcf cache invalidated for did=%s", flow_id, did)

    return _serialize(row)


# ---------------------------------------------------------------------------
# Flow simulator (dry-run rule/branch resolution — admin-only, read-only)
# ---------------------------------------------------------------------------
#
# Given a hypothetical caller + instant, resolve which rule/branch a flow's
# stored ``compiled`` artifact would fire WITHOUT placing a real call. It reuses
# the EXACT matchers the live runtime uses — schedule/caller via ivr.py's
# _schedule_matches/_caller_matches (through _first_match, which mirrors
# lib/rules.lua) and the TwiML via ivr.py's generate_xml — so the dry run agrees
# with production by construction.


class CallFlowSimulate(BaseModel):
    caller_id: Optional[str] = None
    now: Optional[str] = None  # ISO-8601; default = server's current UTC time


def _parse_now(raw: Optional[str]) -> datetime:
    """Parse the body's ISO-8601 ``now`` (naive -> UTC), default current UTC."""
    if not raw:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"invalid ISO-8601 now: {raw!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _leg_dests(legs: Any) -> list[str]:
    """Best-effort flatten ring/endpoint legs to destination strings for traces.
    Accepts a bare string, a list of strings, or a list of ``{to,...}`` objects."""
    if isinstance(legs, str):
        return [legs]
    out: list[str] = []
    if isinstance(legs, list):
        for leg in legs:
            if isinstance(leg, str) and leg:
                out.append(leg)
            elif isinstance(leg, dict):
                to = leg.get("to")
                if isinstance(to, str) and to:
                    out.append(to)
    return out


def _schedule_label(sched: Any) -> Optional[str]:
    if not isinstance(sched, dict):
        return None
    days = sched.get("days")
    if isinstance(days, list) and days:
        days_s = ",".join(str(d).strip().capitalize()[:3] for d in days)
    else:
        days_s = "every day"
    start, end = sched.get("start"), sched.get("end")
    tz = sched.get("tz") or "UTC"
    if start or end:
        return f"{days_s} {start or '00:00'}-{end or '24:00'} {tz}"
    return f"{days_s} all-day {tz}"


def _caller_label(cid: Any) -> Optional[str]:
    if not isinstance(cid, dict):
        return None
    bits = []
    if cid.get("equals") is not None:
        bits.append(f"caller=={cid['equals']}")
    if cid.get("prefix") is not None:
        bits.append(f"caller startswith {cid['prefix']}")
    return " & ".join(bits) if bits else None


def _match_label(match: Any) -> str:
    """Human label for a rule's ``match`` (mirrors what _rule_matches tests)."""
    if not isinstance(match, dict):
        return "catch-all"
    labels = []
    sl = _schedule_label(match.get("schedule"))
    if sl:
        labels.append(sl)
    cl = _caller_label(match.get("caller_id"))
    if cl:
        labels.append(cl)
    return "; ".join(labels) if labels else "catch-all"


def _fallback_label(fb: Any) -> str:
    if not isinstance(fb, dict):
        return "none"
    to = fb.get("to")
    return f"{fb.get('type')} {to}" if to else str(fb.get("type"))


def _rule_trace(rules: list, caller: Optional[str], now: datetime, idx: Optional[int]) -> list[str]:
    """Per-rule MATCH/SKIP lines, up to and including the matched rule (first
    match wins — later rules are never evaluated by the runtime, so they are not
    listed). When nothing matched, every rule is shown as SKIP."""
    now_s = now.isoformat()
    cid_s = caller if caller else "(none)"
    last = idx if idx is not None else len(rules) - 1
    lines = []
    for i, rule in enumerate(rules):
        if i > last:
            break
        verdict = "MATCH" if i == idx else "SKIP"
        label = _match_label(rule.get("match") if isinstance(rule, dict) else None)
        lines.append(
            f"Rule {i + 1} [{label}]: now={now_s}, caller={cid_s} -> {verdict}"
        )
    return lines


@router.post("/{flow_id}/simulate")
async def simulate_call_flow(
    flow_id: int,
    body: CallFlowSimulate,
    admin: dict = Depends(require_admin),
):
    """Dry-run a flow: given a hypothetical ``caller_id`` + ``now`` (ISO-8601),
    resolve which rule/branch fires and the resolved action from the flow's
    STORED ``compiled`` artifact — WITHOUT placing a real call.

    Per-product resolution (see CALL_FLOW_BUILDER_PLAN §12 compiled contracts):
      - ivr/api/conference -> render TwiML via generate_xml (schedule/condition
        nodes already resolve server-side) -> ``{kind:"twiml", xml}``.
      - rcf  -> rich (has ``rules``): first-match -> ``{kind:"route",
        matched_rule, ring, fallback}``; simple -> ``{kind:"route", forward_to,
        ring_timeout}``.
      - trunk -> rich (has ``rules``): first-match -> ``{kind:"route",
        matched_rule, endpoints, strategy, timeout}``; flat -> same shape with
        matched_rule=null.
      - ucaas -> ``{kind:"ring", strategy, legs, fallback}`` (no rules layer).
    Every response carries a human-readable ``trace`` explaining the evaluation.

    404 when the flow does not exist OR has no ``compiled`` artifact yet (never
    published / saved with a compile). Admin-only, read-only.
    """
    now = _parse_now(body.now)
    caller = body.caller_id

    row = await db.fetch_one(
        f"SELECT {_COLUMNS} FROM call_flows WHERE id = $1", flow_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Call flow not found")
    flow = _serialize(row)
    compiled = flow.get("compiled")
    if not compiled or not isinstance(compiled, dict):
        raise HTTPException(
            status_code=404,
            detail="Call flow has no compiled artifact (never published/compiled)",
        )
    product = flow["product"]

    header = (
        f"simulate flow {flow_id} product={product}: "
        f"now={now.isoformat()} caller={caller if caller else '(none)'}"
    )

    # Resolve per product into `result` (the discriminated payload) + `trace`.
    # The response envelope is the pinned contract: {product, result, trace}.

    # ---- ivr / api / conference: render TwiML server-side -------------------
    if product in IVR_SINK_PRODUCTS:
        xml = generate_xml(compiled, flow_id, caller=caller, now=now)
        node_count = len(compiled.get("nodes", []) or [])
        result = {"kind": "twiml", "xml": xml}
        trace = [
            header,
            f"-> rendered TwiML ({node_count} top-level node(s); "
            "schedule/condition branches resolved against now/caller)",
        ]

    # ---- rcf ----------------------------------------------------------------
    elif product == "rcf":
        if "rules" in compiled:
            rules = compiled.get("rules") or []
            rule, idx = _first_match(rules, caller, now)
            fallback = compiled.get("fallback")
            ring = rule.get("ring") if isinstance(rule, dict) else None
            trace = [header] + _rule_trace(rules, caller, now, idx)
            if ring is not None:
                strategy = ring.get("strategy") if isinstance(ring, dict) else None
                dests = _leg_dests(ring.get("legs") if isinstance(ring, dict) else ring)
                trace.append(
                    f"-> ring {strategy or '?'}: {', '.join(dests) or '(no legs)'} "
                    f"; fallback {_fallback_label(fallback)}"
                )
            else:
                trace.append(f"-> no rule matched; fallback {_fallback_label(fallback)}")
            result = {"kind": "route", "matched_rule": idx, "ring": ring, "fallback": fallback}
        else:
            forward_to = compiled.get("forward_to")
            ring_timeout = compiled.get("ring_timeout")
            trace = [header, f"-> forward_to {forward_to} (ring_timeout={ring_timeout})"]
            result = {"kind": "route", "forward_to": forward_to, "ring_timeout": ring_timeout}

    # ---- trunk --------------------------------------------------------------
    elif product == "trunk":
        if "rules" in compiled:
            rules = compiled.get("rules") or []
            rule, idx = _first_match(rules, caller, now)
            trace = [header] + _rule_trace(rules, caller, now, idx)
            if isinstance(rule, dict):
                strategy = rule.get("strategy")
                timeout = rule.get("timeout")
                endpoints = rule.get("endpoints")
                dests = _leg_dests(endpoints)
                trace.append(
                    f"-> {strategy or '?'} (timeout={timeout}): "
                    f"{', '.join(dests) or '(no endpoints)'}"
                )
                result = {"kind": "route", "matched_rule": idx, "endpoints": endpoints,
                          "strategy": strategy, "timeout": timeout}
            else:
                trace.append("-> no rule matched")
                result = {"kind": "route", "matched_rule": None, "endpoints": None,
                          "strategy": None, "timeout": None}
        else:
            strategy = compiled.get("strategy")
            timeout = compiled.get("timeout")
            endpoints = compiled.get("endpoints")
            dests = _leg_dests(endpoints)
            trace = [
                header,
                f"-> {strategy or '?'} (timeout={timeout}): "
                f"{', '.join(dests) or '(no endpoints)'}",
            ]
            result = {"kind": "route", "matched_rule": None, "endpoints": endpoints,
                      "strategy": strategy, "timeout": timeout}

    # ---- ucaas: flat Find-Me/Follow-Me ring plan (no rules layer today) -----
    elif product == "ucaas":
        strategy = compiled.get("strategy")
        legs = compiled.get("legs")
        fallback = compiled.get("fallback")
        dests = _leg_dests(legs)
        trace = [
            header,
            f"-> ring {strategy or '?'}: {', '.join(dests) or '(no legs)'} "
            f"; fallback {_fallback_label(fallback)}",
        ]
        result = {"kind": "ring", "strategy": strategy, "legs": legs, "fallback": fallback}

    else:
        # Unknown product (should be unreachable — CHECK-constrained on insert).
        raise HTTPException(
            status_code=400, detail=f"simulate not supported for product {product!r}"
        )

    return {"product": product, "result": result, "trace": trace}


# ---------------------------------------------------------------------------
# Version history (publish snapshots — migration 31)
# ---------------------------------------------------------------------------

@router.get("/{flow_id}/versions")
async def list_call_flow_versions(
    flow_id: int,
    admin: dict = Depends(require_admin),
):
    """List a flow's publish snapshots, newest first (metadata only — no graph).

    Each row is one past publish of this flow. `version` is the per-flow
    monotonic publish counter. Returns ``{items: [{version, published_at}],
    total}``. An empty list is returned for a flow that exists but has never
    been published (and also for a non-existent flow — listing is read-only).
    """
    rows = await db.fetch_all(
        """
        SELECT version, published_at, COUNT(*) OVER() AS total_count
        FROM call_flow_versions
        WHERE flow_id = $1
        ORDER BY version DESC
        """,
        flow_id,
    )
    total = rows[0]["total_count"] if rows else 0
    items = [{"version": r["version"], "published_at": r["published_at"]} for r in rows]
    return {"items": items, "total": total}


@router.get("/{flow_id}/versions/{version}")
async def get_call_flow_version(
    flow_id: int,
    version: int,
    admin: dict = Depends(require_admin),
):
    """Fetch a single publish snapshot — the full flow_graph + compiled artifact
    exactly as they were published under this version. 404 if absent."""
    row = await db.fetch_one(
        """
        SELECT version, flow_graph, compiled, published_at
        FROM call_flow_versions
        WHERE flow_id = $1 AND version = $2
        """,
        flow_id, version,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Call flow version not found")
    out = dict(row)
    for field in ("flow_graph", "compiled"):
        val = out.get(field)
        if isinstance(val, str):
            out[field] = json.loads(val)
    return out


@router.post("/{flow_id}/versions/{version}/restore")
async def restore_call_flow_version(
    flow_id: int,
    version: int,
    admin: dict = Depends(require_admin),
):
    """Restore a past publish snapshot back onto the editable flow.

    Loads the snapshot's ``flow_graph`` (and ``compiled``) back onto the
    ``call_flows`` row, sets ``status='draft'``, and bumps ``call_flows.version``
    (the draft-revision counter) — exactly like an ordinary draft edit. This is a
    DRAFT action: it does NOT touch the live product sink. The runtime keeps
    serving whatever was last published until the operator re-publishes this
    restored draft. Done in a transaction so the read of the snapshot and the
    write to call_flows are atomic. Returns the updated CallFlow.
    """
    # Qualify the RETURNING projection with the call_flows alias `c`: the
    # UPDATE ... FROM join shares column names (id/version/flow_graph/compiled)
    # with call_flow_versions, so unqualified names would be ambiguous. asyncpg
    # still names the returned columns by their base name, so _serialize works.
    returning_cols = ", ".join(f"c.{col.strip()}" for col in _COLUMNS.split(","))
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                f"""
                UPDATE call_flows c
                SET flow_graph = v.flow_graph,
                    compiled = v.compiled,
                    status = 'draft',
                    version = c.version + 1,
                    updated_at = now()
                FROM call_flow_versions v
                WHERE c.id = $1 AND v.flow_id = $1 AND v.version = $2
                RETURNING {returning_cols}
                """,
                flow_id, version,
            )
    if not row:
        # Either the flow or the requested version does not exist.
        raise HTTPException(status_code=404, detail="Call flow version not found")
    return _serialize(row)


@router.delete("/{flow_id}", status_code=204)
async def delete_call_flow(
    flow_id: int,
    admin: dict = Depends(require_admin),
):
    """Delete a call flow. Returns 204. (The product sink row, if any, is left
    intact so a published runtime keeps serving until explicitly removed.)"""
    result = await db.execute("DELETE FROM call_flows WHERE id = $1", flow_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Call flow not found")
    return Response(status_code=204)
