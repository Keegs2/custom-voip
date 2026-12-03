import asyncio
from datetime import timezone

import pytest

from x402demo.calls import SimulatedDriver, build_driver
from x402demo.contracts import HANGUP_CAUSES, CallDriver, CallRequest, OriginateFailed, SimOptions

from calls_support import Recorder, call_id, make_settings, wait_until

TO = "+16175550123"


@pytest.fixture
async def sim():
    recorder = Recorder()
    driver = SimulatedDriver(recorder)
    await driver.start()
    yield driver, recorder
    await driver.stop()


def request(n=1, *, ring_timeout=30, **sim_options):
    return CallRequest(call_id=call_id(n), to=TO, ring_timeout_seconds=ring_timeout, sim=SimOptions(**sim_options))


async def test_satisfies_the_driver_protocol_and_the_factory_builds_it():
    recorder = Recorder()
    driver = build_driver(make_settings(X402_CALL_DRIVER="simulated"), recorder, recorder)
    assert isinstance(driver, SimulatedDriver)
    assert isinstance(driver, CallDriver)
    assert driver.name == "simulated"
    assert (await driver.health()) == {"ok": False, "driver": "simulated", "detail": "not started"}
    await driver.start()
    assert (await driver.health())["ok"] is True
    await driver.stop()


async def test_answered_call_ended_by_the_payer(sim):
    driver, recorder = sim
    await driver.originate(request(ring_seconds=0.02))
    assert recorder.answers == [] and recorder.ends == []     # returned while still ringing
    await wait_until(lambda: recorder.answers)
    await asyncio.sleep(0.03)
    await driver.hangup(call_id(), "caller_hangup")
    await wait_until(lambda: recorder.ends)

    (ended,) = recorder.ends
    assert ended.call_id == call_id()
    assert ended.answered is True
    assert ended.billsec == 1                                  # a few hundredths of a second, rounded up
    assert (ended.hangup_cause, ended.hangup_by) == ("caller_hangup", "caller")
    assert ended.answered_at == recorder.answers[0][1]
    assert ended.started_at <= ended.answered_at <= ended.ended_at
    assert ended.started_at.tzinfo is timezone.utc
    assert ended.switch_uuid is None
    assert recorder.events == []                               # the service writes the timeline, not the driver
    assert recorder.order == [f"answer:{call_id()}", f"end:{call_id()}"]


@pytest.mark.parametrize("cause", ["max_duration", "payment_lapsed", "failed", "service_restart"])
async def test_service_hangups_keep_their_cause(sim, cause):
    driver, recorder = sim
    await driver.originate(request(ring_seconds=0))
    await wait_until(lambda: recorder.answers)
    await driver.hangup(call_id(), cause)
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].hangup_by) == (cause, "service")
    assert recorder.ends[0].hangup_cause in HANGUP_CAUSES


async def test_far_end_hangs_up_and_is_billed_as_scripted(sim):
    driver, recorder = sim
    await driver.originate(request(ring_seconds=0, remote_hangup_after=0.03))
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (True, 1, "callee_hangup", "callee")
    assert len(recorder.answers) == 1


@pytest.mark.parametrize(
    "outcome, cause, by",
    [("no_answer", "no_answer", "switch"), ("busy", "busy", "callee"), ("failed", "failed", "switch")],
)
async def test_unanswered_outcomes_cost_nothing(sim, outcome, cause, by):
    driver, recorder = sim
    await driver.originate(request(outcome=outcome, ring_seconds=0.02, remote_hangup_after=5))
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.answered_at, ended.billsec) == (False, None, 0)
    assert (ended.hangup_cause, ended.hangup_by) == (cause, by)
    assert recorder.answers == []


async def test_an_answer_slower_than_the_ring_timeout_is_no_answer(sim):
    driver, recorder = sim
    await driver.originate(request(ring_timeout=0, ring_seconds=5))
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].answered, recorder.ends[0].hangup_cause) == (False, "no_answer")
    assert recorder.answers == []


async def test_an_answer_exactly_at_the_ring_timeout_still_answers(sim):
    driver, recorder = sim
    await driver.originate(request(ring_timeout=0, ring_seconds=0))
    await wait_until(lambda: recorder.answers)


async def test_hangup_while_ringing(sim):
    driver, recorder = sim
    await driver.originate(request(ring_seconds=5))
    await driver.hangup(call_id(), "caller_hangup")
    await wait_until(lambda: recorder.ends)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (False, 0, "caller_hangup", "caller")
    await asyncio.sleep(0.03)
    assert recorder.answers == []


