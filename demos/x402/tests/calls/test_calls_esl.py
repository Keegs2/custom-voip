import asyncio
import logging
from datetime import datetime, timezone

import pytest

from x402demo.calls import EslDriver, build_driver
from x402demo.calls.esl_client import EslError, assert_command_safe
from x402demo.calls.esl_driver import EslTiming, lease_seconds, switch_uuid_for
from x402demo.contracts import HANGUP_CAUSES, CallDriver, CallRequest, OriginateFailed, SimOptions
from x402demo.settings import SettingsError

from calls_support import ALLOWED, OTHER_ALLOWED, PASSWORD, FakeEsl, Recorder, call_id, make_settings, wait_until

FAST = EslTiming(
    connect_timeout=1.0, command_timeout=0.3, reconnect_min=0.02, reconnect_max=0.05,
    ring_guard=0.05, kill_confirm=0.08, job_failure_grace=0.05, stop_wait=0.1,
)
CHANNEL = switch_uuid_for(call_id())
ANSWERED = 1_700_000_010_000_000


@pytest.fixture
async def switch():
    server = FakeEsl()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def rig(switch):
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ESL_PORT=str(switch.port)), recorder, timing=FAST)
    await driver.start()
    await wait_until(lambda: switch.subscriptions)
    await wait_until(lambda: driver._conn is not None)
    yield driver, switch, recorder
    await driver.stop()


def request(n=1, to=ALLOWED, ring=30, sim=None):
    return CallRequest(call_id=call_id(n), to=to, ring_timeout_seconds=ring, sim=sim)


async def answered_call(driver, switch, recorder):
    await driver.originate(request())
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.answers)
    await wait_until(lambda: switch.api_commands("uuid_broadcast"))


def kill_then_report(switch, cause="NORMAL_CLEARING", **extra):
    """Make the fake switch behave like the real one: a uuid_kill is accepted
    and the hang-up record follows."""

    def handler(command):
        if command.startswith("uuid_kill "):
            switch.hangup_complete(command.split(" ")[1], cause, **extra)
        return "+OK"

    switch.api_handler = handler


# ------------------------------------------------------------------ connection
async def test_authenticates_subscribes_and_reports_health(rig):
    driver, switch, _ = rig
    assert switch.auth_attempts == [PASSWORD]
    assert switch.subscriptions == ["plain CHANNEL_ANSWER CHANNEL_HANGUP_COMPLETE BACKGROUND_JOB"]
    health = await driver.health()
    assert health["ok"] is True and health["driver"] == "esl"
    assert PASSWORD not in str(health)
    assert isinstance(driver, CallDriver)


async def test_the_factory_builds_the_esl_driver(switch):
    recorder = Recorder()
    driver = build_driver(make_settings(X402_ESL_PORT=str(switch.port)), recorder, recorder)
    assert isinstance(driver, EslDriver) and driver.name == "esl"
    assert (await driver.health())["ok"] is False


async def test_a_wrong_password_never_connects_and_is_never_shown(switch, caplog):
    caplog.set_level(logging.DEBUG)
    switch.password = "something-else"
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ESL_PORT=str(switch.port)), recorder, timing=FAST)
    await driver.start()
    await wait_until(lambda: len(switch.auth_attempts) >= 2)       # it keeps retrying
    health = await driver.health()
    assert health["ok"] is False
    assert "rejected the password" in health["detail"]
    with pytest.raises(OriginateFailed) as failed:
        await driver.originate(request())
    await driver.stop()
    assert PASSWORD not in caplog.text and PASSWORD not in str(health) and PASSWORD not in str(failed.value)
    assert PASSWORD not in repr(driver.__dict__["_last_error"])
    assert recorder.ends == []


async def test_an_address_the_switch_refuses_is_reported_plainly(switch):
    switch.rude = True
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ESL_PORT=str(switch.port)), recorder, timing=FAST)
    await driver.start()
    await wait_until(lambda: switch.connections >= 1)
    await wait_until(lambda: "access list" in driver._last_error)
    assert (await driver.health())["ok"] is False
    await driver.stop()


