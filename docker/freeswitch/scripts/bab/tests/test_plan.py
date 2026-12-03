"""The plan and the envelope: what the engine accepts, what it refuses, what the model is told and
the three actions' declarations (contract B5)."""

import json
import unittest

from bab import live_wire
from bab.plan import PlanRefused, check_details, handoff_route, load_envelope, read_plan
from bab.tests.support import SECRET_NUMBER, envelope, plan_doc


def plan(**changes):
    return read_plan(envelope(plan_doc(**changes)), confirm_default=True)


class RefusalTest(unittest.TestCase):
    def refused(self, code, env):
        with self.assertRaises(PlanRefused) as caught:
            read_plan(env, confirm_default=True)
        self.assertEqual(str(caught.exception), code)

    def test_an_unknown_plan_version_is_refused(self):
        for version in (2, 0, "1", None, True):
            self.refused("unknown_plan_version", envelope(plan_doc(plan_version=version)))

    def test_a_route_kind_the_engine_does_not_know_is_refused(self):
        routes = plan_doc()["routes"] + [{"id": "sip", "label": "SIP", "kind": "sip_uri", "target": "x"}]
        self.refused("unknown_route_kind", envelope(plan_doc(routes=routes)))

    def test_an_unknown_field_type_is_refused(self):
        doc = plan_doc()
        doc["collect"][0]["fields"][0]["type"] = "signature"
        self.refused("unknown_field_type", envelope(doc))

    def test_other_refusals(self):
        cases = {
            "bad_voice": plan_doc(voice="Kore; rm"),
            "bad_language": plan_doc(language="english"),
            "bad_model": plan_doc(model="a b"),
            "bad_temperature": plan_doc(temperature=7),
            "bad_fallback_route": plan_doc(fallback_route="nowhere"),
            "bad_instructions": plan_doc(instructions=""),
            "bad_route_id": plan_doc(routes=[{"id": "on_call", "label": "x", "kind": "number", "target": "1"}]),
            "bad_on_call": plan_doc(on_call={"tiers": [{"route_ids": ["ghost"]}]}),
        }
        for code, doc in cases.items():
            self.refused(code, envelope(doc))
        self.refused("bad_envelope", dict(envelope(), envelope_version=9))
        self.refused("bad_direction", envelope(direction="sideways"))
        self.refused("no_plan", dict(envelope(), plan=None))
        with self.assertRaises(PlanRefused):
            load_envelope(b"not json", confirm_default=True)


class InstructionsTest(unittest.TestCase):
    def test_labels_and_ids_reach_the_model_targets_never(self):
        p = plan()
        text = p.instructions + json.dumps(p.declarations())
        for part in ("Acme", 'route_id "sales": Sales', 'route_id "front_desk": Front desk',
                     'collect_id "message"', "caller_name", "Thanks for calling Acme"):
            self.assertIn(part, text)
        for secret in (SECRET_NUMBER, SECRET_NUMBER[2:], "101"):
            self.assertNotIn(secret, text)

    def test_confirmation_follows_the_plan_then_the_server(self):
        self.assertFalse(plan().confirm_before_routing)
        self.assertNotIn("takes two steps", plan().instructions)
        on = read_plan(envelope(plan_doc(confirm_before_routing=None)), confirm_default=True)
        self.assertTrue(on.confirm_before_routing)
        self.assertIn("takes two steps", on.instructions)
        off = read_plan(envelope(plan_doc(confirm_before_routing=None)), confirm_default=False)
        self.assertFalse(off.confirm_before_routing)

    def test_a_later_segment_says_which_route_failed_and_does_not_greet(self):
        p = read_plan(
            envelope(segment=2, failed_route={"id": "sales", "result": "busy"},
                     recap=[{"speaker": "caller", "text": "Sales please"}, {"speaker": "bot", "text": "Sure."}]),
            confirm_default=True,
        )
        self.assertIn('You sent the caller to "Sales" and that was busy', p.instructions)
        self.assertIn("caller: Sales please", p.instructions)
        self.assertNotIn("Begin the call by saying", p.instructions)
        self.assertIn("back on the line", p.kickoff)

    def test_outbound_carries_the_contact_and_purpose(self):
        doc = plan_doc(direction="outbound", routes=[], fallback_route=None, outbound={"purpose": "Confirm the delivery", "leave_voicemail": False})
        p = read_plan(envelope(doc, direction="outbound", contact={"name": "Dana Lee", "notes": "Parcel 4"}), confirm_default=True)
        for part in ("Dana Lee", "Confirm the delivery", "Parcel 4", "leave no message"):
            self.assertIn(part, p.instructions)
        self.assertNotIn("Begin the call by saying", p.instructions)
        self.assertIn("say why you are calling", p.kickoff)
        names = [d["name"] for d in p.declarations()]
        self.assertEqual(names, [live_wire.SAVE, live_wire.END])

    def test_the_jobs_purpose_and_voicemail_choice_come_from_the_contact(self):
        doc = plan_doc(direction="outbound", routes=[], fallback_route=None,
                       outbound={"purpose": "Plan purpose", "leave_voicemail": False})
        contact = {"name": "Dana Lee", "notes": "Gate code at the back", "purpose": "Job purpose",
                   "leave_voicemail": True}
        p = read_plan(envelope(doc, direction="outbound", contact=contact), confirm_default=True)
        self.assertIn("The purpose of the call: Job purpose", p.instructions)
        self.assertNotIn("Plan purpose", p.instructions)
        self.assertIn("leave one short message", p.instructions)
        contact["leave_voicemail"] = False
        p = read_plan(envelope(doc, direction="outbound", contact=contact), confirm_default=True)
        self.assertIn("leave no message", p.instructions)

    def test_goodbye_segment_declares_only_the_end(self):
        p = read_plan(envelope(segment=3, mode="goodbye"), confirm_default=True)
        self.assertEqual([d["name"] for d in p.declarations()], [live_wire.END])
        self.assertEqual((p.routes, p.collects, p.handoff), ({}, {}, ()))
        self.assertIn('reason "cannot_help"', p.instructions)