async def test_billsec_rounds_up_but_forgives_a_late_timer(sim):
    driver, recorder = sim
    for n, talked, expected in [(1, 119.98, 120), (2, 120.03, 120), (3, 120.2, 121), (4, 6.0, 6), (5, 0.0, 1)]:
        await driver.originate(request(n, ring_seconds=0))
        await wait_until(lambda: len(recorder.answers) == n)
        driver._calls[call_id(n)].answered_clock -= talked     # as if the call had lasted this long
        await driver.hangup(call_id(n), "max_duration")
        await wait_until(lambda: len(recorder.ends) == n)
        assert recorder.ends[-1].billsec == expected, talked


async def test_far_end_hangup_time_rounds_up_to_whole_seconds(sim, monkeypatch):
    driver, recorder = sim
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda seconds: real_sleep(0))
    await driver.originate(request(ring_seconds=0, remote_hangup_after=61.2))
    await real_sleep(0.02)
    monkeypatch.undo()
    await wait_until(lambda: recorder.ends)
    assert recorder.ends[0].billsec == 62


async def test_hangup_is_idempotent_and_ignores_unknown_calls(sim):
    driver, recorder = sim
    await driver.hangup(call_id(9), "caller_hangup")
    await driver.originate(request(ring_seconds=0))
    await wait_until(lambda: recorder.answers)
    await asyncio.gather(*(driver.hangup(call_id(), cause) for cause in ("caller_hangup", "max_duration")))
    await driver.hangup(call_id(), "payment_lapsed")
    await asyncio.sleep(0.03)
    assert len(recorder.ends) == 1
    assert recorder.ends[0].hangup_cause == "caller_hangup"
    with pytest.raises(ValueError):
        await driver.hangup(call_id(), "NORMAL_CLEARING")


async def test_far_end_and_service_hanging_up_together_end_the_call_once(sim):
    driver, recorder = sim
    await driver.originate(request(ring_seconds=0, remote_hangup_after=0.02))
    await wait_until(lambda: recorder.answers)
    await asyncio.sleep(0.02)
    await driver.hangup(call_id(), "max_duration")
    await asyncio.sleep(0.05)
    assert len(recorder.ends) == 1


async def test_stop_ends_every_call_exactly_once():
    recorder = Recorder()
    driver = SimulatedDriver(recorder)
    await driver.start()
    await driver.originate(request(1, ring_seconds=0))
    await driver.originate(request(2, ring_seconds=5))
    await driver.originate(request(3, ring_seconds=0, remote_hangup_after=0.01))
    await wait_until(lambda: len(recorder.ends) == 1)
    await driver.stop()
    await driver.stop()

    by_id = {e.call_id: e for e in recorder.ends}
    assert len(recorder.ends) == 3 and len(by_id) == 3
    assert (by_id[call_id(1)].answered, by_id[call_id(1)].hangup_cause, by_id[call_id(1)].hangup_by) == (
        True, "service_restart", "service")
    assert (by_id[call_id(2)].answered, by_id[call_id(2)].hangup_cause) == (False, "service_restart")
    assert by_id[call_id(3)].hangup_cause == "callee_hangup"
    with pytest.raises(OriginateFailed):
        await driver.originate(request(4))


async def test_a_listener_may_hang_up_from_inside_on_answer(sim):
    driver, recorder = sim
    recorder.on_answer_hook = lambda cid: driver.hangup(cid, "max_duration")
    await driver.originate(request(ring_seconds=0))
    await wait_until(lambda: recorder.ends)
    assert recorder.order == [f"answer:{call_id()}", f"end:{call_id()}"]


async def test_a_failing_listener_does_not_stop_later_calls(sim):
    driver, recorder = sim

    def boom(cid):
        raise RuntimeError("listener bug")

    recorder.on_answer_hook = boom
    await driver.originate(request(1, ring_seconds=0, remote_hangup_after=0.01))
    await driver.originate(request(2, ring_seconds=0, remote_hangup_after=0.01))
    await wait_until(lambda: len(recorder.ends) == 2)


async def test_two_calls_run_side_by_side(sim):
    driver, recorder = sim
    await driver.originate(request(1, ring_seconds=0.03))
    await driver.originate(request(2, outcome="busy", ring_seconds=0))
    await wait_until(lambda: recorder.answers and recorder.ends)
    assert recorder.ends[0].call_id == call_id(2)
    assert recorder.answers[0][0] == call_id(1)
    assert (await driver.health())["detail"] == "simulated calls, 1 in progress"