async def test_no_switch_at_all_is_not_an_error_at_start():
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ESL_PORT="1"), recorder, timing=FAST)
    await driver.start()
    await asyncio.sleep(0.05)
    assert (await driver.health())["ok"] is False
    with pytest.raises(OriginateFailed):
        await driver.originate(request())
    await driver.hangup(call_id(), "service_restart")       # remembered, not raised
    await driver.stop()


# -------------------------------------------------------------------- originate
async def test_originate_sends_exactly_one_safe_command(rig):
    driver, switch, recorder = rig
    await driver.originate(request(ring=25))
    (command,) = switch.commands
    assert command == (
        "originate {"
        f"origination_uuid={CHANNEL},"
        "origination_caller_id_number=+16175550100,"
        "origination_caller_id_name=+16175550100,"
        "originate_timeout=25,"
        "ignore_early_media=true,"
        "execute_on_answer=sched_hangup:+33,"
        "customer_id=42,"
        "product_type=api,"
        "direction=outbound,"
        "x402_demo=true,"
        f"x402_call_id={call_id()},"
        "sip_h_X-Carrier=primary"
        "}sofia/external/16175550123@10.0.0.5:5060 &echo()"
    )
    assert len(switch.job_uuids) == 1
    assert recorder.answers == [] and recorder.ends == []       # returned while ringing


async def test_answer_arms_the_lease_in_one_write_and_tells_the_listener_once(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    switch.answer(CHANNEL, ANSWERED)                             # a repeated event changes nothing
    await asyncio.sleep(0.03)

    assert recorder.answers == [(call_id(), datetime.fromtimestamp(ANSWERED / 1e6, tz=timezone.utc))]
    lease = [f"sched_del {CHANNEL}", f"sched_hangup +33 {CHANNEL} ALLOTTED_TIMEOUT"]
    assert lease in switch.writes                                # both commands arrived together
    assert switch.api_commands("uuid_broadcast") == [
        f"uuid_broadcast {CHANNEL} tone_stream://%(200,100,660);%(200,100,880);%(400,200,1100) aleg"
    ]


async def test_the_lease_is_moved_forward_while_the_driver_lives(rig):
    driver, switch, recorder = rig
    driver._refresh = 0.05
    await driver.originate(request())
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: len(switch.api_commands("sched_hangup")) >= 2, timeout=1.5)
    assert len(switch.api_commands("sched_del")) == len(switch.api_commands("sched_hangup"))
    assert len(switch.api_commands("uuid_broadcast")) == 1       # the chime plays once


async def test_a_lease_the_switch_will_not_arm_ends_the_call(rig):
    driver, switch, recorder = rig

    def handler(command):
        if command.startswith("sched_hangup"):
            return "-ERR no such command"
        if command.startswith("uuid_kill"):
            switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=900,
                                   variable_sip_hangup_disposition="send_bye")
        return "+OK"

    switch.api_handler = handler
    await driver.originate(request())
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (True, 1, "failed", "switch")
    assert switch.api_commands("uuid_broadcast") == []


# ------------------------------------------------- the paid maximum (capped calls)
def capped(max_seconds, n=1):
    return CallRequest(call_id=call_id(n), to=ALLOWED, ring_timeout_seconds=30, max_seconds=max_seconds)


def max_command(when):
    return f"sched_api {when} x402max-{CHANNEL} uuid_kill {CHANNEL} ALLOTTED_TIMEOUT"


