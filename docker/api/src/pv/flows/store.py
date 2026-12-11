"""Flows in the database (contract F3, F7): the draft, the published
versions, and what numbers and calls need from a flow.

Every read and write names the customer; another customer's flow is the same
404 as one that does not exist. The draft is recompiled on every save, a
publish writes an immutable version, a delete is soft.
"""
from __future__ import annotations

import logging
from typing import Any, Mapping, Optional, Sequence

import orjson

from db import database as db
from pv.errors import PVError, declare
from pv.flows import compiler, graph as g, templates, urls
from services import number_ownership

logger = logging.getLogger(__name__)

MAX_FLOWS_PER_CUSTOMER = 50

declare("flow_not_found", 404, "Flow not found.")
declare("flow_invalid", 422, "The flow has problems that must be fixed first.")
declare("flow_in_use", 409, "A number is using this flow. Point the number somewhere else first.")
declare("flow_not_published", 409, "The flow has not been published yet.")
declare("too_many_flows", 409, "The account holds the maximum number of flows.")
declare("flow_version_not_found", 404, "That version of the flow does not exist.")
declare("unknown_template", 422, "That starting point does not exist.")


class FlowInvalid(Exception):
    """422 ``flow_invalid``: the usual envelope plus the top-level ``issues``."""

    def __init__(self, issues: Sequence[dict], message: Optional[str] = None):
        self.issues = list(issues)
        self.message = message
        super().__init__("flow_invalid")


_SELECT = """
    SELECT f.id, f.flow_id, f.customer_id, f.name, f.draft_graph::text AS draft_graph,
           f.draft_ok, f.draft_hash, f.live_version, f.created_at, f.updated_at,
           v.content_hash AS live_hash,
           ARRAY(SELECT a.did FROM api_dids a
                  WHERE a.flow_id = f.flow_id AND a.customer_id = f.customer_id
                  ORDER BY a.did) AS numbers
      FROM pv_flows f
      LEFT JOIN pv_flow_versions v ON v.flow_pk = f.id AND v.version = f.live_version
"""


async def context(customer_id: int) -> g.Context:
    """What validation needs to know about the customer, read now."""
    row = await db.fetch_one(
        "SELECT international_calling_enabled FROM customers WHERE id = $1::int", customer_id)
    return g.Context(
        owned_numbers=frozenset(await number_ownership.owned_numbers(customer_id)),
        international_enabled=bool(row and row["international_calling_enabled"]),
    )


def evaluate(graph: Any, ctx: g.Context) -> tuple[g.Result, Optional[dict], Optional[str]]:
    """Validate and compile: (result, plan or None, content hash or None)."""
    result = g.validate(graph, ctx)
    plan = compiler.compile_plan(result)
    return result, plan, compiler.content_hash(plan) if plan is not None else None


def summary(row: Mapping) -> dict:
    live = row["live_version"]
    return {
        "id": row["flow_id"],
        "name": row["name"],
        "status": "live" if live is not None else "draft",
        "live_version": live,
        "has_unpublished_changes": live is None or row["draft_hash"] is None
        or row["draft_hash"] != row["live_hash"],
        "numbers": list(row["numbers"] or []),
        "updated_at": row["updated_at"],
    }


def full(row: Mapping, issues: Sequence[dict]) -> dict:
    return {**summary(row), "graph": orjson.loads(row["draft_graph"]), "issues": list(issues)}


async def _row(conn, customer_id: int, flow_id: str, *, lock: bool = False) -> dict:
    if not urls.is_flow_id(flow_id):
        raise PVError("flow_not_found")
    if lock:
        locked = await conn.fetchval(
            """SELECT id FROM pv_flows
                WHERE flow_id = $1::text AND customer_id = $2::int AND deleted_at IS NULL
                  FOR UPDATE""", flow_id, customer_id)
        if locked is None:
            raise PVError("flow_not_found")
    row = await conn.fetchrow(
        _SELECT + " WHERE f.flow_id = $1::text AND f.customer_id = $2::int AND f.deleted_at IS NULL",
        flow_id, customer_id)
    if row is None:
        raise PVError("flow_not_found")
    return dict(row)


async def _audit(conn, action: str, flow_id: str, customer_id: int, user_id: Optional[int],
                 detail: Optional[Mapping] = None) -> None:
    """One ``admin_audit_log`` row, in the transaction of the change."""
    await conn.execute(
        """INSERT INTO admin_audit_log (actor_user_id, action, target_type, target_id, detail)
           VALUES ($1::int, $2::text, 'pv_flow', $3::text, $4::jsonb)""",
        user_id, action, flow_id,
        orjson.dumps({"customer_id": customer_id, **dict(detail or {})}).decode())


