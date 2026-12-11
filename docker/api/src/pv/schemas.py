"""Request and response shapes of the API-A routes of ``/v2`` (contract K6).

These models ARE the public reference: ``/v2/openapi.json`` is generated from
them. Times are ISO 8601 UTC with ``Z``; money is a decimal string.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Literal, Mapping, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, WithJsonSchema, field_validator

from pv import calls, keys
from pv.flows import urls as flow_urls


def iso_z(value: datetime) -> str:
    """ISO 8601 UTC with milliseconds and ``Z``."""
    utc = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


Timestamp = Annotated[
    datetime,
    PlainSerializer(iso_z, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time",
                    "examples": ["2026-12-09T15:04:05.000Z"]}),
]

HttpMethod = Literal["GET", "POST"]
CallStatus = Literal["queued", "initiated", "ringing", "in-progress", "completed", "busy",
                     "no-answer", "failed", "canceled"]
CallDirection = Literal["inbound", "outbound-api", "outbound-dial"]
CallbackEvent = Literal["initiated", "ringing", "answered", "completed"]
Scope = Literal["calls:read", "calls:write", "numbers:read", "numbers:write",
                "recordings:read", "webhooks:read", "webhooks:write", "usage:read"]

_PHONE = r"^\+?[0-9]{3,20}$"


def _unpublished(*names: str, required: Optional[str] = None):
    """Keeps fields out of the public reference: flows are portal-only for
    now (docs/PV_FLOWS_CONTRACT.md F1.4). ``required`` is the field the
    reference keeps as required (the one a flow may stand in for)."""
    def strip(schema: dict) -> None:
        for name in names:
            schema.get("properties", {}).pop(name, None)
        if required is not None:
            prop = schema.get("properties", {}).get(required, {})
            for option in prop.pop("anyOf", []):
                if option.get("type") != "null":
                    prop.update(option)
            prop.pop("default", None)
            listed = schema.setdefault("required", [])
            if required not in listed:
                listed.append(required)
    return strip


class _Request(BaseModel):
    """A request body: unknown fields are refused, so a typo is an error and
    not a silently ignored option."""
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _unique(values: Sequence[str]) -> list[str]:
    return [v for v in calls.CALLBACK_EVENTS if v in set(values)]


# --- errors ----------------------------------------------------------------

class ErrorDetail(BaseModel):
    code: str = Field(description="Stable, machine-readable error code.")
    message: str
    request_id: str = Field(description="The X-Request-Id of the failed request.")
    doc_url: str


class ErrorBody(BaseModel):
    error: ErrorDetail


# --- account ---------------------------------------------------------------

class AccountLimits(BaseModel):
    calls_per_second: int
    calls_per_minute: int
    concurrent_calls: int
    max_call_seconds: int


class AccountPricing(BaseModel):
    per_call_fee: str = Field(description="Decimal string.")
    currency: str


class AccountBalance(BaseModel):
    available: str = Field(description="Balance plus credit limit, decimal string.")
    currency: str


class AccountFeatures(BaseModel):
    international_calling: bool
    emergency_calling: bool = Field(description="Always false: 911 is not offered.")


class Account(BaseModel):
    account_sid: str
    name: str
    status: str
    limits: AccountLimits
    pricing: AccountPricing
    balance: AccountBalance
    features: AccountFeatures
    hello_url: str = Field(
        description="A hosted instruction document that says a sentence and hangs up. "
                    "Usable as `url` of POST /v2/calls for a first call.")


# --- calls -----------------------------------------------------------------

class CallCreate(_Request):
    model_config = ConfigDict(extra="forbid", populate_by_name=True,
                              json_schema_extra=_unpublished("flow_id", "flow_draft", required="url"))

    from_: str = Field(alias="from", pattern=_PHONE,
                       description="One of the account's enabled Programmable Voice numbers.")
    to: str = Field(pattern=_PHONE, description="The number to call, E.164.")
    url: Optional[str] = Field(None, min_length=1, max_length=2048,
                               description="Where the instructions for the call are fetched.")
    flow_id: Optional[str] = Field(None, max_length=34)
    flow_draft: bool = False
    method: HttpMethod = "POST"
    fallback_url: Optional[str] = Field(None, max_length=2048)
    status_callback: Optional[str] = Field(None, max_length=2048)
    status_callback_events: list[CallbackEvent] = Field(default=["completed"])
    timeout: int = Field(calls.DEFAULT_RING_TIMEOUT, ge=calls.MIN_RING_TIMEOUT,
                         le=calls.MAX_RING_TIMEOUT, description="Seconds to let it ring.")
    time_limit: Optional[int] = Field(None, ge=1, le=calls.MAX_CALL_SECONDS,
                                      description="Longest the call may last, seconds.")

    @field_validator("status_callback_events")
    @classmethod
    def _events_once(cls, value: list[str]) -> list[str]:
        return _unique(value)


class QualityDirection(BaseModel):
    mos: Optional[float] = None
    loss_percent: Optional[float] = None
    jitter_ms: Optional[float] = None


class CallQuality(BaseModel):
    inbound: Optional[QualityDirection] = Field(
        None, description="Audio the platform received on this leg.")
    outbound: Optional[QualityDirection] = Field(
        None, description="Audio the platform sent on this leg (not measured yet).")


class Call(BaseModel):
    model_config = ConfigDict(populate_by_name=True, json_schema_extra=_unpublished("flow"))

    call_sid: str
    account_sid: str
    parent_call_sid: Optional[str] = None
    direction: CallDirection
    from_: str = Field(alias="from")
    to: str
    status: CallStatus
    number_did: Optional[str] = None
    voice_url: Optional[str] = None
    voice_method: HttpMethod
    fallback_url: Optional[str] = None
    status_callback: Optional[str] = None
    status_callback_events: list[CallbackEvent]
    ring_timeout_seconds: Optional[int] = None
    max_duration_seconds: Optional[int] = None
    queued_at: Optional[Timestamp] = None
    started_at: Optional[Timestamp] = None
    answered_at: Optional[Timestamp] = None
    ended_at: Optional[Timestamp] = None
    duration_seconds: Optional[int] = Field(
        None, description="Seconds from answer to the end; 0 when never answered.")
    hangup_cause: Optional[str] = None
    sip_code: Optional[int] = None
    failure_reason: Optional[str] = None
    price: Optional[str] = Field(None, description="Decimal string; null until the call is rated.")
    price_unit: Optional[str] = None
    billed_seconds: Optional[int] = None
    rated_at: Optional[Timestamp] = None
    created_at: Timestamp
    updated_at: Timestamp
    quality: Optional[CallQuality] = Field(
        None, description="Only on GET /v2/calls/{call_sid}, when the call has a record.")
    legs: list[str] = Field(default_factory=list,
                            description="Call SIDs of the legs this call dialled.")
    flow: Optional[dict[str, Any]] = None


class CallList(BaseModel):
    data: list[Call]
    next_cursor: Optional[str] = None


class CallEvent(BaseModel):
    event_id: str
    type: str
    at: Timestamp
    seq: int
    detail: dict[str, Any]


class CallEventList(BaseModel):
    data: list[CallEvent]
    next_cursor: Optional[str] = None


class HangupAction(_Request):
    action: Literal["hangup"]


class RedirectAction(_Request):
    action: Literal["redirect"]
    url: str = Field(min_length=1, max_length=2048)
    method: HttpMethod = "POST"


class SendDigitsAction(_Request):
    action: Literal["send_digits"]
    digits: str = Field(pattern=r"^[0-9A-D*#]{1,64}$")


CallAction = Annotated[Union[HangupAction, RedirectAction, SendDigitsAction],
                       Field(discriminator="action")]


def call_out(call: Mapping, *, quality: Optional[dict] = None,
             legs: Sequence[str] = ()) -> dict:
    """The call resource of a ``pv_calls`` row (with ``account_sid``). The
    node that carried the call is never part of it."""
    price: Optional[Decimal] = call.get("price")
    flow = None
    if call.get("flow_id"):
        flow = {"id": call["flow_id"], "name": call.get("flow_name"),
                "version": call.get("flow_version")}
    return {
        "call_sid": call["call_sid"],
        "account_sid": call["account_sid"],
        "parent_call_sid": call.get("parent_call_sid"),
        "direction": call["direction"],
        "from": call["from_number"],
        "to": call["to_number"],
        "status": call["status"],
        "number_did": call.get("number_did"),
        "voice_url": None if flow else customer_url(call.get("voice_url")),
        "voice_method": call["voice_method"],
        "fallback_url": call.get("fallback_url"),
        "status_callback": call.get("status_callback"),
        "status_callback_events": list(call.get("status_callback_events") or []),
        "ring_timeout_seconds": call.get("ring_timeout_seconds"),
        "max_duration_seconds": call.get("max_duration_seconds"),
        "queued_at": call.get("queued_at"),
        "started_at": call.get("started_at"),
        "answered_at": call.get("answered_at"),
        "ended_at": call.get("ended_at"),
        "duration_seconds": call.get("duration_seconds"),
        "hangup_cause": call.get("hangup_cause"),
        "sip_code": call.get("sip_code"),
        "failure_reason": call.get("failure_reason"),
        "price": format(price, "f") if price is not None else None,
        "price_unit": call.get("price_unit"),
        "billed_seconds": call.get("billed_seconds"),
        "rated_at": call.get("rated_at"),
        "created_at": call["created_at"],
        "updated_at": call["updated_at"],
        "quality": quality,
        "legs": list(legs),
        "flow": flow,
    }


# --- numbers ---------------------------------------------------------------

class Number(BaseModel):
    model_config = ConfigDict(json_schema_extra=_unpublished("flow"))

    did: str
    enabled: bool
    voice_url: Optional[str] = None
    voice_method: HttpMethod
    fallback_url: Optional[str] = None
    status_callback: Optional[str] = None
    status_callback_events: list[CallbackEvent]
    created_at: Optional[Timestamp] = None
    flow: Optional[dict[str, Any]] = None


class NumberList(BaseModel):
    data: list[Number]
    next_cursor: Optional[str] = None


class AttachableNumber(BaseModel):
    did: str
    label: str = Field(description="Where the number is (city, state), or the number itself.")


class AttachableNumberList(BaseModel):
    data: list[AttachableNumber]
    next_cursor: Optional[str] = None


class NumberCreate(_Request):
    model_config = ConfigDict(extra="forbid", populate_by_name=True,
                              json_schema_extra=_unpublished("flow_id", required="voice_url"))

    did: str = Field(pattern=_PHONE,
                     description="A number already assigned to the account, E.164.")
    voice_url: Optional[str] = Field(None, min_length=1, max_length=2048)
    flow_id: Optional[str] = Field(None, max_length=34)
    voice_method: HttpMethod = "POST"
    fallback_url: Optional[str] = Field(None, max_length=2048)
    status_callback: Optional[str] = Field(None, max_length=2048)
    status_callback_events: list[CallbackEvent] = Field(default=["completed"])
    enabled: bool = True

    @field_validator("status_callback_events")
    @classmethod
    def _events_once(cls, value: list[str]) -> list[str]:
        return _unique(value)


class NumberUpdate(_Request):
    """Only the fields sent are changed. ``fallback_url`` and
    ``status_callback`` may be set to null to clear them."""
    model_config = ConfigDict(extra="forbid", populate_by_name=True,
                              json_schema_extra=_unpublished("flow_id"))

    voice_url: str = Field(None, min_length=1, max_length=2048)
    flow_id: str = Field(None, max_length=34)
    voice_method: HttpMethod = None
    fallback_url: Optional[str] = Field(None, max_length=2048)
    status_callback: Optional[str] = Field(None, max_length=2048)
    status_callback_events: list[CallbackEvent] = None
    enabled: bool = None

    @field_validator("status_callback_events")
    @classmethod
    def _events_once(cls, value: list[str]) -> list[str]:
        return _unique(value)


class NumberDeleted(BaseModel):
    did: str
    deleted: Literal[True] = True


def customer_url(url: Optional[str]) -> Optional[str]:
    """A stored voice URL as a customer may read it: a flow's document URL is
    the platform's own address and is never shown."""
    return None if flow_urls.is_flow_document_url(url) else url