async def test_a_capped_call_gets_a_fixed_hangup_in_the_switch_counted_from_its_answer(rig):
    driver, switch, recorder = rig
    await driver.originate(capped(120))
    assert "max" not in switch.commands[0] and "120" not in switch.commands[0]    # nothing is armed before the answer
    switch.answer(CHANNEL, ANSWERED + 250_000)                   # answered a quarter second into the switch's second
    await wait_until(lambda: switch.api_commands("uuid_broadcast"))
    lease = [f"sched_del {CHANNEL}", f"sched_hangup +33 {CHANNEL} ALLOTTED_TIMEOUT"]
    assert lease + [max_command(ANSWERED // 1_000_000 + 1 + 120)] in switch.writes      # one write, rounded up


async def test_lease_refreshes_never_remove_or_move_the_fixed_hangup(rig):
    driver, switch, recorder = rig
    driver._refresh = 0.03
    await driver.originate(capped(60))
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: len(switch.api_commands("sched_hangup")) >= 4)
    assert switch.api_commands("sched_api") == [max_command(ANSWERED // 1_000_000 + 60)]     # armed once
    assert set(switch.api_commands("sched_del")) == {f"sched_del {CHANNEL}"}                 # only the lease's group
    assert not [c for c in switch.commands if "x402max" in c and not c.startswith("sched_api")]


async def test_the_fixed_hangup_ends_a_capped_call_the_service_never_hangs_up(rig):
    driver, switch, recorder = rig
    switch.scale = 0.01                                          # the fake runs the scheduler: 30 s in 0.3 s
    driver._refresh = 0.05
    await driver.originate(capped(30))
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.ends, timeout=1.5)

    (ended,) = recorder.ends
    assert switch.fired == [(f"x402max-{CHANNEL}", "ALLOTTED_TIMEOUT")]     # the maximum, not the 33 s lease
    assert len(switch.api_commands("sched_hangup")) >= 4         # the lease was moved on all the while
    assert (ended.hangup_cause, ended.hangup_by, ended.answered) == ("max_duration", "service", True)
    assert ended.billsec == -(-int(ended.detail["billmsec"]) // 1000)       # exactly what the switch measured
    assert 30 <= ended.billsec <= 40
    assert switch.api_commands("uuid_kill") == []                # nobody asked: the switch did it


async def test_the_service_hanging_up_at_the_maximum_still_ends_the_call_once(rig):
    driver, switch, recorder = rig
    switch.scale = 0.01
    driver._refresh = 0.05
    await driver.originate(capped(30))
    switch.answer(CHANNEL, ANSWERED)
    await asyncio.sleep(0.29)
    await driver.hangup(call_id(), "max_duration")               # the service's own timer, a moment early or late
    await wait_until(lambda: recorder.ends)
    await asyncio.sleep(0.15)
    assert len(recorder.ends) == 1
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].hangup_by) == ("max_duration", "service")
    assert len(switch.fired) == 1


async def test_the_lease_still_cuts_a_capped_call_when_refreshing_stops(rig):
    driver, switch, recorder = rig
    switch.scale = 0.005
    driver._refresh = 60                                         # a service that is alive but no longer refreshing
    await driver.originate(capped(600))
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.ends, timeout=1.5)
    (ended,) = recorder.ends
    assert switch.fired == [(CHANNEL, "ALLOTTED_TIMEOUT")]       # the lease's group, at about 33 s
    assert (ended.hangup_cause, ended.hangup_by) == ("failed", "switch")
    assert 33 <= ended.billsec < 600


async def test_an_open_call_has_a_lease_and_no_fixed_hangup(rig):
    driver, switch, recorder = rig
    switch.scale = 0.005
    driver._refresh = 0.03
    await driver.originate(request())                            # max_seconds is None
    switch.answer(CHANNEL, ANSWERED)
    await asyncio.sleep(0.5)                                     # 100 switch seconds: three leases long
    assert recorder.ends == [] and switch.fired == []
    assert switch.api_commands("sched_api") == []
    assert len(switch.api_commands("sched_hangup")) >= 5
    await driver.hangup(call_id(), "payment_lapsed")
    await wait_until(lambda: recorder.ends)
    assert recorder.ends[0].hangup_cause == "payment_lapsed" and recorder.ends[0].billsec >= 100