async def test_originate_refuses_what_it_cannot_run(sim):
    driver, recorder = sim
    with pytest.raises(OriginateFailed):
        await SimulatedDriver(recorder).originate(request())     # not started
    await driver.originate(request(ring_seconds=5))
    with pytest.raises(OriginateFailed):
        await driver.originate(request(ring_seconds=5))                    # same call id
    bad = [
        dict(outcome="explode"), dict(ring_seconds=-1), dict(ring_seconds=float("nan")),
        dict(ring_seconds=float("inf")), dict(ring_seconds="2"), dict(ring_seconds=True),
        dict(remote_hangup_after=0), dict(remote_hangup_after=-3), dict(remote_hangup_after=float("nan")),
    ]
    for n, options in enumerate(bad, start=10):
        with pytest.raises(OriginateFailed):
            await driver.originate(request(n, **options))
    with pytest.raises(OriginateFailed):
        await driver.originate(request(30, ring_timeout=-1))
    await asyncio.sleep(0.02)
    assert recorder.ends == []                                             # a refused originate promises nothing


async def test_a_request_without_sim_options_answers_after_the_default_ring(sim, monkeypatch):
    driver, recorder = sim
    slept = []
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        slept.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    await driver.originate(CallRequest(call_id=call_id(), to=TO, ring_timeout_seconds=30))
    await real_sleep(0.02)
    monkeypatch.undo()
    assert slept[0] == 2.0
    assert len(recorder.answers) == 1


# ------------------------------------------------- the paid maximum (capped calls)
def capped(max_seconds, n=1, **sim_options):
    return CallRequest(call_id=call_id(n), to=TO, ring_timeout_seconds=30, sim=SimOptions(**sim_options),
                       max_seconds=max_seconds)


async def test_a_capped_call_ends_itself_at_the_maximum_when_the_service_never_hangs_up(sim):
    driver, recorder = sim
    await driver.originate(capped(1, ring_seconds=0))
    await wait_until(lambda: recorder.ends, timeout=2.0)
    (ended,) = recorder.ends
    assert (ended.answered, ended.billsec, ended.hangup_cause, ended.hangup_by) == (True, 1, "max_duration", "service")
    assert 0.95 <= (ended.ended_at - ended.answered_at).total_seconds() < 1.5


async def test_the_maximum_bills_exactly_what_was_paid_for(sim, monkeypatch):
    driver, recorder = sim
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda seconds: real_sleep(0))
    await driver.originate(capped(120, ring_seconds=0))
    await real_sleep(0.02)
    monkeypatch.undo()
    (ended,) = recorder.ends
    assert (ended.billsec, ended.hangup_cause, ended.hangup_by) == (120, "max_duration", "service")


async def test_the_far_end_hanging_up_before_the_maximum_wins(sim, monkeypatch):
    driver, recorder = sim
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda seconds: real_sleep(0))
    await driver.originate(capped(120, 1, ring_seconds=0, remote_hangup_after=45.5))
    await driver.originate(capped(120, 2, ring_seconds=0, remote_hangup_after=300))
    await driver.originate(capped(120, 3, ring_seconds=0, remote_hangup_after=120))
    await real_sleep(0.02)
    monkeypatch.undo()
    by_id = {e.call_id: (e.hangup_cause, e.billsec) for e in recorder.ends}
    assert by_id == {call_id(1): ("callee_hangup", 46), call_id(2): ("max_duration", 120),
                     call_id(3): ("max_duration", 120)}


async def test_the_service_hanging_up_at_the_maximum_too_ends_the_call_once(sim):
    driver, recorder = sim
    await driver.originate(capped(1, ring_seconds=0))
    await wait_until(lambda: recorder.answers)
    driver._calls[call_id()].answered_clock -= 0.999            # the service's timer lands at the same moment
    task = driver._calls[call_id()].task
    await driver.hangup(call_id(), "max_duration")
    await asyncio.sleep(0.03)
    assert task.cancelled()                                     # the driver's own timer is gone with the call
    assert len(recorder.ends) == 1
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].billsec) == ("max_duration", 1)


async def test_an_open_call_has_no_maximum(sim, monkeypatch):
    driver, recorder = sim
    slept = []
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        slept.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    await driver.originate(request(ring_seconds=0))
    await real_sleep(0.02)
    monkeypatch.undo()
    assert slept == [0] and recorder.ends == []                 # answered, and nothing is waiting to end it
    assert len(recorder.answers) == 1


async def test_an_unanswered_capped_call_never_reaches_the_maximum(sim):
    driver, recorder = sim
    await driver.originate(capped(1, outcome="busy", ring_seconds=0))
    await wait_until(lambda: recorder.ends)
    assert (recorder.ends[0].hangup_cause, recorder.ends[0].billsec) == ("busy", 0)


@pytest.mark.parametrize("bad", [0, -1, True, 30.0, "30"])
async def test_a_maximum_that_is_not_a_whole_number_of_seconds_is_refused(sim, bad):
    driver, recorder = sim
    with pytest.raises(OriginateFailed):
        await driver.originate(capped(bad))
    assert recorder.ends == []
