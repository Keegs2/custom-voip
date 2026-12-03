"""The mold registry (contract B2) — the ONE definition of every mold.

The UI renders the builder from ``public_registry()`` alone; the validator and
the compiler read the same field definitions. Nothing else hard-codes a mold's
fields.

Value shapes per field ``type`` (what ``answers[<field id>]`` holds):

  text, long_text, phone, email, time_zone   str (or null when optional)
  choice                                     str, one of ``options[].value``
  yes_no                                     bool
  hours                                      {"time_zone", "weekly": [{day, open, close}], "holidays": ["YYYY-MM-DD"]}
  holidays                                   ["YYYY-MM-DD", ...]
  routes                                     [route]           (B3 route shape)
  faq_list                                   [{"question", "answer"}]
  collect_fields                             [collect field]   (B3 collect field shape)
  on_call_roster                             {"time_zone", "tiers": [...], "shifts": [...]} (B3)
  list                                       [<value of ``item``>]
"""
from __future__ import annotations

import copy
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------
MOLD_IDS = ("receptionist", "after_hours", "on_call", "faq", "operations_worker")
CUSTOM_MOLD = "custom"
MODES = ("guided", "developer")

FIELD_TYPES = frozenset({
    "text", "long_text", "phone", "email", "choice", "yes_no", "time_zone",
    "hours", "holidays", "routes", "faq_list", "collect_fields", "on_call_roster", "list",
})

COLLECT_FIELD_TYPES = ("text", "phone", "email", "date", "time", "number", "choice", "yes_no")


def field(fid: str, label: str, ftype: str, *, help: str = "", required: bool = False,
          max_length: Optional[int] = None, default: Any = None,
          options: Optional[list[dict]] = None, item: Optional[dict] = None,
          min_items: Optional[int] = None, max_items: Optional[int] = None) -> dict:
    """One field definition, in the exact B2 shape."""
    assert ftype in FIELD_TYPES, ftype
    return {
        "id": fid, "label": label, "help": help, "type": ftype, "required": required,
        "max_length": max_length, "default": default, "options": options, "item": item,
        "min_items": min_items, "max_items": max_items,
    }


def _cf(fid: str, label: str, ftype: str, required: bool = True,
        choices: Optional[list[str]] = None) -> dict:
    """A collect field (B3 shape)."""
    return {"id": fid, "label": label, "type": ftype, "required": required, "choices": choices}


# ---------------------------------------------------------------------------
# Shared fields
# ---------------------------------------------------------------------------
MESSAGE_FIELDS = [
    _cf("caller_name", "Caller's name", "text"),
    _cf("callback_number", "Best number to call back", "phone"),
    _cf("message", "Message", "text"),
]

INCIDENT_FIELDS = [
    _cf("caller_name", "Caller's name", "text"),
    _cf("callback_number", "Best number to call back", "phone"),
    _cf("location", "Where it is happening", "text"),
    _cf("description", "What happened", "text"),
]

OUTCOME_FIELDS = [
    _cf("confirmed", "Did they confirm?", "yes_no", required=False),
    _cf("reply", "Their answer, in their words", "text"),
]


def _business_name(label: str = "Business name",
                   help: str = "The name the bot uses on calls.") -> dict:
    return field("business_name", label, "text", required=True, max_length=80, help=help)


def _about() -> dict:
    return field(
        "about", "What you do", "long_text", max_length=500,
        help="A sentence or two about your business. The bot uses it to understand "
             "callers; it is not read out word for word.",
    )


def _greeting(example: str) -> dict:
    return field(
        "greeting", "Opening line", "text", max_length=300,
        help=f"The first thing callers hear. Leave empty to use: “{example}”",
    )


def _facts() -> dict:
    return field(
        "facts", "Things the bot may tell callers", "long_text", max_length=2000,
        help="Short facts like your address, opening hours, parking or website. The bot "
             "says only what is written here and never makes anything up.",
    )


def _operator(help: str) -> dict:
    return field("operator", "Main line", "routes", min_items=0, max_items=1, default=[], help=help)


def _take_messages() -> dict:
    return field(
        "take_messages", "Take messages", "yes_no", default=True,
        help="Take a message when nobody answers or when the caller would rather leave one.",
    )


def _message_fields() -> dict:
    return field(
        "message_fields", "What to ask for in a message", "collect_fields", required=True,
        min_items=1, max_items=15, default=copy.deepcopy(MESSAGE_FIELDS),
        help="The bot asks for these one at a time, then reads the important ones back.",
    )