async def test_a_maximum_the_switch_will_not_arm_ends_the_call(rig):
    driver, switch, recorder = rig

    def handler(command):
        if command.startswith("sched_api"):
            return "-ERR Invalid syntax"
        if command.startswith("uuid_kill"):
            switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=400,
                                   variable_sip_hangup_disposition="send_bye")
        return "+OK"

    switch.api_handler = handler
    await driver.originate(capped(120))
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].hangup_by, recorder.ends[0].billsec) == ("failed", "switch", 1)


async def test_an_early_lease_hangup_on_a_capped_call_is_not_called_max_duration(rig):
    driver, switch, recorder = rig
    await driver.originate(capped(120))
    switch.answer(CHANNEL, ANSWERED)
    await wait_until(lambda: recorder.answers)
    switch.hangup_complete(CHANNEL, "ALLOTTED_TIMEOUT", variable_billmsec=119_999,
                           variable_sip_hangup_disposition="send_bye")
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].billsec) == ("failed", 120)


async def test_an_answer_time_the_switch_did_not_give_falls_back_to_a_relative_maximum(rig):
    driver, switch, recorder = rig
    await driver.originate(capped(90))
    switch.send_event("CHANNEL_ANSWER", {"Unique-ID": CHANNEL})
    await wait_until(lambda: switch.api_commands("sched_api"))
    assert switch.api_commands("sched_api") == [max_command("+90")]


@pytest.mark.parametrize("bad", [0, -5, 86401, True, 30.0, "30", "30 x402max uuid_kill all", [30]])
async def test_a_maximum_that_is_not_a_whole_number_of_seconds_is_refused(rig, bad):
    driver, switch, recorder = rig
    with pytest.raises(OriginateFailed):
        await driver.originate(capped(bad))
    assert switch.commands == [] and recorder.ends == []


def test_the_lease_is_sized_from_the_paid_block_and_the_grace():
    assert lease_seconds(make_settings()) == 33
    assert lease_seconds(make_settings(X402_OPEN_INITIAL_SECONDS="60", X402_OPEN_EXTEND_SECONDS="120",
                                         X402_OPEN_GRACE_SECONDS="10")) == 70
    assert lease_seconds(make_settings(X402_OPEN_INITIAL_SECONDS="6", X402_OPEN_EXTEND_SECONDS="6",
                                         X402_OPEN_GRACE_SECONDS="0")) == 20


# ------------------------------------------------------------------- hang-ups
async def test_far_end_hangup_takes_the_answered_time_from_the_switch(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    switch.hangup_complete(
        CHANNEL, "NORMAL_CLEARING",
        **{"Caller-Channel-Answered-Time": ANSWERED, "Caller-Channel-Hangup-Time": ANSWERED + 12_001_000,
           "variable_billmsec": 12001, "variable_billsec": 12, "variable_sip_hangup_disposition": "recv_bye",
           "variable_hangup_cause_q850": 16},
    )
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert ended.call_id == call_id() and ended.switch_uuid == CHANNEL
    assert (ended.answered, ended.billsec) == (True, 13)        # 12.001 s rounds up, not down
    assert (ended.hangup_cause, ended.hangup_by) == ("callee_hangup", "callee")
    assert ended.answered_at == datetime.fromtimestamp(ANSWERED / 1e6, tz=timezone.utc)
    assert ended.ended_at == datetime.fromtimestamp((ANSWERED + 12_001_000) / 1e6, tz=timezone.utc)
    assert ended.detail["billsec_source"] == "switch_billmsec"
    assert ended.detail["switch_hangup_cause"] == "NORMAL_CLEARING"
    assert recorder.order == [f"answer:{call_id()}", f"end:{call_id()}"]
    assert (await driver.health())["detail"].endswith("0 calls in progress")
    assert recorder.events == []                                 # the service writes the timeline, not the driver
    await asyncio.sleep(0.05)
    assert switch.api_commands("uuid_kill") == []


@pytest.mark.parametrize(
    "billmsec, expected", [(0, 0), (1, 1), (999, 1), (1000, 1), (1001, 2), (59_999, 60), (60_000, 60), (60_001, 61)]
)
async def test_billsec_is_whole_seconds_rounded_up(rig, billmsec, expected):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=billmsec,
                           variable_sip_hangup_disposition="recv_bye")
    await wait_until(lambda: recorder.ends)
    assert recorder.ends[0].billsec == expected


