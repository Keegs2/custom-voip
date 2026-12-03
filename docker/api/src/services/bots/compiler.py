"""The plan compiler (contract B5) — the ONLY writer of plans.

``compile_plan(draft, ctx, version)`` turns a VALID bot draft into the JSON
plan FreeSWITCH runs. It is pure: same input, same plan, no I/O. The engine
reads nothing but the plan (and, for an outbound call, the contact row), so the
plan carries everything: the assembled system text, the greeting, the routes
the model may use, the details it may save, opening hours, the on-call roster.

``version`` is the published version number, or 0 for the draft a test call
runs (B6: ``bot_version`` is 0 for a test of a draft).
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Optional

from services.bots import instructions as ins
from services.bots import molds, speech
from services.bots.validation import (
    BotDraft, CustomerContext, ON_CALL_ROUTE, RING_SECONDS_DEFAULT, validate_bot,
)

PLAN_VERSION = 1

#: Phrases that mean "a person, please" for guided bots with a main line.
DEFAULT_HAND_OFF_PHRASES = ["operator", "representative", "a real person", "speak to someone"]

URGENT_FIELD = {"id": "urgent", "label": "Urgent", "type": "yes_no", "required": False,
                "choices": None}


class PlanCompileError(ValueError):
    """The draft is not valid; ``issues`` says why."""

    def __init__(self, issues):
        super().__init__(f"{len(issues)} issue(s)")
        self.issues = issues


# ---------------------------------------------------------------------------
# Normalisers (validated input -> plan shapes)
# ---------------------------------------------------------------------------
def _route(r: dict) -> dict:
    ring = r.get("ring_seconds")
    return {"id": r["id"], "label": r["label"].strip(), "kind": r["kind"],
            "target": r["target"], "ring_seconds": ring if ring is not None else RING_SECONDS_DEFAULT}


def _routes(value) -> list[dict]:
    return [_route(r) for r in (value or [])]


def _collect_field(f: dict) -> dict:
    return {"id": f["id"], "label": f["label"].strip(), "type": f["type"],
            "required": bool(f.get("required")),
            "choices": list(f["choices"]) if f["type"] == "choice" else None}


def _group(gid: str, label: str, fields: list[dict], *, add_urgent: Optional[bool] = None) -> dict:
    out = [_collect_field(f) for f in fields]
    if add_urgent is not None and not any(f["id"] == "urgent" for f in out):
        out.append(dict(URGENT_FIELD, required=add_urgent))
    return {"id": gid, "label": label, "fields": out}


def _hours(h: dict) -> dict:
    weekly = sorted(({"day": int(r["day"]), "open": r["open"], "close": r["close"]}
                     for r in h.get("weekly") or []),
                    key=lambda r: (r["day"], r["open"]))
    return {"time_zone": h["time_zone"], "weekly": weekly,
            "holidays": sorted(set(h.get("holidays") or []))}


def _roster(r: dict) -> dict:
    tiers = [{"label": t["label"].strip(), "route_ids": list(t["route_ids"]),
              "ring_seconds": t.get("ring_seconds") or RING_SECONDS_DEFAULT}
             for t in r["tiers"]]
    shifts = [{"days": sorted(s["days"]), "start": s["start"], "end": s["end"],
               "tier_route_ids": [list(ids) for ids in s["tier_route_ids"]]}
              for s in r.get("shifts") or []]
    return {"time_zone": r["time_zone"], "tiers": tiers, "shifts": shifts}


def _text(value) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _greeting(mold_id: str, answers: dict, business: str) -> str:
    return _text(answers.get("greeting")) or molds.DEFAULT_GREETINGS[mold_id].format(
        business=business)


def _base_plan(draft: BotDraft, ctx: CustomerContext, bot_id: int, version: int,
               mold_id: str, direction: str) -> dict:
    return {
        "plan_version": PLAN_VERSION, "bot_id": int(bot_id), "version": int(version),
        "customer_id": int(ctx.customer_id), "mold": mold_id, "direction": direction,
        "language": draft.language, "voice": draft.voice, "model": None, "temperature": None,
        "instructions": "", "greeting": "",
        "confirm_before_routing": True, "allow_interrupt": True, "hand_off_phrases": [],
        "routes": [], "fallback_route": None, "collect": [],
        "hours": None, "open_route": None, "on_call": None, "outbound": None,
    }


# ---------------------------------------------------------------------------
# Per mold
# ---------------------------------------------------------------------------
def _receptionist(plan: dict, a: dict) -> tuple[str, str]:
    business = a["business_name"].strip()
    operator = (_routes(a.get("operator")) or [None])[0]
    take = a.get("take_messages") is not False
    plan["routes"] = _routes(a.get("routes")) + ([operator] if operator else [])
    plan["fallback_route"] = operator["id"] if operator else None
    plan["hand_off_phrases"] = list(DEFAULT_HAND_OFF_PHRASES) if operator else []
    plan["collect"] = [_group("message", "Message", a["message_fields"])] if take else []
    plan["greeting"] = _greeting("receptionist", a, business)
    flow = ins.receptionist_flow(business, plan["greeting"], operator=operator,
                                 take_messages=take)
    return business, flow


def _after_hours(plan: dict, a: dict) -> tuple[str, str]:
    business = a["business_name"].strip()
    daytime = _routes(a["daytime_route"])[0]
    urgent = (_routes(a.get("urgent_route")) or [None])[0]
    plan["routes"] = [daytime] + ([urgent] if urgent else [])
    plan["open_route"] = daytime["id"]
    plan["hours"] = _hours(a["opening_hours"])
    plan["collect"] = [_group("message", "Message", a["message_fields"],
                              add_urgent=False if urgent else None)]
    plan["greeting"] = _greeting("after_hours", a, business)
    flow = ins.after_hours_flow(business, plan["greeting"],
                                hours_text=speech.spoken_hours(plan["hours"]),
                                daytime=daytime, urgent=urgent,
                                urgent_rules=_text(a.get("urgent_rules")))
    return business, flow


def _on_call(plan: dict, a: dict) -> tuple[str, str]:
    business = a["business_name"].strip()
    plan["routes"] = _routes(a["people"])
    plan["on_call"] = _roster(a["roster"])
    group = _group("incident", "Incident", a["incident_fields"], add_urgent=True)
    plan["collect"] = [group]
    plan["greeting"] = _greeting("on_call", a, business)
    flow = ins.on_call_flow(business, plan["greeting"], urgency_rules=a["urgency_rules"],
                            ring_always=a.get("non_urgent") == "ring",
                            detail_labels=[f["label"] for f in group["fields"]
                                           if f["id"] != "urgent"])
    return business, flow


def _faq(plan: dict, a: dict) -> tuple[str, str]:
    business = a["business_name"].strip()
    routes = _routes(a.get("routes"))
    operator = (_routes(a.get("operator")) or [None])[0]
    take = a.get("take_messages") is not False
    plan["routes"] = routes + ([operator] if operator else [])
    plan["fallback_route"] = operator["id"] if operator else None
    plan["hand_off_phrases"] = list(DEFAULT_HAND_OFF_PHRASES) if operator else []
    plan["collect"] = [_group("message", "Message", a["message_fields"])] if take else []
    plan["greeting"] = _greeting("faq", a, business)
    flow = ins.faq_flow(business, plan["greeting"], faqs=a["faqs"], has_routes=bool(routes),
                        operator=operator, take_messages=take)
    return business, flow


def _operations_worker(plan: dict, a: dict) -> tuple[str, str]:
    business = a["business_name"].strip()
    group = _group("outcome", "Call outcome", a["outcome_fields"])
    leave = a.get("leave_voicemail") is True
    plan["collect"] = [group]
    plan["outbound"] = {"purpose": a["purpose"].strip(), "leave_voicemail": leave}
    plan["greeting"] = _greeting("operations_worker", {}, business)
    flow = ins.operations_flow(business, plan["greeting"], call_type=a.get("call_type") or "confirm",
                               purpose=a["purpose"],
                               detail_labels=[f["label"] for f in group["fields"]],
                               callback=_text(a.get("callback_number")), leave_voicemail=leave)
    return business, flow


_GUIDED = {
    "receptionist": _receptionist,
    "after_hours": _after_hours,
    "on_call": _on_call,
    "faq": _faq,
    "operations_worker": _operations_worker,
}


def _developer(plan: dict, dev: dict) -> str:
    routes = _routes(dev.get("routes"))
    plan["routes"] = routes
    plan["collect"] = [_group(g["id"], g["label"].strip(), g["fields"])
                       for g in dev.get("collect") or []]
    plan["greeting"] = _text(dev.get("greeting")) or ""
    plan["confirm_before_routing"] = dev.get("confirm_before_routing") is not False
    plan["allow_interrupt"] = dev.get("allow_interrupt") is not False
    plan["hand_off_phrases"] = [p.strip() for p in dev.get("hand_off_phrases") or []]
    temp = dev.get("temperature")
    plan["temperature"] = float(temp) if temp is not None else None
    return ins.developer_flow(dev["instructions"], plan["greeting"] or None,
                              plan["hand_off_phrases"], bool(routes))


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def compile_plan(draft: BotDraft, ctx: CustomerContext, *, bot_id: int, version: int) -> dict:
    """The plan of ``draft``. Raises :class:`PlanCompileError` when invalid."""
    issues = validate_bot(draft, ctx)
    if issues:
        raise PlanCompileError(issues)
    if draft.mode == "developer":
        plan = _base_plan(draft, ctx, bot_id, version, molds.CUSTOM_MOLD, "inbound")
        flow = _developer(plan, copy.deepcopy(draft.developer))
        business = None
        info = ""
    else:
        answers = copy.deepcopy(draft.answers)
        plan = _base_plan(draft, ctx, bot_id, version, draft.mold,
                          molds.mold_direction(draft.mold))
        business, flow = _GUIDED[draft.mold](plan, answers)
        info = ins.business_section(business, _text(answers.get("about")),
                                    _text(answers.get("facts")))
    plan["instructions"] = ins.assemble(
        ins.ground_rules(business),
        ins.how_to_speak(plan["allow_interrupt"]),
        ins.tools_section(plan),
        flow,
        info,
    )
    _assert_plan_consistent(plan)
    return plan


def _assert_plan_consistent(plan: dict) -> None:
    """Internal invariants the engine relies on (a bug here is ours, not the
    customer's): unique route ids, references that resolve."""
    ids = [r["id"] for r in plan["routes"]]
    assert len(ids) == len(set(ids)), "duplicate route id"
    assert ON_CALL_ROUTE not in ids
    known = set(ids)
    for ref in (plan["fallback_route"], plan["open_route"]):
        assert ref is None or ref in known, ref
    if plan["on_call"]:
        for tier in plan["on_call"]["tiers"]:
            assert set(tier["route_ids"]) <= known
        for shift in plan["on_call"]["shifts"]:
            for tier_ids in shift["tier_route_ids"]:
                assert set(tier_ids) <= known


def try_compile(draft: BotDraft, ctx: CustomerContext, *, bot_id: int,
                version: int) -> tuple[Optional[dict], list]:
    """``(plan, [])`` for a valid draft, ``(None, issues)`` otherwise."""
    try:
        return compile_plan(draft, ctx, bot_id=bot_id, version=version), []
    except PlanCompileError as exc:
        return None, exc.issues


def content_hash(draft: BotDraft) -> str:
    """A fingerprint of everything a published version is built from (and the
    template that turns it into words). Equal hashes = nothing to publish."""
    payload = {
        "template": ins.TEMPLATE_VERSION, "plan_version": PLAN_VERSION,
        "mold": draft.mold, "mode": draft.mode, "voice": draft.voice,
        "language": draft.language, "answers": draft.answers, "developer": draft.developer,
        "include_transcript": draft.include_transcript,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
