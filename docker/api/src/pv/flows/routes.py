"""The flow routes of ``/v2`` (contract F3). Portal-only: a signed-in user,
never an API key, and not part of the public reference.

Handlers stay thin; the rules are in ``pv.flows.store`` and ``pv.flows.graph``.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import ORJSONResponse, Response

from pv.auth import Caller, session_caller
from pv.errors import CATALOGUE, PVError, envelope, request_id_of
from pv.flows import graph as g, store, templates
from pv.pagination import Page, paged
from pv.schemas import iso_z

router = APIRouter(include_in_schema=False)


async def flow_invalid_response(request: Request, exc: store.FlowInvalid) -> ORJSONResponse:
    """422 ``flow_invalid``: the envelope plus the top-level ``issues``."""
    status, default = CATALOGUE["flow_invalid"]
    body = envelope("flow_invalid", exc.message or default, request_id_of(request))
    body["issues"] = exc.issues
    return ORJSONResponse(status_code=status, content=body)


def _out(flow: dict) -> dict:
    return {**flow, "updated_at": iso_z(flow["updated_at"])}


def _object(body: Any) -> dict:
    if not isinstance(body, dict):
        raise PVError("invalid_request", "The request body must be a JSON object.")
    return body


def _only(body: dict, allowed: tuple) -> None:
    extra = sorted(k for k in body if k not in allowed)
    if extra:
        raise PVError("invalid_request", f"{extra[0]}: unknown field")


def _name(value: Any) -> str:
    try:
        return g.check_name(value)
    except ValueError as exc:
        raise PVError("invalid_request", str(exc)) from None


@router.get("/flows")
async def list_flows(page: Page = Depends(), c: Caller = session_caller):
    before = page.position[0] if page.position else None
    if before is not None and not isinstance(before, int):
        raise PVError("invalid_cursor")
    rows = await store.list_flows(c.customer_id, page.limit, before)
    return paged(rows, page.limit, lambda r: [r["id"]], lambda r: _out(store.summary(r)))


@router.get("/flows/templates")
async def list_templates(c: Caller = session_caller):
    return {"data": templates.listing()}


@router.post("/flows", status_code=201)
async def create_flow(body: Any = Body(...), c: Caller = session_caller):
    body = _object(body)
    _only(body, ("name", "template"))
    template = body.get("template")
    if template is not None and not isinstance(template, str):
        raise PVError("unknown_template")
    return _out(await store.create_flow(c.customer_id, c.user_id, _name(body.get("name")),
                                        template))


@router.get("/flows/{flow_id}")
async def get_flow(flow_id: str, c: Caller = session_caller):
    return _out(await store.get_flow(c.customer_id, flow_id))


@router.put("/flows/{flow_id}")
async def save_flow(flow_id: str, body: Any = Body(...), c: Caller = session_caller):
    """Saves the draft. Problems that do not stop a save come back in
    ``issues``; they stop a publish."""
    body = _object(body)
    _only(body, ("name", "graph"))
    if "name" not in body and "graph" not in body:
        raise PVError("invalid_request", "No field to change.")
    name = _name(body["name"]) if "name" in body else None
    graph = body.get("graph")
    if "graph" in body and graph is None:
        raise PVError("invalid_request", "graph: must be an object")
    return _out(await store.save_flow(c.customer_id, c.user_id, flow_id, name=name, graph=graph))


@router.post("/flows/{flow_id}/publish")
async def publish_flow(flow_id: str, c: Caller = session_caller):
    return _out(await store.publish_flow(c.customer_id, c.user_id, flow_id))


@router.post("/flows/{flow_id}/duplicate", status_code=201)
async def duplicate_flow(flow_id: str, c: Caller = session_caller):
    return _out(await store.duplicate_flow(c.customer_id, c.user_id, flow_id))


@router.get("/flows/{flow_id}/versions")
async def list_versions(flow_id: str, c: Caller = session_caller):
    rows = await store.list_versions(c.customer_id, flow_id)
    return {"data": [{**v, "published_at": iso_z(v["published_at"])} for v in rows]}


@router.post("/flows/{flow_id}/versions/{version}/restore")
async def restore_version(flow_id: str, version: str, c: Caller = session_caller):
    if not (version.isascii() and version.isdigit() and len(version) <= 9 and int(version) >= 1):
        raise PVError("flow_version_not_found")
    return _out(await store.restore_version(c.customer_id, c.user_id, flow_id, int(version)))


@router.delete("/flows/{flow_id}", status_code=204)
async def delete_flow(flow_id: str, c: Caller = session_caller):
    await store.delete_flow(c.customer_id, c.user_id, flow_id)
    return Response(status_code=204)