async def test_billsec_falls_back_to_the_switch_timestamps(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    switch.hangup_complete(CHANNEL, "NORMAL_CLEARING",
                           **{"Caller-Channel-Answered-Time": ANSWERED, "Caller-Channel-Hangup-Time": ANSWERED + 4_200_000})
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].billsec, recorder.ends[0].detail["billsec_source"]) == (5, "switch_times")
    assert recorder.ends[0].hangup_cause == "callee_hangup"


@pytest.mark.parametrize(
    "cause, by", [("caller_hangup", "caller"), ("max_duration", "service"), ("payment_lapsed", "service"),
                  ("failed", "service"), ("service_restart", "service")],
)
async def test_service_hangup_kills_the_channel_and_keeps_its_cause(rig, cause, by):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    kill_then_report(switch, variable_billmsec=30_020, variable_sip_hangup_disposition="send_bye")
    await driver.hangup(call_id(), cause)
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert switch.api_commands("uuid_kill") == [f"uuid_kill {CHANNEL} NORMAL_CLEARING"]
    assert (ended.hangup_cause, ended.hangup_by, ended.billsec) == (cause, by, 31)
    assert ended.hangup_cause in HANGUP_CAUSES
    await driver.hangup(call_id(), "caller_hangup")               # after the end: nothing more to the listener
    await asyncio.sleep(0.03)
    assert len(recorder.ends) == 1


async def test_the_far_end_wins_when_it_hung_up_first(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    kill_then_report(switch, variable_billmsec=5000, variable_sip_hangup_disposition="recv_bye")
    await driver.hangup(call_id(), "payment_lapsed")
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].hangup_by) == ("callee_hangup", "callee")


async def test_repeated_hangups_send_the_first_cause_and_end_once(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    await asyncio.gather(driver.hangup(call_id(), "max_duration"), driver.hangup(call_id(), "caller_hangup"))
    switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=2000,
                           variable_sip_hangup_disposition="send_bye")
    await wait_until(lambda: recorder.ends)
    await asyncio.sleep(0.15)                                     # past the confirmation timer
    assert len(recorder.ends) == 1
    assert recorder.ends[0].hangup_cause == "max_duration"


async def test_hangup_while_ringing(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    kill_then_report(switch, variable_sip_hangup_disposition="send_cancel")
    await driver.hangup(call_id(), "caller_hangup")
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.answered_at, ended.billsec) == (False, None, 0)
    assert (ended.hangup_cause, ended.hangup_by) == ("caller_hangup", "caller")
    assert recorder.answers == []


async def test_a_kill_for_a_channel_the_switch_has_lost_ends_the_call_at_once(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    switch.api_handler = lambda command: "-ERR No such channel!" if command.startswith("uuid_kill") else "+OK"
    await driver.hangup(call_id(), "max_duration")
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.hangup_cause, ended.hangup_by, ended.answered) == ("max_duration", "service", True)
    assert ended.billsec == 1 and ended.detail["billsec_source"] == "driver_clock"


async def test_a_kill_the_switch_never_confirms_still_ends_the_call(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    await driver.hangup(call_id(), "payment_lapsed")
    assert recorder.ends == []
    await wait_until(lambda: recorder.ends)
    assert recorder.ends[0].hangup_cause == "payment_lapsed"
    assert recorder.ends[0].detail["note"] == "the switch did not report the hang-up"
    switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=9000)      # too late to count twice
    await asyncio.sleep(0.03)
    assert len(recorder.ends) == 1