async def audit_number(conn, action: str, flow_id: str, customer_id: int, did: str,
                       user_id: Optional[int], key_id: Optional[int]) -> None:
    """``pv_flow_attach`` / ``pv_flow_detach``: a number started or stopped
    using a flow."""
    detail: dict = {"did": did}
    if key_id is not None:
        detail["key_id"] = key_id
    await _audit(conn, action, flow_id, customer_id, user_id, detail)


async def list_flows(customer_id: int, limit: int, before_id: Optional[int]) -> list[dict]:
    rows = await db.fetch_all(
        _SELECT + """ WHERE f.customer_id = $1::int AND f.deleted_at IS NULL
                        AND ($2::bigint IS NULL OR f.id < $2::bigint)
                      ORDER BY f.id DESC LIMIT $3::int""",
        customer_id, before_id, limit + 1)
    return [dict(r) for r in rows]


async def get_flow(customer_id: int, flow_id: str) -> dict:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        row = await _row(conn, customer_id, flow_id)
    result = g.validate(orjson.loads(row["draft_graph"]), await context(customer_id))
    return full(row, result.issues)


async def _insert(conn, customer_id: int, user_id: Optional[int], name: str, graph: dict,
                  ctx: g.Context) -> tuple[dict, list[dict]]:
    # One at a time per customer, so two requests cannot both take the last place.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('pv_flows'), $1::int)", customer_id)
    held = await conn.fetchval(
        "SELECT COUNT(*) FROM pv_flows WHERE customer_id = $1::int AND deleted_at IS NULL",
        customer_id)
    if held >= MAX_FLOWS_PER_CUSTOMER:
        raise PVError("too_many_flows")
    result, plan, digest = evaluate(graph, ctx)
    flow_id = urls.new_flow_id()
    await conn.execute(
        """INSERT INTO pv_flows (flow_id, customer_id, name, draft_graph, draft_plan, draft_ok,
                                 draft_hash, created_by, updated_by)
           VALUES ($1::text, $2::int, $3::text, $4::jsonb, $5::jsonb, $6::bool, $7::text,
                   $8::int, $8::int)""",
        flow_id, customer_id, name, orjson.dumps(graph).decode(),
        orjson.dumps(plan).decode() if plan is not None else None, plan is not None, digest,
        user_id)
    return await _row(conn, customer_id, flow_id), result.issues


async def create_flow(customer_id: int, user_id: Optional[int], name: str,
                      template: Optional[str]) -> dict:
    key = templates.DEFAULT if template is None else template
    if key not in templates.KEYS:
        raise PVError("unknown_template")
    ctx = await context(customer_id)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row, issues = await _insert(conn, customer_id, user_id, name,
                                        templates.graph_of(key), ctx)
    return full(row, issues)


async def duplicate_flow(customer_id: int, user_id: Optional[int], flow_id: str) -> dict:
    ctx = await context(customer_id)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            source = await _row(conn, customer_id, flow_id)
            suffix = " (copy)"
            name = source["name"][:g.MAX_NAME - len(suffix)] + suffix
            row, issues = await _insert(conn, customer_id, user_id, name,
                                        orjson.loads(source["draft_graph"]), ctx)
    return full(row, issues)


async def _store_draft(conn, row: Mapping, user_id: Optional[int], graph: Any,
                       ctx: g.Context) -> g.Result:
    result, plan, digest = evaluate(graph, ctx)
    if result.refuses_save:
        raise FlowInvalid([i for i in result.issues if i["code"] in g.SAVE_BLOCKING_CODES],
                          "The flow could not be saved.")
    await conn.execute(
        """UPDATE pv_flows
              SET draft_graph = $2::jsonb, draft_plan = $3::jsonb, draft_ok = $4::bool,
                  draft_hash = $5::text, updated_by = $6::int, updated_at = NOW()
            WHERE id = $1::bigint""",
        row["id"], orjson.dumps(graph).decode(),
        orjson.dumps(plan).decode() if plan is not None else None, plan is not None, digest,
        user_id)
    return result


async def save_flow(customer_id: int, user_id: Optional[int], flow_id: str, *,
                    name: Optional[str], graph: Optional[Any]) -> dict:
    """Save the draft. Only a graph that cannot be stored at all is refused;
    everything else is kept and its problems returned in ``issues``."""
    ctx = await context(customer_id)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await _row(conn, customer_id, flow_id, lock=True)
            if graph is not None:
                result = await _store_draft(conn, row, user_id, graph, ctx)
            else:
                result = g.validate(orjson.loads(row["draft_graph"]), ctx)
            if name is not None and name != row["name"]:
                await conn.execute(
                    "UPDATE pv_flows SET name = $2::text, updated_by = $3::int, updated_at = NOW() "
                    "WHERE id = $1::bigint", row["id"], name, user_id)
            row = await _row(conn, customer_id, flow_id)
    return full(row, result.issues)


