"""Build-a-Bot test fixtures: one complete, valid set of answers per mold and
a developer bot, plus the customer context they compile against.

Shared by tests/test_bots_unit.py (golden plans) and tests/test_bots_db.py.
"""
from __future__ import annotations

import copy

import api_harness  # noqa: F401  (import path)

EXTENSIONS = frozenset({"101", "102", "103"})


def ctx(customer_id: int = 7, *, international: bool = False):
    from services.bots.validation import CustomerContext
    return CustomerContext(customer_id=customer_id, name="Acme", extensions=EXTENSIONS,
                           international_calling_enabled=international)


def route(rid, label, kind="extension", target="101", ring=25):
    return {"id": rid, "label": label, "kind": kind, "target": target, "ring_seconds": ring}


ANSWERS = {
    "receptionist": {
        "business_name": "Acme Plumbing",
        "about": "Family plumbing firm serving the North Shore since 1998.",
        "greeting": None,
        "routes": [route("sales", "Sales", target="101"),
                   route("billing", "Billing", kind="number", target="+16175550123")],
        "operator": [route("front_desk", "Front desk", target="102")],
        "take_messages": True,
        "message_fields": [
            {"id": "caller_name", "label": "Caller's name", "type": "text", "required": True,
             "choices": None},
            {"id": "callback_number", "label": "Best number to call back", "type": "phone",
             "required": True, "choices": None},
            {"id": "message", "label": "Message", "type": "text", "required": True,
             "choices": None},
        ],
        "facts": "We're at 12 Main Street, Salem.\nParking is behind the building.",
    },
    "after_hours": {
        "business_name": "Harbor Property",
        "about": None,
        "greeting": None,
        "opening_hours": {"time_zone": "America/New_York",
                          "weekly": [{"day": d, "open": "09:00", "close": "17:00"} for d in range(1, 6)]
                          + [{"day": 6, "open": "10:00", "close": "12:00"}],
                          "holidays": ["2026-12-25"]},
        "daytime_route": [route("office", "Office", target="101")],
        "urgent_route": [route("maintenance", "Maintenance manager", kind="number",
                               target="+16175550199", ring=30)],
        "urgent_rules": "A burst pipe, no heat, or a tenant locked out.",
        "message_fields": [
            {"id": "caller_name", "label": "Caller's name", "type": "text", "required": True,
             "choices": None},
            {"id": "callback_number", "label": "Best number to call back", "type": "phone",
             "required": True, "choices": None},
            {"id": "message", "label": "Message", "type": "text", "required": True,
             "choices": None},
        ],
        "facts": None,
    },
    "on_call": {
        "business_name": "Northside Gas",
        "about": "Gas distribution for the north district.",
        "greeting": None,
        "people": [route("oncall_a", "Alex", kind="number", target="+16175550111"),
                   route("oncall_b", "Blair", kind="number", target="+16175550112"),
                   route("supervisor", "Supervisor", target="103")],
        "roster": {"time_zone": "America/Chicago",
                   "tiers": [{"label": "Primary", "route_ids": ["oncall_a"], "ring_seconds": 25},
                             {"label": "Backup", "route_ids": ["oncall_b", "supervisor"],
                              "ring_seconds": 20}],
                   "shifts": [{"days": [1, 2, 3, 4, 5], "start": "17:00", "end": "08:00",
                               "tier_route_ids": [["oncall_b"], ["supervisor"]]}]},
        "urgency_rules": "Any smell of gas. Any outage affecting more than one home.",
        "non_urgent": "record",
        "incident_fields": [
            {"id": "caller_name", "label": "Caller's name", "type": "text", "required": True,
             "choices": None},
            {"id": "callback_number", "label": "Best number to call back", "type": "phone",
             "required": True, "choices": None},
            {"id": "location", "label": "Where it is happening", "type": "text",
             "required": True, "choices": None},
            {"id": "description", "label": "What happened", "type": "text", "required": True,
             "choices": None},
        ],
    },
    "faq": {
        "business_name": "Riverside Dental",
        "about": None,
        "greeting": "Thanks for calling Riverside Dental. What can I help with?",
        "faqs": [{"question": "Do you take new patients?",
                  "answer": "Yes. New patients can book any weekday."},
                 {"question": "Where do I park?",
                  "answer": "Free parking in the lot behind the clinic."}],
        "routes": [],
        "operator": [route("front_desk", "Front desk", target="101")],
        "take_messages": True,
        "message_fields": [
            {"id": "caller_name", "label": "Caller's name", "type": "text", "required": True,
             "choices": None},
            {"id": "callback_number", "label": "Best number to call back", "type": "phone",
             "required": True, "choices": None},
            {"id": "message", "label": "Message", "type": "text", "required": True,
             "choices": None},
        ],
    },
    "operations_worker": {
        "business_name": "Metro Deliveries",
        "callback_number": "+16175550100",
        "call_type": "confirm",
        "purpose": "Confirm tomorrow's delivery window and check someone will be home.",
        "outcome_fields": [
            {"id": "confirmed", "label": "Did they confirm?", "type": "yes_no",
             "required": False, "choices": None},
            {"id": "reply", "label": "Their answer, in their words", "type": "text",
             "required": True, "choices": None},
            {"id": "slot", "label": "Preferred slot", "type": "choice", "required": False,
             "choices": ["Morning", "Afternoon"]},
        ],
        "leave_voicemail": True,
    },
}

DEVELOPER = {
    "instructions": "You book table reservations for Luigi's.\nAsk for party size first.",
    "greeting": "Luigi's, how can I help?",
    "routes": [route("host", "Host stand", target="101")],
    "collect": [{"id": "booking", "label": "Booking request",
                 "fields": [{"id": "party_size", "label": "Party size", "type": "number",
                             "required": True, "choices": None},
                            {"id": "when", "label": "Date", "type": "date", "required": True,
                             "choices": None}]}],
    "confirm_before_routing": False,
    "allow_interrupt": True,
    "hand_off_phrases": ["manager"],
    "temperature": 0.6,
    "completion_webhook_url": "https://hooks.customer.example/bab",
}

VOICES = {"receptionist": "Kore", "after_hours": "Aoede", "on_call": "Charon",
          "faq": "Sulafat", "operations_worker": "Achird"}


def draft(mold: str, **overrides):
    from services.bots.validation import BotDraft
    if mold == "custom":
        base = BotDraft(mold="custom", mode="developer", name="Luigi's", voice="Puck",
                        answers={}, developer=copy.deepcopy(DEVELOPER))
    else:
        base = BotDraft(mold=mold, mode="guided", name=f"{mold} bot", voice=VOICES[mold],
                        answers=copy.deepcopy(ANSWERS[mold]))
    for key, value in overrides.items():
        setattr(base, key, value)
    return base