class DeclarationTest(unittest.TestCase):
    def test_three_actions_with_enums_from_the_plan(self):
        decls = {d["name"]: d["parameters"]["properties"] for d in plan().declarations()}
        self.assertEqual(sorted(decls), sorted([live_wire.ROUTE, live_wire.SAVE, live_wire.END]))
        self.assertEqual(decls[live_wire.ROUTE]["route_id"]["enum"], ["sales", "front_desk"])
        self.assertEqual(decls[live_wire.SAVE]["collect_id"]["enum"], ["message"])
        self.assertEqual(sorted(decls[live_wire.SAVE]["fields"]["properties"]),
                         ["callback", "caller_name", "email", "topic", "urgent"])
        self.assertEqual(decls[live_wire.END]["reason"]["enum"], list(live_wire.END_REASONS))
        for props in decls.values():
            self.assertEqual(props["caller_mood"]["enum"], ["positive", "neutral", "negative", "frustrated"])

    def test_the_on_call_roster_is_a_route(self):
        p = plan(on_call={"time_zone": "America/New_York", "tiers": [{"label": "Primary", "route_ids": ["sales"], "ring_seconds": 20}], "shifts": []})
        self.assertIn("on_call", p.routes)
        route = [d for d in p.declarations() if d["name"] == live_wire.ROUTE][0]
        self.assertEqual(route["parameters"]["properties"]["route_id"]["enum"], ["sales", "front_desk", "on_call"])

    def test_no_routes_no_route_tool(self):
        p = plan(routes=[], fallback_route=None, collect=[])
        self.assertEqual([d["name"] for d in p.declarations()], [live_wire.END])

    def test_setup_message_shape(self):
        p = plan(temperature=0.4)
        setup = json.loads(live_wire.setup_message(model="m", instructions="x", voice=p.voice, language=p.language,
                                                   declarations=p.declarations(), temperature=p.temperature))["setup"]
        self.assertEqual(setup["generationConfig"]["temperature"], 0.4)
        self.assertEqual(setup["generationConfig"]["speechConfig"]["languageCode"], "en-US")
        self.assertEqual(len(setup["tools"][0]["functionDeclarations"]), 3)


class ActionCheckTest(unittest.TestCase):
    def setUp(self):
        self.p = plan()

    def test_only_declared_collect_ids_and_fields(self):
        self.assertIn("unknown collect_id", check_details(self.p, "orders", {})[1])
        self.assertIn("only these fields", check_details(self.p, "message", {"caller_name": "Dana", "callback": "6175550111", "ssn": "1"})[1])
        self.assertIn("fields must be", check_details(self.p, "message", ["x"])[1])

    def test_required_fields_are_enforced(self):
        saved, problem = check_details(self.p, "message", {"caller_name": "Dana"})
        self.assertIsNone(saved)
        self.assertIn("callback is required", problem)

    def test_typed_values(self):
        saved, problem = check_details(self.p, "message", {
            "caller_name": "  Dana\nLee ", "callback": "(617) 555-0111", "email": "dana@example.org",
            "urgent": True, "topic": "billing"})
        self.assertIsNone(problem)
        self.assertEqual(saved, {"caller_name": "Dana Lee", "callback": "(617) 555-0111",
                                 "email": "dana@example.org", "urgent": "yes", "topic": "Billing"})
        bad = {"caller_name": "Dana", "callback": "call me", "email": "nope", "urgent": "maybe", "topic": "Sales"}
        saved, problem = check_details(self.p, "message", bad)
        self.assertIsNone(saved)
        for word in ("callback is not a valid phone", "email is not a valid email", "urgent is not a valid yes/no",
                     "topic is not a valid choice (one of: Billing, Support)"):
            self.assertIn(word, problem)

    def test_hand_off_phrases_go_to_the_fallback_route(self):
        self.assertEqual(handoff_route(self.p, "Can I get an OPERATOR please"), "front_desk")
        self.assertIsNone(handoff_route(self.p, "operators are busy"))
        self.assertIsNone(handoff_route(plan(fallback_route=None), "operator"))


if __name__ == "__main__":
    unittest.main()