async def publish_flow(customer_id: int, user_id: Optional[int], flow_id: str) -> dict:
    """Validate the draft as it is now, compile it and make it the live
    version. 422 ``flow_invalid`` (with the issues) while it has an error. A
    draft that already is the live version publishes nothing new."""
    ctx = await context(customer_id)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await _row(conn, customer_id, flow_id, lock=True)
            graph = orjson.loads(row["draft_graph"])
            result, plan, digest = evaluate(graph, ctx)
            if plan is None:
                await conn.execute(
                    "UPDATE pv_flows SET draft_plan = NULL, draft_ok = FALSE, draft_hash = NULL "
                    "WHERE id = $1::bigint", row["id"])
                invalid = FlowInvalid(result.issues)
            else:
                invalid = None
                if row["live_version"] is None or digest != row["live_hash"]:
                    version = 1 + (await conn.fetchval(
                        "SELECT COALESCE(MAX(version), 0) FROM pv_flow_versions "
                        "WHERE flow_pk = $1::bigint", row["id"]))
                    await conn.execute(
                        """INSERT INTO pv_flow_versions
                               (flow_pk, version, graph, plan, content_hash, compiler_version,
                                published_by)
                           VALUES ($1::bigint, $2::int, $3::jsonb, $4::jsonb, $5::text, $6::int,
                                   $7::int)""",
                        row["id"], version, orjson.dumps(graph).decode(),
                        orjson.dumps(plan).decode(), digest, compiler.COMPILER_VERSION, user_id)
                    await conn.execute(
                        """UPDATE pv_flows
                              SET live_version = $2::int, draft_plan = $3::jsonb, draft_ok = TRUE,
                                  draft_hash = $4::text, updated_by = $5::int, updated_at = NOW()
                            WHERE id = $1::bigint""",
                        row["id"], version, orjson.dumps(plan).decode(), digest, user_id)
                    await _audit(conn, "pv_flow_publish", flow_id, customer_id, user_id,
                                 {"version": version, "content_hash": digest})
                row = await _row(conn, customer_id, flow_id)
    if invalid is not None:
        raise invalid
    return full(row, result.issues)


async def list_versions(customer_id: int, flow_id: str) -> list[dict]:
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        row = await _row(conn, customer_id, flow_id)
        versions = await conn.fetch(
            """SELECT v.version, v.published_at,
                      CASE WHEN u.customer_id = $2::int THEN u.name END AS published_by
                 FROM pv_flow_versions v
                 LEFT JOIN users u ON u.id = v.published_by
                WHERE v.flow_pk = $1::bigint
                ORDER BY v.version DESC""",
            row["id"], customer_id)
    return [{"version": v["version"], "published_at": v["published_at"],
             "published_by": v["published_by"], "is_live": v["version"] == row["live_version"]}
            for v in versions]


async def restore_version(customer_id: int, user_id: Optional[int], flow_id: str,
                          version: int) -> dict:
    """The draft becomes that version's graph. Nothing is published."""
    ctx = await context(customer_id)
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await _row(conn, customer_id, flow_id, lock=True)
            stored = await conn.fetchval(
                "SELECT graph::text FROM pv_flow_versions "
                "WHERE flow_pk = $1::bigint AND version = $2::int", row["id"], version)
            if stored is None:
                raise PVError("flow_version_not_found")
            result = await _store_draft(conn, row, user_id, orjson.loads(stored), ctx)
            row = await _row(conn, customer_id, flow_id)
    return full(row, result.issues)