async def test_hangup_of_an_unknown_call_still_tries_the_switch(rig):
    driver, switch, recorder = rig
    await driver.hangup(call_id(7), "service_restart")            # e.g. placed before a restart
    assert switch.api_commands("uuid_kill") == [f"uuid_kill {switch_uuid_for(call_id(7))} NORMAL_CLEARING"]
    assert recorder.ends == [] and recorder.answers == []


# ----------------------------------------------------------------- unanswered
@pytest.mark.parametrize(
    "switch_cause, cause, by",
    [("NO_ANSWER", "no_answer", "switch"), ("NO_USER_RESPONSE", "no_answer", "switch"),
     ("PROGRESS_TIMEOUT", "no_answer", "switch"), ("USER_BUSY", "busy", "callee"),
     ("CALL_REJECTED", "failed", "switch"), ("NORMAL_TEMPORARY_FAILURE", "failed", "switch"),
     ("UNALLOCATED_NUMBER", "failed", "switch")],
)
async def test_unanswered_calls_cost_nothing(rig, switch_cause, cause, by):
    driver, switch, recorder = rig
    await driver.originate(request())
    switch.hangup_complete(CHANNEL, switch_cause, **{"Caller-Channel-Answered-Time": 0, "variable_billmsec": 0,
                                                     "variable_sip_term_status": 486})
    switch.job_result(0, f"-ERR {switch_cause}")
    await wait_until(lambda: recorder.ends)
    await asyncio.sleep(0.1)                                      # past the job-failure grace
    (ended,) = recorder.ends
    assert (ended.answered, ended.answered_at, ended.billsec) == (False, None, 0)
    assert (ended.hangup_cause, ended.hangup_by) == (cause, by)
    assert ended.detail["switch_hangup_cause"] == switch_cause
    assert recorder.answers == []


@pytest.mark.parametrize(
    "result, cause, by", [("-ERR GATEWAY_DOWN", "failed", "switch"), ("-ERR USER_BUSY", "busy", "callee"),
                          ("-ERR NO_ANSWER", "no_answer", "switch"), ("-ERR", "failed", "switch")],
)
async def test_a_failed_job_with_no_channel_still_ends_the_call(rig, result, cause, by):
    driver, switch, recorder = rig
    await driver.originate(request())
    switch.job_result(0, result)
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (False, 0, cause, by)


async def test_a_successful_job_result_is_not_an_event_of_its_own(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    switch.job_result(0, f"+OK {CHANNEL}")
    await asyncio.sleep(0.1)
    assert recorder.answers == [] and recorder.ends == []


async def test_the_driver_ends_a_call_the_switch_lets_ring_too_long(rig):
    driver, switch, recorder = rig
    kill_then_report(switch, variable_sip_hangup_disposition="send_cancel")
    await driver.originate(request(ring=1))
    await asyncio.sleep(0.9)
    assert recorder.ends == []
    await wait_until(lambda: recorder.ends, timeout=1.0)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (False, 0, "no_answer", "switch")
    assert switch.api_commands("uuid_kill") == [f"uuid_kill {CHANNEL} NORMAL_CLEARING"]


async def test_an_answer_the_driver_missed_is_still_reported_before_the_end(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", **{"Caller-Channel-Answered-Time": ANSWERED,
                                                          "variable_billmsec": 7500})
    await wait_until(lambda: recorder.ends)
    assert recorder.order == [f"answer:{call_id()}", f"end:{call_id()}"]
    assert (recorder.ends[0].answered, recorder.ends[0].billsec) == (True, 8)


