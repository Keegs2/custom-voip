"""Confirmation before routing, enforced by the helper (ported from the reference's
test_converse_confirm.py and test_converse_barge.py, for `route_call`). The helper's clock is
moved by hand."""

import unittest

from bab import converse, live_wire
from bab.tests.support import Driver, StubLink, event, plan_doc

LOUD = b"a" + b"\x00\x40" * 320
QUIET = b"a" + b"\x01\x00" * 320
SECOND = b"\x00" * (2 * live_wire.AUDIO_OUT_RATE)


def confirm_plan():
    return plan_doc(confirm_before_routing=True)


class ConfirmTest(Driver):
    PLAN = staticmethod(confirm_plan)

    def loud(self, frames=converse.CONFIRM_SPEECH_FRAMES):
        for _ in range(frames):
            self.leg(LOUD)

    def asks(self, seconds=2.0):
        """The model says its question as one finished turn; the leg plays it to the end."""
        self.link(event("audio", audio=SECOND * int(seconds)), event("turn_complete"))
        self.leg(b"p")
        self.wait(seconds)
        self.leg(b"e")

    def yes(self):
        self.wait(1.0)
        self.loud()

    def held(self, response):
        self.assertEqual(response["result"], "not_sent")
        self.assertIn("ask if that is right", response["next_step"])
        self.assertIsNone(self.talk.chosen)

    def test_the_first_call_is_held_and_a_yes_after_the_question_routes(self):
        self.held(self.route("sales", "frustrated"))
        self.assertEqual((self.talk.pending, self.talk.route_holds), ("sales", 1))
        self.asks()
        self.yes()
        self.assertEqual(self.route("sales", "neutral"), {"result": "ok"})
        self.assertEqual((self.talk.result, self.talk.chosen, self.talk.confirmed), ("route", ("route", "sales"), True))

    def test_asking_and_routing_in_the_same_breath_is_held(self):
        self.held(self.route("sales"))
        self.link(event("audio", audio=SECOND))
        self.leg(b"p")
        self.wait(0.6)
        self.loud(20)
        self.held(self.route("sales"))
        self.assertEqual(self.talk.route_holds, 2)

    def test_the_question_must_be_spoken_after_the_hold(self):
        self.held(self.route("sales"))
        self.wait(1.0)
        self.loud(30)
        self.link(event("caller_text", text="Yes"))
        self.held(self.route("sales"))

    def test_a_quiet_yes_the_service_transcribed_is_an_answer(self):
        self.held(self.route("sales"))
        self.asks()
        self.wait(1.0)
        for _ in range(20):
            self.leg(QUIET)
        self.link(event("caller_text", text="<noise>"))
        self.assertFalse(self.talk.pending_heard)
        self.link(event("caller_text", text="Yes."))
        self.assertEqual(self.route("sales"), {"result": "ok"})

    def test_another_route_replaces_the_held_one_and_needs_its_own_yes(self):
        self.held(self.route("sales"))
        self.asks()
        self.yes()
        self.held(self.route("front_desk"))
        self.held(self.route("sales"))
        self.assertEqual(self.talk.pending, "sales")

    def test_a_model_that_never_waits_is_an_engine_failure(self):
        self.held(self.route("sales"))
        for _ in range(converse.UNCONFIRMED_ROUTE_LIMIT - 1):
            self.asks()
            self.held(self.route("sales"))
        answers = len(self.talk.active.sent)
        self.asks()
        self.assertIsNone(self.route("sales"))  # no answer: nothing more is said
        self.assertEqual(len(self.talk.active.sent), answers)
        self.assertEqual((self.talk.result, self.talk.reason), ("error", "unconfirmed_route"))

    def test_a_caller_who_keeps_changing_their_mind_never_reaches_the_count(self):
        for round_ in range(12):
            self.held(self.route("sales" if round_ % 2 else "front_desk"))
            self.asks()
            self.yes()
        self.assertEqual((self.talk.unheard_holds, self.talk.chosen), (0, None))

    def test_a_hand_off_phrase_is_never_held(self):
        self.held(self.route("sales"))
        self.link(event("caller_text", text="an operator please"))
        self.assertEqual((self.talk.chosen, self.talk.reason), (("route", "front_desk"), "handoff_phrase"))

    def test_after_a_hold_the_model_owes_its_question_and_the_stall_deadline_runs(self):
        self.link(event("audio", audio=b"\x00" * 960), event("turn_complete"))
        self.held(self.route("sales"))
        self.assertGreater(self.talk.stall_ms(self.clock.monotonic() + 9), 8000)

    def test_the_hold_and_the_answer_survive_a_renewal(self):
        self.held(self.route("sales"))
        self.asks()
        self.yes()
        self.talk.awaiting_reply = False
        self.talk.next = StubLink(2)
        self.talk.next_ready_at = self.clock.monotonic()
        self.talk.swap()
        self.assertEqual(self.talk.active.sent, [])
        self.assertEqual(self.route("sales"), {"result": "ok"})

    def test_the_result_says_confirmed_and_how_often_a_route_was_held(self):
        self.held(self.route("sales"))
        self.held(self.route("sales"))
        self.asks()
        self.yes()
        self.route("sales")
        text = self.result_text()
        self.assertIn("route_holds = 2", text)
        self.assertIn("confirmed = true", text)


class LocalBargeInTest(Driver):
    """Routing confirmation off (the default plan)."""

    def test_caller_speech_over_queued_audio_stops_it_once(self):
        self.link(event("audio", audio=SECOND * 12), event("turn_complete"))
        self.leg(b"p")
        self.wait(3.0)
        for _ in range(converse.BARGE_LOUD_FRAMES):
            self.leg(LOUD)
        self.assertNotIn(("clear",), self.talk.leg.sent)  # loudness alone stops nothing
        self.link(event("caller_text", text="Sales"))
        self.assertEqual(self.talk.leg.sent[-1], ("clear",))
        self.assertEqual((self.talk.barge_ins, self.talk.barge_ins_local), (1, 1))


if __name__ == "__main__":
    unittest.main()