async def delete_flow(customer_id: int, user_id: Optional[int], flow_id: str) -> None:
    """Soft delete. 409 ``flow_in_use`` while a number uses the flow."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await _row(conn, customer_id, flow_id, lock=True)
            if await conn.fetchval(
                    "SELECT 1 FROM api_dids WHERE flow_id = $1::text LIMIT 1", flow_id):
                raise PVError("flow_in_use")
            await conn.execute(
                "UPDATE pv_flows SET deleted_at = NOW(), updated_by = $2::int, updated_at = NOW() "
                "WHERE id = $1::bigint", row["id"], user_id)
            await _audit(conn, "pv_flow_delete", flow_id, customer_id, user_id,
                         {"name": row["name"]})


# ---------------------------------------------------------------------------
# What numbers and calls need
# ---------------------------------------------------------------------------

async def for_number(conn, customer_id: int, flow_id: Any) -> dict:
    """The flow a number is about to use: the customer's, with a live version.
    Holds the flow's row (FOR SHARE) until the transaction ends, so it cannot
    be deleted in between. Returns ``flow_id``, ``name`` and ``voice_url``."""
    if not urls.is_flow_id(flow_id):
        raise PVError("flow_not_found")
    row = await conn.fetchrow(
        """SELECT f.flow_id, f.name, f.live_version, c.account_sid
             FROM pv_flows f JOIN customers c ON c.id = f.customer_id
            WHERE f.flow_id = $1::text AND f.customer_id = $2::int AND f.deleted_at IS NULL
              FOR SHARE OF f""", flow_id, customer_id)
    if row is None:
        raise PVError("flow_not_found")
    if row["live_version"] is None:
        raise PVError("flow_not_published")
    return {"flow_id": row["flow_id"], "name": row["name"],
            "voice_url": urls.number_url(row["account_sid"], row["flow_id"])}


async def for_call(customer_id: int, flow_id: Any, *, draft: bool) -> dict:
    """The flow and version a placed call starts on (0 = the draft). Returns
    ``flow_id``, ``version`` and ``voice_url``."""
    if not urls.is_flow_id(flow_id):
        raise PVError("flow_not_found")
    row = await db.fetch_one(
        """SELECT f.flow_id, f.live_version, f.draft_ok, f.draft_graph::text AS draft_graph,
                  (f.draft_plan IS NOT NULL) AS has_plan, c.account_sid
             FROM pv_flows f JOIN customers c ON c.id = f.customer_id
            WHERE f.flow_id = $1::text AND f.customer_id = $2::int AND f.deleted_at IS NULL""",
        flow_id, customer_id)
    if row is None:
        raise PVError("flow_not_found")
    if draft:
        if not (row["draft_ok"] and row["has_plan"]):
            result = g.validate(orjson.loads(row["draft_graph"]), await context(customer_id))
            raise FlowInvalid(result.errors)
        version = 0
    else:
        if row["live_version"] is None:
            raise PVError("flow_not_published")
        version = int(row["live_version"])
    return {"flow_id": row["flow_id"], "version": version,
            "voice_url": urls.call_url(row["account_sid"], row["flow_id"], version)}


async def plan_for_document(flow_id: str, version: Optional[int]) -> Optional[dict]:
    """What the document route needs: the flow's customer, their account SID
    and the plan of ``version`` (None = whatever is live, 0 = the draft).
    None when there is no such flow. ``plan`` is None when that version has
    nothing to run. A deleted flow keeps serving the versions calls started
    on; it has no draft and nothing live."""
    row = await db.fetch_one(
        """SELECT f.id, f.customer_id, f.live_version, f.deleted_at,
                  f.draft_plan::text AS draft_plan, c.account_sid
             FROM pv_flows f JOIN customers c ON c.id = f.customer_id
            WHERE f.flow_id = $1::text""", flow_id)
    if row is None:
        return None
    out = {"customer_id": row["customer_id"], "account_sid": row["account_sid"],
           "version": None, "plan": None}
    if version is None:
        if row["deleted_at"] is not None or row["live_version"] is None:
            return out
        version = int(row["live_version"])
    out["version"] = version
    if version == 0:
        if row["deleted_at"] is None and row["draft_plan"] is not None:
            out["plan"] = orjson.loads(row["draft_plan"])
        return out
    stored = await db.fetch_one(
        "SELECT plan::text AS plan FROM pv_flow_versions "
        "WHERE flow_pk = $1::bigint AND version = $2::int", row["id"], version)
    if stored is not None:
        out["plan"] = orjson.loads(stored["plan"])
    return out


async def rebuild_voice_urls() -> int:
    """Startup, idempotent: write every stored flow voice URL again from its
    flow id, so a changed ``FS_API_BASE_URL`` does not strand a number or a
    call that has not started. Returns the number of rows changed."""
    changed = 0
    numbers = await db.fetch_all(
        """SELECT a.id, a.voice_url, a.flow_id, c.account_sid
             FROM api_dids a JOIN customers c ON c.id = a.customer_id
            WHERE a.flow_id IS NOT NULL""")
    for row in numbers:
        url = urls.number_url(row["account_sid"], row["flow_id"])
        if row["voice_url"] != url:
            await db.execute(
                "UPDATE api_dids SET voice_url = $2::text, voice_method = 'POST' "
                "WHERE id = $1::int AND flow_id = $3::text", row["id"], url, row["flow_id"])
            changed += 1
    queued = await db.fetch_all(
        """SELECT p.call_sid, p.voice_url, p.flow_id, p.flow_version, c.account_sid
             FROM pv_calls p JOIN customers c ON c.id = p.customer_id
            WHERE p.flow_id IS NOT NULL AND p.flow_version IS NOT NULL
              AND p.direction = 'outbound-api' AND p.status = 'queued'""")
    for row in queued:
        url = urls.call_url(row["account_sid"], row["flow_id"], row["flow_version"])
        if row["voice_url"] != url:
            await db.execute(
                "UPDATE pv_calls SET voice_url = $2::text WHERE call_sid = $1::text "
                "AND status = 'queued'", row["call_sid"], url)
            changed += 1
    return changed