async def test_events_for_other_channels_are_ignored(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    other = "0b7a4f0e-1111-4222-8333-444455556666"
    switch.answer(other)
    switch.hangup_complete(other, "NORMAL_CLEARING", variable_billmsec=1000)
    switch.send_event("BACKGROUND_JOB", {"Job-UUID": other}, body="-ERR USER_BUSY\n")
    switch.send_event("CHANNEL_ANSWER", {})
    await asyncio.sleep(0.1)
    assert recorder.answers == [] and recorder.ends == []


# ------------------------------------------------------- lost switch and stop
async def test_a_lost_connection_ends_every_call_once_and_kills_them_on_return(rig):
    driver, switch, recorder = rig
    await answered_call(driver, switch, recorder)
    await driver.originate(request(2, to=OTHER_ALLOWED))          # still ringing
    switch.drop()
    await wait_until(lambda: len(recorder.ends) == 2)

    by_id = {e.call_id: e for e in recorder.ends}
    talked = by_id[call_id(1)]
    assert (talked.answered, talked.hangup_cause, talked.hangup_by) == (True, "failed", "switch")
    assert talked.billsec == 1 and talked.detail["billsec_source"] == "driver_clock"
    ringing = by_id[call_id(2)]
    assert (ringing.answered, ringing.billsec, ringing.hangup_cause) == (False, 0, "failed")

    await wait_until(lambda: switch.connections == 2 and len(switch.api_commands("uuid_kill")) == 2)
    assert set(switch.api_commands("uuid_kill")) == {
        f"uuid_kill {CHANNEL} NORMAL_CLEARING",
        f"uuid_kill {switch_uuid_for(call_id(2))} NORMAL_CLEARING",
    }
    await wait_until(lambda: driver._conn is not None)
    assert (await driver.health())["ok"] is True
    await asyncio.sleep(0.05)
    assert len(recorder.ends) == 2

    await driver.originate(request(3))                            # and it works again
    assert len(switch.api_commands("originate")) == 3


async def test_stop_hangs_up_and_ends_every_call_exactly_once(switch):
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ESL_PORT=str(switch.port)), recorder, timing=FAST)
    await driver.start()
    await wait_until(lambda: driver._conn is not None)
    await answered_call(driver, switch, recorder)
    await driver.originate(request(2, to=OTHER_ALLOWED))

    def handler(command):
        if command == f"uuid_kill {CHANNEL} NORMAL_CLEARING":     # the switch reports the first, not the second
            switch.hangup_complete(CHANNEL, "NORMAL_CLEARING", variable_billmsec=45_100,
                                   variable_sip_hangup_disposition="send_bye")
        return "+OK"

    switch.api_handler = handler
    await driver.stop()
    await driver.stop()

    by_id = {e.call_id: e for e in recorder.ends}
    assert len(recorder.ends) == 2 and len(by_id) == 2
    first, second = by_id[call_id(1)], by_id[call_id(2)]
    assert (first.hangup_cause, first.hangup_by, first.billsec) == ("service_restart", "service", 46)
    assert first.detail["billsec_source"] == "switch_billmsec"
    assert (second.hangup_cause, second.hangup_by, second.answered, second.billsec) == (
        "service_restart", "service", False, 0)
    assert len(switch.api_commands("uuid_kill")) == 2
    assert (await driver.health())["ok"] is False
    with pytest.raises(OriginateFailed):
        await driver.originate(request(3))


# ---------------------------------------------------------- refused originates
async def test_an_originate_the_switch_refuses_promises_nothing(rig):
    driver, switch, recorder = rig
    switch.accept_bgapi = False
    with pytest.raises(OriginateFailed):
        await driver.originate(request())
    await wait_until(lambda: switch.api_commands("uuid_kill"))     # in case the switch started it anyway
    await asyncio.sleep(0.1)
    assert recorder.ends == [] and recorder.answers == []
    switch.accept_bgapi = True
    await driver.originate(request())                              # the id is free again


async def test_a_connection_lost_during_originate_raises_and_promises_nothing(rig):
    driver, switch, recorder = rig
    original = switch._handle

    def drop_on_bgapi(lines, together):
        if lines[0].startswith("bgapi"):
            switch.drop()
        else:
            original(lines, together)

    switch._handle = drop_on_bgapi
    with pytest.raises(OriginateFailed):
        await driver.originate(request())
    switch._handle = original
    await wait_until(lambda: switch.connections == 2)
    await asyncio.sleep(0.1)
    assert recorder.ends == []