# Opening lines used when the customer leaves ``greeting`` empty. ``{business}``
# is the business name.
DEFAULT_GREETINGS = {
    "receptionist": "Thanks for calling {business}. How can I help you today?",
    "after_hours": "Thanks for calling {business}. We're closed right now, but I can "
                   "take a message or help with anything urgent. What can I do for you?",
    "on_call": "You've reached the {business} on-call line. Tell me what's happening.",
    "faq": "Thanks for calling {business}. What can I help you with?",
    "operations_worker": "Hello, I'm calling from {business}.",
    CUSTOM_MOLD: "Hello, how can I help you?",
}

# ---------------------------------------------------------------------------
# The five molds
# ---------------------------------------------------------------------------
_RECEPTIONIST = {
    "id": "receptionist",
    "name": "Receptionist",
    "tagline": "Answers your main number and puts callers through to the right person.",
    "description": (
        "Greets every caller, finds out what they need, and sends them to the right person "
        "or department. If nobody picks up, it takes a message so nothing gets lost."
    ),
    "direction": "inbound",
    "default_voice": "Kore",
    "capabilities": ["route", "collect"],
    "steps": [
        {"id": "business", "title": "About your business", "fields": [
            _business_name(), _about(),
            _greeting(DEFAULT_GREETINGS["receptionist"].format(business="<your business>")),
        ]},
        {"id": "routing", "title": "Who callers can reach", "fields": [
            field("routes", "People and departments", "routes", required=True,
                  min_items=1, max_items=20, default=[],
                  help="Add each person or team callers can be put through to. Use the name "
                       "a caller would say, like Sales or Billing."),
            _operator("Someone callers can always be put through to when they ask for a "
                      "person or the bot can't help. Optional."),
        ]},
        {"id": "messages", "title": "Taking messages", "fields": [
            _take_messages(), _message_fields(),
        ]},
        {"id": "knowledge", "title": "What the bot can tell callers", "fields": [_facts()]},
    ],
    "sample_dialogue": [
        {"speaker": "bot", "text": "Thanks for calling Acme Plumbing. How can I help you today?"},
        {"speaker": "caller", "text": "Hi, I've got a question about my last bill."},
        {"speaker": "bot", "text": "Sure, that's our billing team. I'll put you through to Billing now, okay?"},
        {"speaker": "caller", "text": "Yes, thanks."},
        {"speaker": "bot", "text": "Connecting you now."},
    ],
}

_AFTER_HOURS = {
    "id": "after_hours",
    "name": "After hours",
    "tagline": "Covers your phone when you're closed, and reaches someone if it's urgent.",
    "description": (
        "During opening hours your calls ring straight through, without the bot. When you're "
        "closed, the bot answers, takes messages, and puts urgent calls through to the person "
        "you choose."
    ),
    "direction": "inbound",
    "default_voice": "Aoede",
    "capabilities": ["route", "collect"],
    "steps": [
        {"id": "business", "title": "About your business", "fields": [
            _business_name(), _about(),
            _greeting(DEFAULT_GREETINGS["after_hours"].format(business="<your business>")),
        ]},
        {"id": "hours", "title": "Your opening hours", "fields": [
            field("opening_hours", "Opening hours", "hours", required=True,
                  help="While you're open, calls go straight to your daytime number. Add the "
                       "holidays you're closed."),
            field("daytime_route", "Daytime number", "routes", required=True,
                  min_items=1, max_items=1, default=[],
                  help="Where calls go during opening hours."),
        ]},
        {"id": "urgent", "title": "Urgent calls", "fields": [
            field("urgent_route", "Urgent contact", "routes", min_items=0, max_items=1, default=[],
                  help="Who the bot may call when something can't wait. Leave empty if there "
                       "is no one."),
            field("urgent_rules", "What counts as urgent", "long_text", max_length=1000,
                  help="In plain words. For example: a burst pipe, no heating, a tenant locked "
                       "out."),
        ]},
        {"id": "messages", "title": "Taking messages", "fields": [_message_fields()]},
        {"id": "knowledge", "title": "What the bot can tell callers", "fields": [_facts()]},
    ],
    "sample_dialogue": [
        {"speaker": "bot", "text": "Thanks for calling Harbor Property. We're closed right now, "
                                   "but I can take a message or help with anything urgent. What "
                                   "can I do for you?"},
        {"speaker": "caller", "text": "Water's coming through my kitchen ceiling."},
        {"speaker": "bot", "text": "That sounds urgent. Can I take your name and the address first?"},
        {"speaker": "caller", "text": "Sam Ortiz, 14 Elm Street, apartment 3."},
        {"speaker": "bot", "text": "Thanks, Sam, 14 Elm Street, apartment 3. I'm calling our "
                                   "maintenance manager for you now."},
    ],
}

