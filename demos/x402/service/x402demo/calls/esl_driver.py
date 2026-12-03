"""Real calls on the sandbox FreeSWITCH, over the Event Socket.

Uses only what the switch already offers: ``bgapi originate`` through the SBC
on the ``external`` profile, the ``echo`` application for the answered leg,
``uuid_kill`` and the switch's own scheduler. No dialplan, Lua or
configuration is involved. docs/TELEPHONY.md explains every choice here and
lists what only a real call can prove.

Safety, in the order a call meets it:

* ``validate_destination``: United States / Canada only, and only a number on
  the allow-list.
* ``originate`` checks the shape of every value again before it is put in a
  command. Nothing from a request body is interpolated raw.
* The switch itself stops ringing at the ring timeout (``originate_timeout``).
* From the moment of answer the call carries a hang-up scheduled INSIDE the
  switch (the lease). The driver moves it forward while this process is
  alive; if the process dies, the switch ends the call when it comes due.
* A capped call carries a second scheduled hang-up, fixed at the paid maximum.
  It lives in its own scheduler group, so moving the lease can neither remove
  nor postpone it.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..contracts import (
    HANGUP_CAUSES,
    CallEnded,
    CallListener,
    CallRequest,
    DestinationRejected,
    HangupBy,
    OriginateFailed,
    SimOptions,
)
from ..settings import Settings, SettingsError
from .destinations import canonical_nanp
from .dispatch import ListenerQueue
from .esl_client import EslConnection, EslError, Event

log = logging.getLogger(__name__)

_CALL_ID = re.compile(r"^call_[0-9a-f]{20}\Z")
_DIALABLE = re.compile(r"^\+1[2-9][0-9]{2}[2-9][0-9]{6}\Z")
_CALLER_ID = re.compile(r"^\+[1-9][0-9]{7,14}\Z")
_PROXY = re.compile(r"^(?=.{1,253}:)[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?:[0-9]{1,5}\Z")
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?\Z")

#: The switch's channel id is derived from the call id, so a call can still
#: be ended by id after this process has restarted and forgotten it.
_UUID_NAMESPACE = uuid.UUID("6f1d3c52-4d0a-5a7e-9d53-78343032c0de")

#: The shortest lease worth arming: three refreshes must fit inside it.
MIN_LEASE_SECONDS = 20

#: Heard by the person who answers, so the call is obviously alive.
_ANSWER_CHIME = "tone_stream://%(200,100,660);%(200,100,880);%(400,200,1100)"

_BUSY = frozenset({"USER_BUSY"})
_NO_ANSWER = frozenset(
    {"NO_ANSWER", "NO_USER_RESPONSE", "PROGRESS_TIMEOUT", "ALLOTTED_TIMEOUT", "ORIGINATOR_CANCEL",
     "RECOVERY_ON_TIMER_EXPIRE"}
)
_FAR_END_DISPOSITIONS = frozenset({"recv_bye", "recv_refuse"})


@dataclass(frozen=True)
class EslTiming:
    """How long the driver waits for the switch, in seconds."""

    connect_timeout: float = 5.0
    command_timeout: float = 5.0
    reconnect_min: float = 0.5
    reconnect_max: float = 10.0
    ring_guard: float = 2.0         # past the ring timeout, before the driver ends a call the switch has not
    kill_confirm: float = 5.0       # for the hang-up record after a hang-up the switch accepted
    job_failure_grace: float = 1.0  # for the hang-up record after a failed originate job
    stop_wait: float = 2.0          # for hang-up records when the driver stops


def lease_seconds(settings: Settings) -> int:
    """Seconds of talk the switch allows past the driver's last sign of life.

    One paid block plus the grace the service itself allows: a service that
    dies costs the seller at most what a payer could owe for one block."""
    block = min(settings.open_initial_seconds, settings.open_extend_seconds)
    return max(MIN_LEASE_SECONDS, block + settings.open_grace_seconds)


def switch_uuid_for(call_id: str) -> str:
    return str(uuid.uuid5(_UUID_NAMESPACE, call_id))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _micros(value: str | None) -> int:
    return int(value) if value and value.isdigit() else 0


def _from_micros(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1_000_000, tz=timezone.utc)


def _unanswered_cause(switch_cause: str) -> tuple[str, HangupBy]:
    if switch_cause in _BUSY:
        return "busy", "callee"
    if switch_cause in _NO_ANSWER:
        return "no_answer", "switch"
    return "failed", "switch"


@dataclass
class _Call:
    request: CallRequest
    uuid: str
    job_uuid: str
    started_at: datetime
    launched: bool = False
    answered_at: datetime | None = None
    answered_clock: float | None = None
    requested: tuple[str, HangupBy] | None = None   # who asked for the hang-up, if this process did
    max_at: str = ""                # sched_api time of the paid maximum: an epoch second, or "+N"
    keeper: asyncio.Task[None] | None = None
    ring_guard: asyncio.TimerHandle | None = None
    force_end: asyncio.TimerHandle | None = None
    done: bool = False


class EslDriver:
    name = "esl"

    def __init__(
        self,
        settings: Settings,
        listener: CallListener,
        *,
        timing: EslTiming = EslTiming(),
    ) -> None:
        if not _HOST.match(settings.esl_host):
            raise SettingsError("X402_ESL_HOST must be a host name or IP address")
        if not settings.esl_password:
            raise SettingsError("X402_ESL_PASSWORD is required with X402_CALL_DRIVER=esl")
        if not _PROXY.match(settings.esl_sbc_proxy) or not 1 <= int(settings.esl_sbc_proxy.rsplit(":", 1)[1]) <= 65535:
            raise SettingsError("X402_ESL_SBC_PROXY must be host:port")
        if not _CALLER_ID.match(settings.esl_caller_id):
            raise SettingsError("X402_ESL_CALLER_ID must be an E.164 number")
        if settings.esl_customer_id is None or settings.esl_customer_id < 0:
            raise SettingsError("X402_ESL_CUSTOMER_ID must be a customer id")
        if not settings.allowed_destinations:
            raise SettingsError("X402_ALLOWED_DESTINATIONS is required with X402_CALL_DRIVER=esl")

        self._host = settings.esl_host
        self._port = settings.esl_port
        self._password = settings.esl_password
        self._sbc_proxy = settings.esl_sbc_proxy
        self._caller_id = settings.esl_caller_id
        self._customer_id = int(settings.esl_customer_id)
        self._allowed = frozenset(settings.allowed_destinations)
        self._lease = lease_seconds(settings)
        self._refresh = self._lease / 3
        self._timing = timing
        self._listener = listener

        self._queue: ListenerQueue | None = None
        self._conn: EslConnection | None = None
        self._supervisor: asyncio.Task[None] | None = None
        self._last_error = "not started"
        self._calls: dict[str, _Call] = {}      # by switch uuid
        self._by_id: dict[str, _Call] = {}      # by call id
        self._by_job: dict[str, _Call] = {}
        self._orphans: set[str] = set()         # channels to end as soon as the switch is reachable
        self._tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        if self._queue is not None:
            return
        self._queue = ListenerQueue(self._listener)
        self._queue.start()
        self._last_error = "connecting"
        self._supervisor = asyncio.get_running_loop().create_task(self._supervise(), name="x402-esl-supervisor")

    async def stop(self) -> None:
        if self._queue is None:
            return
        live = list(self._calls.values())
        for call in live:
            if call.requested is None:
                call.requested = ("service_restart", "service")
        if live and self._conn is not None:
            await asyncio.gather(*(self._kill(call) for call in live))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timing.stop_wait
            while self._calls and loop.time() < deadline:
                await asyncio.sleep(0.02)
        for call in list(self._calls.values()):
            self._finish_local(call, "the driver stopped before the switch reported the hang-up")

        conn = self._conn
        supervisor, self._supervisor = self._supervisor, None
        if supervisor is not None:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)
        self._conn = None
        if conn is not None:
            await conn.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        queue, self._queue = self._queue, None
        await queue.close()
        self._last_error = "stopped"

    async def health(self) -> dict[str, Any]:
        connected = self._conn is not None
        detail = (
            f"connected to the switch at {self._host}:{self._port}, {len(self._calls)} calls in progress"
            if connected
            else f"not connected to the switch at {self._host}:{self._port}: {self._last_error}"
        )
        return {"ok": connected, "driver": self.name, "detail": detail}

    async def _supervise(self) -> None:
        delay = self._timing.reconnect_min
        while True:
            try:
                conn = await EslConnection.open(
                    self._host,
                    self._port,
                    self._password,
                    self._on_event,
                    connect_timeout=self._timing.connect_timeout,
                    command_timeout=self._timing.command_timeout,
                )
            except EslError as e:
                self._last_error = str(e)
                log.warning("Event Socket %s:%s unavailable: %s", self._host, self._port, e)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._timing.reconnect_max)
                continue
            delay = self._timing.reconnect_min
            self._conn = conn
            log.info("connected to the Event Socket at %s:%s", self._host, self._port)
            try:
                await self._end_orphans(conn)
                await conn.closed.wait()
            finally:
                self._conn = None
                self._last_error = conn.close_reason or "connection lost"
                self._connection_lost()
            log.warning("Event Socket connection lost: %s", self._last_error)
            await asyncio.sleep(delay)

    async def _end_orphans(self, conn: EslConnection) -> None:
        orphans, self._orphans = self._orphans, set()
        for channel in orphans:
            try:
                await conn.api(f"uuid_kill {channel} NORMAL_CLEARING")
            except EslError:
                self._orphans.add(channel)

    def _connection_lost(self) -> None:
        """Without the Event Socket the driver can neither see nor end a call,
        so it stops vouching for every call in progress: each is reported
        ended now, and its channel is ended as soon as the switch is back.
        Until then the lease inside the switch is what ends it."""
        for call in list(self._calls.values()):
            if not call.launched:
                continue    # originate() is still waiting and reports the failure itself
            self._orphans.add(call.uuid)
            self._finish_local(call, "the Event Socket connection was lost")

    # ------------------------------------------------------------ interface
    def validate_destination(self, to: str, sim: SimOptions | None) -> str:
        if sim is not None:
            raise DestinationRejected("sim_not_supported", "Simulation options are not available for real calls.")
        number = canonical_nanp(to)
        if number not in self._allowed:
            raise DestinationRejected("not_allowed", "Real calls only go to numbers on the demo's allow-list.")
        return number

    async def originate(self, request: CallRequest) -> None:
        if self._queue is None:
            raise OriginateFailed("the ESL driver is not started")
        if not isinstance(request.call_id, str) or not _CALL_ID.match(request.call_id):
            raise OriginateFailed("the call id is not in the expected form")
        if not isinstance(request.to, str) or not _DIALABLE.match(request.to):
            raise OriginateFailed("the destination is not a canonical +1 number")
        try:
            self.validate_destination(request.to, request.sim)
        except DestinationRejected as e:
            raise OriginateFailed(e.message) from e
        ring = request.ring_timeout_seconds
        if isinstance(ring, bool) or not isinstance(ring, int) or not 1 <= ring <= 120:
            raise OriginateFailed("the ring timeout must be between 1 and 120 seconds")
        limit = request.max_seconds
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 86400):
            raise OriginateFailed("the paid maximum must be a whole number of seconds")
        if request.call_id in self._by_id:
            raise OriginateFailed("this call is already in progress")
        conn = self._conn
        if conn is None:
            raise OriginateFailed(f"the switch is not reachable: {self._last_error}")

        call = _Call(
            request=request,
            uuid=switch_uuid_for(request.call_id),
            job_uuid=str(uuid.uuid4()),
            started_at=_utcnow(),
        )
        self._calls[call.uuid] = call
        self._by_id[request.call_id] = call
        self._by_job[call.job_uuid] = call
        try:
            await conn.bgapi(self._originate_command(call), call.job_uuid)
        except EslError as e:
            # The switch may have started the call before the failure.
            self._forget(call)
            self._orphans.add(call.uuid)
            self._spawn(self._end_orphans_now())
            raise OriginateFailed(f"the switch did not take the call: {e}") from e

        call.launched = True
        call.ring_guard = asyncio.get_running_loop().call_later(
            ring + self._timing.ring_guard, self._ring_expired, call
        )

    def _originate_command(self, call: _Call) -> str:
        variables = ",".join(
            (
                f"origination_uuid={call.uuid}",
                f"origination_caller_id_number={self._caller_id}",
                f"origination_caller_id_name={self._caller_id}",
                f"originate_timeout={call.request.ring_timeout_seconds}",
                "ignore_early_media=true",
                # Armed by the switch itself at the instant of answer, so the
                # lease exists even if this process is gone by then.
                f"execute_on_answer=sched_hangup:+{self._lease}",
                f"customer_id={self._customer_id}",
                "product_type=api",
                "direction=outbound",
                "x402_demo=true",
                f"x402_call_id={call.request.call_id}",
                "sip_h_X-Carrier=primary",
            )
        )
        dialled = call.request.to[1:]   # the SBC and carrier take the digits without "+"
        return f"originate {{{variables}}}sofia/external/{dialled}@{self._sbc_proxy} &echo()"

    async def hangup(self, call_id: str, cause: str) -> None:
        if cause not in HANGUP_CAUSES:
            raise ValueError(f"unknown hang-up cause {cause!r}")
        if not isinstance(call_id, str) or not _CALL_ID.match(call_id):
            return
        call = self._by_id.get(call_id)
        if call is None:
            # Not a call this process placed or still tracks (it restarted,
            # or the call is over). If the switch still has it, end it.
            self._orphans.add(switch_uuid_for(call_id))
            await self._end_orphans_now()
            return
        if call.requested is None:
            call.requested = (cause, "caller" if cause == "caller_hangup" else "service")
        await self._kill(call)

    # ----------------------------------------------------------- the switch
    def _on_event(self, headers: Event, body: str) -> None:
        try:
            name = headers.get("Event-Name", "")
            if name == "BACKGROUND_JOB":
                self._on_job(headers, body)
                return
            call = self._calls.get(headers.get("Unique-ID", ""))
            if call is None or call.done:
                return
            if name == "CHANNEL_ANSWER":
                self._on_answer(call, headers)
            elif name == "CHANNEL_HANGUP_COMPLETE":
                self._on_hangup_complete(call, headers)
        except Exception:
            log.exception("could not process a switch event")

    def _on_job(self, headers: Event, body: str) -> None:
        call = self._by_job.get(headers.get("Job-UUID", ""))
        result = body.strip()
        if call is None or call.done or not result.startswith("-ERR"):
            return
        # A failed originate normally also produces a hang-up record with the
        # full facts. When the switch never created a channel, there is none.
        switch_cause = result[4:].strip().split(" ")[0] or "UNKNOWN"
        asyncio.get_running_loop().call_later(
            self._timing.job_failure_grace, self._job_failed, call, switch_cause
        )

    def _job_failed(self, call: _Call, switch_cause: str) -> None:
        if call.done or call.answered_clock is not None:
            return
        cause, by = call.requested or _unanswered_cause(switch_cause)
        self._finish(
            call,
            answered=False,
            answered_at=None,
            ended_at=_utcnow(),
            billsec=0,
            cause=cause,
            by=by,
            detail={"switch_hangup_cause": switch_cause, "billsec_source": "not_answered",
                    "note": "the switch could not place the call"},
        )

    def _on_answer(self, call: _Call, headers: Event) -> None:
        if call.answered_clock is not None:
            return
        self._mark_answered(call, _micros(headers.get("Caller-Channel-Answered-Time")))
        call.keeper = self._spawn(self._keep_lease(call))

    def _mark_answered(self, call: _Call, answered_micros: int) -> None:
        assert self._queue is not None
        call.answered_clock = asyncio.get_running_loop().time()
        call.answered_at = _from_micros(answered_micros) if answered_micros else _utcnow()
        limit = call.request.max_seconds
        if limit is not None:
            # Counted from the switch's own answer time, rounded up to its
            # one-second scheduler: the payer gets at least what was paid for.
            call.max_at = str(-(-answered_micros // 1_000_000) + limit) if answered_micros else f"+{limit}"
        if call.ring_guard is not None:
            call.ring_guard.cancel()
            call.ring_guard = None
        self._queue.answered(call.request.call_id, call.answered_at)

    def _on_hangup_complete(self, call: _Call, headers: Event) -> None:
        answered_micros = _micros(headers.get("Caller-Channel-Answered-Time"))
        hangup_micros = _micros(headers.get("Caller-Channel-Hangup-Time"))
        answered = call.answered_clock is not None or answered_micros > 0
        if answered and call.answered_clock is None:
            self._mark_answered(call, answered_micros)   # the answer event was missed

        switch_cause = headers.get("Hangup-Cause") or headers.get("variable_hangup_cause") or "UNKNOWN"
        disposition = headers.get("variable_sip_hangup_disposition", "")
        billmsec = headers.get("variable_billmsec", "")

        if not answered:
            billsec, source = 0, "not_answered"
        elif billmsec.isdigit():
            billsec, source = math.ceil(int(billmsec) / 1000), "switch_billmsec"
        elif answered_micros and hangup_micros >= answered_micros:
            billsec, source = math.ceil((hangup_micros - answered_micros) / 1_000_000), "switch_times"
        else:
            billsec, source = self._clock_billsec(call), "driver_clock"

        limit = call.request.max_seconds
        if billmsec.isdigit():
            answered_ms = int(billmsec)
        elif answered_micros and hangup_micros >= answered_micros:
            answered_ms = (hangup_micros - answered_micros) // 1000
        else:
            answered_ms = billsec * 1000

        if call.requested is not None and disposition not in _FAR_END_DISPOSITIONS:
            cause, by = call.requested
        elif answered and limit is not None and switch_cause == "ALLOTTED_TIMEOUT" and answered_ms >= limit * 1000:
            cause, by = "max_duration", "service"    # the fixed hang-up in the switch came due
        elif not answered:
            cause, by = _unanswered_cause(switch_cause)
        elif disposition == "recv_bye" or (not disposition and switch_cause == "NORMAL_CLEARING"):
            cause, by = "callee_hangup", "callee"
        else:
            cause, by = "failed", "switch"

        detail = {
            "switch_hangup_cause": switch_cause,
            "billsec_source": source,
            "sip_hangup_disposition": disposition,
            "billmsec": billmsec,
            "sip_term_status": headers.get("variable_sip_term_status", ""),
            "hangup_cause_q850": headers.get("variable_hangup_cause_q850", ""),
        }
        self._finish(
            call,
            answered=answered,
            answered_at=call.answered_at,
            ended_at=_from_micros(hangup_micros) if hangup_micros else _utcnow(),
            billsec=billsec,
            cause=cause,
            by=by,
            detail={k: v for k, v in detail.items() if v != ""},
        )

    # ------------------------------------------------------------- in-switch hang-ups
    async def _keep_lease(self, call: _Call) -> None:
        """Move the lease forward while this process is alive, and arm the
        paid maximum once.

        The lease commands go in one write: the old hang-up is removed and the
        new one armed, or neither. ``sched_del <uuid>`` removes only the tasks
        in the channel's own scheduler group, which is where ``sched_hangup``
        puts them. The paid maximum is a ``sched_api`` task in a group of its
        own, so no refresh touches it. A call whose lease or maximum cannot be
        armed is ended: no call stays up without them."""
        first = True
        while not call.done:
            conn = self._conn
            if conn is None:
                return
            commands = [
                f"sched_del {call.uuid}",
                f"sched_hangup +{self._lease} {call.uuid} ALLOTTED_TIMEOUT",
            ]
            if call.max_at and first:
                commands.append(f"sched_api {call.max_at} x402max-{call.uuid} uuid_kill {call.uuid} ALLOTTED_TIMEOUT")
            try:
                replies = await conn.api(*commands)
                armed = next((r for r in replies[1:] if not r.startswith("+OK")), "+OK")
            except EslError as e:
                armed = f"-ERR {e}"
            if call.done:
                return
            if armed.startswith("+OK") and first:
                first = False
                try:
                    await conn.api(f"uuid_broadcast {call.uuid} {_ANSWER_CHIME} aleg")
                except EslError:
                    pass    # the chime is a courtesy; the call does not depend on it
                if call.done:
                    return
            if not armed.startswith("+OK"):
                log.error("could not arm the in-switch hang-ups for %s; ending the call", call.request.call_id)
                if call.requested is None:
                    call.requested = ("failed", "switch")
                await self._kill(call)
                return
            await asyncio.sleep(self._refresh)

    def _ring_expired(self, call: _Call) -> None:
        call.ring_guard = None
        if call.done or call.answered_clock is not None:
            return
        if call.requested is None:
            call.requested = ("no_answer", "switch")
        self._spawn(self._kill(call))

    async def _kill(self, call: _Call) -> None:
        if call.done:
            return
        conn = self._conn
        if conn is None:
            self._orphans.add(call.uuid)
            self._finish_local(call, "the switch was not reachable for the hang-up")
            return
        try:
            (reply,) = await conn.api(f"uuid_kill {call.uuid} NORMAL_CLEARING")
        except EslError:
            reply = ""
        if call.done:
            return
        if reply.startswith("-ERR"):
            self._finish_local(call, "the switch no longer had the call")
        elif call.force_end is None:
            call.force_end = asyncio.get_running_loop().call_later(
                self._timing.kill_confirm,
                self._finish_local,
                call,
                "the switch did not report the hang-up",
            )

    async def _end_orphans_now(self) -> None:
        conn = self._conn
        if conn is not None:
            await self._end_orphans(conn)

    # -------------------------------------------------------------- ending
    def _clock_billsec(self, call: _Call) -> int:
        if call.answered_clock is None:
            return 0
        return max(1, math.ceil(asyncio.get_running_loop().time() - call.answered_clock))

    def _finish_local(self, call: _Call, note: str) -> None:
        """End a call the switch gave no hang-up record for. The answered
        time is then this process's own measurement, and says so."""
        if call.done:
            return
        answered = call.answered_clock is not None
        cause, by = call.requested or ("failed", "switch")
        self._finish(
            call,
            answered=answered,
            answered_at=call.answered_at,
            ended_at=_utcnow(),
            billsec=self._clock_billsec(call),
            cause=cause,
            by=by,
            detail={"billsec_source": "driver_clock" if answered else "not_answered", "note": note},
        )

    def _finish(
        self,
        call: _Call,
        *,
        answered: bool,
        answered_at: datetime | None,
        ended_at: datetime,
        billsec: int,
        cause: str,
        by: HangupBy,
        detail: dict[str, Any],
    ) -> None:
        if call.done or self._queue is None:
            return
        call.done = True
        self._forget(call)
        ended = CallEnded(
            call_id=call.request.call_id,
            answered=answered,
            started_at=call.started_at,
            answered_at=answered_at if answered else None,
            ended_at=ended_at,
            billsec=billsec if answered else 0,
            hangup_cause=cause,
            hangup_by=by,
            switch_uuid=call.uuid,
            detail=detail,
        )
        self._queue.ended(ended)

    def _forget(self, call: _Call) -> None:
        self._calls.pop(call.uuid, None)
        self._by_id.pop(call.request.call_id, None)
        self._by_job.pop(call.job_uuid, None)
        for timer in (call.ring_guard, call.force_end):
            if timer is not None:
                timer.cancel()
        call.ring_guard = call.force_end = None
        if call.keeper is not None and call.keeper is not asyncio.current_task():
            call.keeper.cancel()

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