async def test_duplicate_call_ids_are_refused(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    with pytest.raises(OriginateFailed):
        await driver.originate(request())
    assert len(switch.api_commands("originate")) == 1


@pytest.mark.parametrize(
    "bad",
    [
        dict(call_id="call_123"),
        dict(call_id="call_" + "g" * 20),
        dict(call_id="call_" + "A" * 20),
        dict(call_id=call_id() + "\n"),
        dict(call_id=call_id() + ",sip_h_X-Carrier=emergency"),
        dict(call_id=call_id() + "}sofia/external/911@x &park()"),
        dict(call_id="${esl_password}"),
        dict(call_id=None),
        dict(to="+16175550124"),                                   # valid, not on the allow-list
        dict(to="16175550123"),                                    # not canonical
        dict(to="+16175550123\n\napi fsctl shutdown"),
        dict(to="+16175550123,origination_caller_id_number=911"),
        dict(to="+16175550123@evil.example"),
        dict(to="+16175550123 &lua(x)"),
        dict(to="+442071838750"),
        dict(to="+19005550123"),
        dict(to="911"),
        dict(to=None),
        dict(ring_timeout_seconds=0),
        dict(ring_timeout_seconds=121),
        dict(ring_timeout_seconds="30,originate_timeout=9999"),
        dict(ring_timeout_seconds=True),
        dict(ring_timeout_seconds=30.5),
        dict(sim=SimOptions()),
    ],
)
async def test_nothing_unsafe_ever_reaches_the_switch(rig, bad):
    driver, switch, recorder = rig
    fields = {"call_id": call_id(), "to": ALLOWED, "ring_timeout_seconds": 30, "sim": None, **bad}
    with pytest.raises(OriginateFailed):
        await driver.originate(CallRequest(**fields))
    await asyncio.sleep(0.02)
    assert switch.commands == []
    assert recorder.ends == []


@pytest.mark.parametrize("bad_id", ["call_123", call_id() + "\napi fsctl shutdown", call_id() + " ALL", "", None, 7])
async def test_hangup_ignores_ids_that_are_not_call_ids(rig, bad_id):
    driver, switch, recorder = rig
    await driver.hangup(bad_id, "caller_hangup")
    await asyncio.sleep(0.02)
    assert switch.commands == []


async def test_hangup_refuses_a_cause_that_is_not_in_the_contract(rig):
    driver, switch, recorder = rig
    await driver.originate(request())
    for cause in ("NORMAL_CLEARING", "caller_hangup\napi fsctl shutdown", ""):
        with pytest.raises(ValueError):
            await driver.hangup(call_id(), cause)
    assert switch.api_commands("uuid_kill") == []


@pytest.mark.parametrize("command", ["status\n\napi fsctl shutdown", "status\r", "x\x00", ""])
def test_the_client_never_sends_a_command_with_a_line_break(command):
    with pytest.raises(EslError):
        assert_command_safe(command)


@pytest.mark.parametrize(
    "override",
    [
        {"X402_ESL_SBC_PROXY": "10.0.0.5"},
        {"X402_ESL_SBC_PROXY": "10.0.0.5:5060 &lua(x)"},
        {"X402_ESL_SBC_PROXY": "10.0.0.5:5060,sip_h_X-Carrier=emergency"},
        {"X402_ESL_SBC_PROXY": "10.0.0.5:0"},
        {"X402_ESL_SBC_PROXY": "10.0.0.5:70000"},
        {"X402_ESL_SBC_PROXY": "sbc/../x:5060"},
        {"X402_ESL_HOST": "fs host"},
        {"X402_ESL_HOST": "fs;rm"},
        {"X402_ESL_CUSTOMER_ID": "-4"},
    ],
)
def test_settings_that_would_end_up_in_a_command_are_checked(override):
    recorder = Recorder()
    with pytest.raises(SettingsError) as refused:
        EslDriver(make_settings(**override), recorder)
    assert PASSWORD not in str(refused.value)
