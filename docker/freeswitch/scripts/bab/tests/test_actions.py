"""The engine in charge of the three actions (contract B5), driven directly with a stand-in audio
leg and link, as the reference's test_converse.py does."""

import unittest

from bab import converse, live_wire
from bab.tests.support import SECRET_NUMBER, Driver, event


class RouteTest(Driver):
    def test_a_listed_route_is_chosen_with_its_mood(self):
        self.assertEqual(self.route("sales", "frustrated"), {"result": "ok"})
        self.assertEqual((self.talk.result, self.talk.chosen, self.talk.mood), ("route", ("route", "sales"), "frustrated"))
        self.assertFalse(self.talk.done)  # its last sentence may still play

    def test_routes_outside_the_plan_are_refused_then_it_is_an_engine_failure(self):
        for route in ("billing", SECRET_NUMBER, "101", None, 1, ["sales"], "on_call"):
            self.setUp()
            self.assertIn("error", self.route(route), route)
            self.assertIsNone(self.talk.chosen)
            self.assertIn("error", self.route("../sales"))
            self.assertEqual((self.talk.result, self.talk.reason), ("error", "invalid_route"))

    def test_nothing_is_acted_on_after_the_decision(self):
        self.route("sales")
        self.assertIsNone(self.route("front_desk"))
        self.assertIsNone(self.call(live_wire.END, reason="done", caller_mood="neutral"))
        self.assertEqual(self.talk.chosen, ("route", "sales"))

    def test_an_unknown_tool_is_refused(self):
        self.assertIn("error", self.call("dial_number", number=SECRET_NUMBER))
        self.assertIsNone(self.talk.chosen)

    def test_a_hand_off_phrase_routes_to_the_fallback_at_once(self):
        self.link(event("audio", audio=b"\x00" * 960))
        self.link(event("caller_text", text="I want a "), event("caller_text", text="representative now"))
        self.assertEqual((self.talk.chosen, self.talk.reason, self.talk.done), (("route", "front_desk"), "handoff_phrase", True))
        self.assertEqual(self.talk.leg.sent[-1], ("clear",))

    def test_a_bad_mood_is_not_recorded(self):
        self.route("sales", "furious")
        self.assertIsNone(self.talk.mood)


class DetailsTest(Driver):
    def test_saved_details_are_kept_and_a_second_save_replaces_the_first(self):
        fields = {"caller_name": "Dana", "callback": "6175550111"}
        self.assertEqual(self.call(live_wire.SAVE, collect_id="message", fields=fields, caller_mood="positive"), {"result": "saved"})
        self.assertIsNone(self.talk.chosen)  # the conversation goes on
        self.assertTrue(self.talk.awaiting_reply)  # the model owes the caller a reply
        fields["caller_name"] = "Dana Lee"
        self.call(live_wire.SAVE, collect_id="message", fields=fields, caller_mood="positive")
        self.assertEqual(self.talk.collections, {"message": {"caller_name": "Dana Lee", "callback": "6175550111"}})

    def test_refused_details_are_not_kept(self):
        answer = self.call(live_wire.SAVE, collect_id="message", fields={"caller_name": "Dana"}, caller_mood="neutral")
        self.assertIn("callback is required", answer["error"])
        self.assertEqual(self.talk.collections, {})

    def test_a_model_that_keeps_saving_wrong_details_is_stopped(self):
        for _ in range(converse.INVALID_DETAILS_LIMIT):
            self.call(live_wire.SAVE, collect_id="nope", fields={}, caller_mood="neutral")
        self.assertEqual((self.talk.result, self.talk.reason), ("error", "invalid_details"))


class EndTest(Driver):
    def test_the_end_with_a_listed_reason(self):
        self.assertEqual(self.call(live_wire.END, reason="do_not_call", caller_mood="negative"), {"result": "ok"})
        self.assertEqual((self.talk.result, self.talk.chosen), ("end", ("end", "do_not_call")))

    def test_an_unknown_reason_is_refused_then_the_call_ends(self):
        self.assertIn("error", self.call(live_wire.END, reason="bored", caller_mood="neutral"))
        self.assertIsNone(self.talk.chosen)
        self.call(live_wire.END, reason="bored", caller_mood="neutral")
        self.assertEqual((self.talk.chosen, self.talk.reason), (("end", "done"), "invalid_end_reason"))


class GoodbyeTest(Driver):
    ENVELOPE = {"segment": 4, "mode": "goodbye"}

    def test_only_the_end_is_available(self):
        self.assertIn("error", self.route("sales"))
        self.assertIn("error", self.call(live_wire.SAVE, collect_id="message", fields={}, caller_mood="neutral"))
        self.assertEqual(self.call(live_wire.END, reason="cannot_help", caller_mood="neutral"), {"result": "ok"})


class ConversationTest(Driver):
    def test_connecting_the_leg_sends_the_kickoff(self):
        self.assertEqual(self.talk.state, "talking")
        self.assertIn("Greet them", self.talk.active.sent[0]["clientContent"]["turns"][0]["parts"][0]["text"])

    def test_audio_goes_to_the_leg_and_an_interruption_clears_it(self):
        self.link(event("audio", audio=b"\x00" * 9600))
        self.assertEqual(self.talk.leg.sent, [("audio", 9600)])
        self.leg(b"p")
        self.link(event("ai_text", text="Thanks for"), event("interrupted"))
        self.assertEqual(self.talk.leg.sent[-1], ("clear",))
        self.assertEqual(self.talk.turns[0], {**self.talk.turns[0], "speaker": "bot", "text": "Thanks for"})

    def test_caller_audio_is_batched_to_the_service_and_stops_once_chosen(self):
        for _ in range(4):
            self.leg(b"a" + b"\x01\x00" * 320)
        self.assertEqual(len([m for m in self.talk.active.sent if "realtimeInput" in m]), 2)
        self.route("sales")
        self.leg(b"a" + b"\x01\x00" * 320)
        self.leg(b"a" + b"\x01\x00" * 320)
        self.assertEqual(len([m for m in self.talk.active.sent if "realtimeInput" in m]), 2)

    def test_stall_is_reported_only_when_the_service_owes_audio(self):
        now = self.clock.monotonic()
        self.talk.awaiting_reply = False
        self.assertEqual(self.talk.stall_ms(now + 5), 0)
        self.link(event("caller_text", text="hello?"))
        self.assertGreater(self.talk.stall_ms(now + 5), 4000)

    def test_the_result_file_is_a_lua_table_with_collections_and_transcript(self):
        self.link(event("caller_text", text='He said "hi" \\ ]] -- os.exit()'), event("turn_complete"))
        self.call(live_wire.SAVE, collect_id="message", fields={"caller_name": "Zoë", "callback": "6175550111"}, caller_mood="positive")
        self.call(live_wire.END, reason="done", caller_mood="positive")
        self.link(event("usage", usage={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}))
        text = self.result_text()
        self.assertTrue(text.startswith('return {result = "end", route = nil, end_reason = "done", mood = "positive"'))
        self.assertIn('collections = {{collect_id = "message", fields = {caller_name = "Zo\\195\\171"', text)
        self.assertIn('text = "He said \\"hi\\" \\\\ ]] -- os.exit()"', text)
        self.assertIn("total_tokens = 5", text)
        self.assertTrue(text.isascii())


if __name__ == "__main__":
    unittest.main()
