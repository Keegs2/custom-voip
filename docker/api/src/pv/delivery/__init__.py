"""Callback delivery for Programmable Voice (contract K7).

Status and recording callbacks are queued here, inside the transaction that
changes the call, and sent by the worker (``pv.delivery.worker``): never from
the call thread.

The seams API-A uses:

* :func:`enqueue_status_callback` — from ``pv.calls.apply_event`` when a
  call's status changes;
* :func:`start` / :func:`stop` — from the application lifespan.

:func:`enqueue_recording_callback` is called by the recording ingest
(``routers/recordings.py``) once the recording is stored.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Mapping, Optional

from pv.delivery import outbox, worker

API_VERSION = "v2"
STATUS_EVENTS = frozenset({"initiated", "ringing", "answered", "completed"})


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") \
        + f"{moment.microsecond // 1000:03d}Z"


def public_base_url() -> str:
    """``PV_PUBLIC_BASE_URL``: the public origin of this API, as customers
    reach it (``https://api.example.com``), without a trailing slash."""
    return os.getenv("PV_PUBLIC_BASE_URL", "").strip().rstrip("/")


def recording_sid(recording_uuid: str) -> str:
    return "RE" + str(recording_uuid).replace("-", "").lower()


def recording_url(recording_uuid: str) -> str:
    """The platform URL of a recording's resource (never a file path)."""
    return f"{public_base_url()}/v2/recordings/{recording_sid(recording_uuid)}"


async def _common_fields(conn, call: Mapping, now: datetime) -> list[tuple[str, str]]:
    account_sid = await conn.fetchval(
        "SELECT account_sid FROM customers WHERE id = $1::int", call["customer_id"])
    fields = [
        ("CallSid", call["call_sid"]),
        ("AccountSid", account_sid or ""),
        ("From", call.get("from_number") or ""),
        ("To", call.get("to_number") or ""),
        ("CallStatus", call["status"]),
        ("Direction", call["direction"]),
        ("ApiVersion", API_VERSION),
        ("Timestamp", _iso(now)),
    ]
    if call.get("parent_call_sid"):
        fields.append(("ParentCallSid", call["parent_call_sid"]))
    return fields


def _method(call: Mapping) -> str:
    return "GET" if str(call.get("status_callback_method") or "").upper() == "GET" else "POST"


def _billed_minutes(call: Mapping) -> int:
    seconds = call.get("billed_seconds")
    if seconds is None:
        seconds = call.get("duration_seconds") or 0
    return -(-int(seconds) // 60)


async def enqueue_status_callback(conn, call: Mapping, event: str) -> None:
    """Queue the status callback for ``event`` (``initiated``, ``ringing``,
    ``answered`` or ``completed``) in the caller's transaction. ``call`` is
    the ``pv_calls`` row after the change. A no-op unless the call has a
    ``status_callback`` URL and asked for that event."""
    if event not in STATUS_EVENTS:
        raise ValueError(f"unknown status callback event {event!r}")
    url = call.get("status_callback")
    if not url or event not in (call.get("status_callback_events") or ()):
        return
    now = worker.clock()
    fields = await _common_fields(conn, call, now)
    if event == "completed":
        fields += [
            ("CallDuration", str(call.get("duration_seconds") or 0)),
            ("Duration", str(_billed_minutes(call))),
            ("HangupCause", call.get("hangup_cause") or ""),
            ("SipResponseCode", "" if call.get("sip_code") is None else str(call["sip_code"])),
        ]
    await outbox.enqueue(
        conn, customer_id=call["customer_id"], call_sid=call["call_sid"], kind="status",
        event=event, url=url, method=_method(call), fields=fields, now=now)


async def enqueue_recording_callback(conn, call: Mapping, recording: Mapping) -> None:
    """Queue the recording callback in the caller's transaction. ``recording``
    carries ``recording_uuid``, ``duration_ms`` and, when FreeSWITCH reported
    it, ``channels``. A no-op unless the call has a ``status_callback`` URL."""
    url = call.get("status_callback")
    if not url:
        return
    now = worker.clock()
    fields = await _common_fields(conn, call, now)
    fields += [
        ("RecordingSid", recording_sid(recording["recording_uuid"])),
        ("RecordingUrl", recording_url(recording["recording_uuid"])),
        ("RecordingDuration", str(-(-int(recording.get("duration_ms") or 0) // 1000))),
    ]
    channels: Optional[int] = recording.get("channels")
    if channels is not None:
        fields.append(("RecordingChannels", str(int(channels))))
    await outbox.enqueue(
        conn, customer_id=call["customer_id"], call_sid=call["call_sid"], kind="recording",
        event="recording", url=url, method=_method(call), fields=fields, now=now)


async def start() -> None:
    await worker.start()


async def stop() -> None:
    await worker.stop()