_ON_CALL = {
    "id": "on_call",
    "name": "On call",
    "tagline": "Takes incident reports and rings whoever is on call until someone answers.",
    "description": (
        "Takes down the details of each incident and decides how urgent it is using your own "
        "rules. When it's urgent, it rings your on-call people in order until one answers. "
        "Every incident is recorded, whatever happens."
    ),
    "direction": "inbound",
    "default_voice": "Charon",
    "capabilities": ["route", "collect"],
    "steps": [
        {"id": "business", "title": "About your team", "fields": [
            _business_name("Company or team name"), _about(),
            _greeting(DEFAULT_GREETINGS["on_call"].format(business="<your team>")),
        ]},
        {"id": "people", "title": "Who is on call", "fields": [
            field("people", "On-call people", "routes", required=True, min_items=1, max_items=20,
                  default=[],
                  help="Everyone who can be on call, with the extension or phone number to ring."),
            field("roster", "Who to ring, and when", "on_call_roster", required=True,
                  help="The order to ring people in, and who is on call on which days and "
                       "times. With no matching shift, the order above is used."),
        ]},
        {"id": "urgency", "title": "Deciding urgency", "fields": [
            field("urgency_rules", "What makes an incident urgent", "long_text", required=True,
                  max_length=1500,
                  help="In plain words. For example: any gas smell, a power outage affecting "
                       "more than one home, a person in danger."),
            field("non_urgent", "When it isn't urgent", "choice", default="record",
                  options=[
                      {"value": "record", "label": "Record the details; the team follows up later"},
                      {"value": "ring", "label": "Ring the on-call person for every incident"},
                  ]),
        ]},
        {"id": "incident", "title": "Incident details", "fields": [
            field("incident_fields", "What to ask for", "collect_fields", required=True,
                  min_items=1, max_items=15, default=copy.deepcopy(INCIDENT_FIELDS),
                  help="The bot asks for these one at a time. It also records whether the "
                       "incident is urgent."),
        ]},
    ],
    "sample_dialogue": [
        {"speaker": "bot", "text": "You've reached the Northside Gas on-call line. Tell me what's happening."},
        {"speaker": "caller", "text": "There's a strong gas smell outside our building."},
        {"speaker": "bot", "text": "Okay. If anyone feels unwell, leave the area and call 911. "
                                   "What's the address?"},
        {"speaker": "caller", "text": "220 Main Street."},
        {"speaker": "bot", "text": "220 Main Street. I've recorded this as urgent, and I'm "
                                   "reaching the engineer on call now."},
    ],
}

_FAQ = {
    "id": "faq",
    "name": "FAQ answerer",
    "tagline": "Answers common questions from your own answers, and nothing else.",
    "description": (
        "Answers callers' questions using only the questions and answers you give it. When it "
        "doesn't know, it says so and offers a person or a message."
    ),
    "direction": "inbound",
    "default_voice": "Sulafat",
    "capabilities": ["route", "collect"],
    "steps": [
        {"id": "business", "title": "About your business", "fields": [
            _business_name(), _about(),
            _greeting(DEFAULT_GREETINGS["faq"].format(business="<your business>")),
        ]},
        {"id": "faqs", "title": "Questions and answers", "fields": [
            field("faqs", "Questions and answers", "faq_list", required=True,
                  min_items=1, max_items=60, default=[],
                  help="Write each answer the way you'd say it on the phone. The bot never "
                       "goes beyond these answers."),
        ]},
        {"id": "people", "title": "When the bot can't answer", "fields": [
            field("routes", "People and departments", "routes", min_items=0, max_items=20,
                  default=[],
                  help="Who the bot may put callers through to when it can't answer. Optional."),
            _operator("Someone callers can always ask for. Optional."),
        ]},
        {"id": "messages", "title": "Taking messages", "fields": [
            _take_messages(), _message_fields(),
        ]},
    ],
    "sample_dialogue": [
        {"speaker": "bot", "text": "Thanks for calling Riverside Dental. What can I help you with?"},
        {"speaker": "caller", "text": "Do you take new patients?"},
        {"speaker": "bot", "text": "We do. New patients can book any weekday. Is there anything else?"},
        {"speaker": "caller", "text": "How much is a cleaning?"},
        {"speaker": "bot", "text": "I don't have prices, I'm afraid. I can take a message and the "
                                   "front desk will get back to you. Would that help?"},
    ],
}