def number_out(row: Mapping) -> dict:
    method = row.get("voice_method")
    flow = {"id": row["flow_id"], "name": row.get("flow_name")} if row.get("flow_id") else None
    return {
        "did": row["did"],
        "enabled": bool(row.get("enabled")),
        "voice_url": None if flow else customer_url(row.get("voice_url")),
        "voice_method": method if method in ("GET", "POST") else "POST",
        "fallback_url": row.get("fallback_url"),
        "status_callback": row.get("status_callback"),
        "status_callback_events": _unique(row.get("status_callback_events") or []),
        "created_at": row.get("created_at"),
        "flow": flow,
    }


# --- keys ------------------------------------------------------------------

class Key(BaseModel):
    id: int
    name: str
    prefix: str = Field(description="The first part of the key, to recognise it by.")
    scopes: list[Scope] = Field(description="Empty means every scope.")
    created_at: Timestamp
    last_used_at: Optional[Timestamp] = None
    expires_at: Optional[Timestamp] = None
    revoked_at: Optional[Timestamp] = None


class KeyCreated(Key):
    key: str = Field(description="The full API key. Shown this once; it cannot be read again.")


class KeyList(BaseModel):
    data: list[Key]
    next_cursor: Optional[str] = None


class KeyCreate(_Request):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[Scope] = Field(default_factory=list,
                                description="Leave empty for a key with every scope.")
    expires_at: Optional[datetime] = Field(None, description="When the key stops working.")


def key_out(row: Mapping) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "prefix": row["prefix"],
        "scopes": [s for s in keys.SCOPES if s in set(row["scopes"] or [])],
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "expires_at": row["expires_at"],
        "revoked_at": row["revoked_at"],
    }