_OPERATIONS_WORKER = {
    "id": "operations_worker",
    "name": "Operations Worker",
    "tagline": "Calls your contacts to confirm, remind, notify or ask a question.",
    "description": (
        "Places calls to a list of contacts for a purpose you describe, records each answer, "
        "and stops calling anyone who asks it to."
    ),
    "direction": "outbound",
    "default_voice": "Achird",
    "capabilities": ["collect", "end"],
    "steps": [
        {"id": "business", "title": "Who is calling", "fields": [
            _business_name(help="The name the bot gives when it calls."),
            field("callback_number", "Call-back number", "phone",
                  help="A number people can call back on. The bot says it only if asked, or "
                       "in a voicemail. Optional."),
        ]},
        {"id": "purpose", "title": "What the calls are for", "fields": [
            field("call_type", "Kind of call", "choice", required=True, default="confirm",
                  options=[
                      {"value": "confirm", "label": "Confirm something"},
                      {"value": "remind", "label": "Give a reminder"},
                      {"value": "notify", "label": "Pass on news"},
                      {"value": "gather", "label": "Ask a question"},
                  ]),
            field("purpose", "What the calls are about", "long_text", required=True,
                  max_length=600,
                  help="A sentence or two, for example: “Confirm tomorrow's delivery "
                       "window and check someone will be home.” Each batch of calls can add "
                       "its own details."),
        ]},
        {"id": "answers", "title": "What to find out", "fields": [
            field("outcome_fields", "What to record", "collect_fields", required=True,
                  min_items=1, max_items=15, default=copy.deepcopy(OUTCOME_FIELDS),
                  help="The answers the bot records for each person it reaches."),
        ]},
        {"id": "voicemail", "title": "If nobody answers", "fields": [
            field("leave_voicemail", "Leave a voicemail", "yes_no", default=False,
                  help="Leave a short message when the call reaches voicemail. Each batch of "
                       "calls can change this."),
        ]},
    ],
    "sample_dialogue": [
        {"speaker": "bot", "text": "Hello, I'm calling from Metro Deliveries. May I speak with Dana Lee?"},
        {"speaker": "caller", "text": "Speaking."},
        {"speaker": "bot", "text": "Hi Dana. I'm calling to confirm your delivery tomorrow "
                                   "between nine and noon. Will someone be home?"},
        {"speaker": "caller", "text": "Yes, I'll be there."},
        {"speaker": "bot", "text": "Great, you're confirmed for tomorrow, nine to noon. Thanks, Dana. Goodbye."},
    ],
}

MOLDS: dict[str, dict] = {m["id"]: m for m in (
    _RECEPTIONIST, _AFTER_HOURS, _ON_CALL, _FAQ, _OPERATIONS_WORKER,
)}
assert tuple(MOLDS) == MOLD_IDS


def get_mold(mold_id: str) -> Optional[dict]:
    return MOLDS.get(mold_id)


def mold_fields(mold_id: str) -> dict[str, dict]:
    """``{field_id: field definition}`` of a mold, in step order."""
    mold = MOLDS.get(mold_id)
    if mold is None:
        return {}
    return {f["id"]: f for step in mold["steps"] for f in step["fields"]}


def default_answers(mold_id: str) -> dict:
    """A new guided bot's answers: every field's default (deep-copied)."""
    return {fid: copy.deepcopy(f["default"]) for fid, f in mold_fields(mold_id).items()}


def mold_direction(mold_id: str) -> str:
    mold = MOLDS.get(mold_id)
    return mold["direction"] if mold else "inbound"


def default_voice(mold_id: str) -> str:
    mold = MOLDS.get(mold_id)
    return mold["default_voice"] if mold else "Kore"


def public_registry() -> list[dict]:
    """``GET /bots/molds`` — a deep copy, so no caller can change the registry."""
    return copy.deepcopy([MOLDS[m] for m in MOLD_IDS])
