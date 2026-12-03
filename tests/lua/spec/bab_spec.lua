-- lib/bab.lua — Build-a-Bot's pure decisions: the gates (B1/B5), the plan check,
-- opening hours, the on-call roster, route results, the call's outcome, the
-- helper's result file and the B6 body (docs/BUILD_A_BOT_ENGINE.md).

local helpers = require("helpers")

local function load_lib(name)
    local chunk = assert(loadfile(helpers.scripts_dir .. "lib/" .. name .. ".lua"))
    return chunk()
end

local bab = load_lib("bab")
local json = load_lib("json")

local function number_row(over)
    local r = { did = "+16175550100", bot_id = "12", customer_id = "1", status = "live",
                customer_active = "t", bots_enabled = "t" }
    for k, v in pairs(over or {}) do r[k] = v end
    return r
end

local function bot_row(over)
    local r = { bot_id = "12", customer_id = "1", customer_active = "t", bots_enabled = "t", status = "live",
                published_version = "3", published_plan = '{"plan_version":1}', draft_plan = '{"plan_version":1}',
                draft_ok = "t" }
    for k, v in pairs(over or {}) do
        if v == false then r[k] = nil else r[k] = v end
    end
    return r
end

local function plan(over)
    local p = {
        plan_version = 1, bot_id = 12, version = 3, customer_id = 1, direction = "inbound",
        routes = {
            { id = "sales", label = "Sales", kind = "extension", target = "101", ring_seconds = 25 },
            { id = "front_desk", label = "Front desk", kind = "number", target = "+16175550123", ring_seconds = 500 },
            { id = "oncall_a", label = "A", kind = "number", target = "+16175550124" },
            { id = "oncall_b", label = "B", kind = "extension", target = "102" },
        },
        fallback_route = "front_desk",
        collect = { { id = "message", label = "Message", fields = { { id = "caller_name" }, { id = "callback" } } } },
    }
    for k, v in pairs(over or {}) do p[k] = v end
    return p
end

describe("bab gates (contracts B1 / B5)", function()
    it("needs BAB_ENABLED exactly true, the global and the module", function()
        assert.is_true(bab.engine_on("true", "true", true))
        assert.are.same({ false, "bab_disabled" }, { bab.engine_on(nil, "true", true) })
        assert.are.same({ false, "bab_disabled" }, { bab.engine_on("TRUE", "true", true) })
        assert.are.same({ false, "engine_not_loaded" }, { bab.engine_on("true", nil, true) })
        assert.are.same({ false, "audio_module_missing" }, { bab.engine_on("true", "true", false) })
    end)

    it("an inbound bot number is refused for every gate", function()
        assert.is_true(bab.decide_inbound(number_row(), bot_row(), true).allow)
        local cases = {
            { number_row(), bot_row(), false, "engine_off" },
            { number_row({ status = "paused" }), bot_row(), true, "bot_not_live" },
            { number_row({ customer_active = "f" }), bot_row(), true, "customer_not_active" },
            { number_row({ bots_enabled = "f" }), bot_row(), true, "bots_not_enabled" },
            { number_row(), bot_row({ published_plan = false }), true, "no_published_plan" },
            { number_row(), bot_row({ published_version = false }), true, "no_published_plan" },
            { number_row(), bot_row({ status = "paused" }), true, "bot_not_live" },
            { number_row(), bot_row({ customer_id = "2" }), true, "bot_mismatch" },
            { number_row(), nil, true, "no_bot" },
        }
        for _, c in ipairs(cases) do
            local d = bab.decide_inbound(c[1], c[2], c[3])
            assert.is_false(d.allow)
            assert.are.equal(c[4], d.reason)
        end
    end)

    it("a test runs the draft only for the bot's own customer", function()
        local ok = bab.decide_test("1", bot_row({ status = "draft", published_plan = false }), true)
        assert.is_true(ok.allow)
        assert.are.equal(0, ok.version)
        assert.are.equal("other_customer", bab.decide_test("2", bot_row(), true).reason)
        assert.are.equal("no_customer_id", bab.decide_test(nil, bot_row(), true).reason)
        assert.are.equal("draft_not_valid", bab.decide_test("1", bot_row({ draft_ok = "f" }), true).reason)
        assert.are.equal("bots_not_enabled", bab.decide_test("1", bot_row({ bots_enabled = "f" }), true).reason)
        assert.are.equal("engine_off", bab.decide_test("1", bot_row(), false).reason)
    end)

    it("an outbound call needs a queued row of a live bot", function()
        local row = { id = "5", bot_id = "12", customer_id = "1", status = "calling" }
        assert.is_true(bab.decide_outbound(row, bot_row(), true).allow)
        assert.are.equal("bot_not_live", bab.decide_outbound(row, bot_row({ status = "paused" }), true).reason)
        for _, status in ipairs({ "queued", "done", "cancelled", "no_answer" }) do
            row.status = status   -- only a row the API claimed (calling) is ever dialled
            assert.are.equal("not_calling", bab.decide_outbound(row, bot_row(), true).reason)
        end
        row.status = "calling"
        assert.are.equal("bot_mismatch", bab.decide_outbound(row, bot_row({ bot_id = "13" }), true).reason)
    end)
end)

describe("bab plan check (contract B5)", function()
    it("accepts the contract's plan and clamps ring times", function()
        local info = assert(bab.check_plan(plan(), { bot_id = "12", customer_id = 1 }))
        assert.are.same({ "sales", "front_desk", "oncall_a", "oncall_b" }, info.order)
        assert.are.equal(120, info.routes.front_desk.ring_seconds)
        assert.are.equal(25, info.routes.oncall_a.ring_seconds)
        assert.are.equal("front_desk", info.fallback)
        assert.is_true(info.collect.message.caller_name)
    end)

    it("refuses what it does not know, never guesses", function()
        local function refused(p, why, expect)
            local info, reason = bab.check_plan(p, expect)
            assert.is_nil(info)
            assert.are.equal(why, reason)
        end
        refused(plan({ plan_version = 2 }), "unknown_plan_version")
        local routes = plan().routes
        routes[#routes + 1] = { id = "x", label = "X", kind = "sip_uri", target = "sip:a@b" }
        refused(plan({ routes = routes }), "unknown_route_kind")
        refused(plan({ fallback_route = "nowhere" }), "bad_fallback_route")
        refused(plan({ open_route = "nowhere" }), "bad_open_route")
        refused(plan({ routes = { { id = "on_call", kind = "number" } } , fallback_route = false }), "bad_route_id")
        refused(plan({ on_call = { tiers = { { route_ids = { "ghost" } } } } }), "bad_on_call")
        refused(plan({ hours = { time_zone = "../../etc/passwd", weekly = {} } }), "bad_hours")
        refused(plan(), "bot_mismatch", { bot_id = 99 })
        refused(plan(), "customer_mismatch", { customer_id = 2 })
    end)
end)

describe("bab opening hours and on-call roster", function()
    local hours = {
        time_zone = "America/New_York",
        weekly = { { day = 1, open = "09:00", close = "17:00" }, { day = 5, open = "22:00", close = "02:00" } },
        holidays = { "2026-12-25" },
    }
    local function lt(date, day, hhmm)
        return bab.parse_local_time(date .. " " .. day .. " " .. hhmm)
    end

    it("parses the clock line and refuses anything else", function()
        assert.are.same({ date = "2026-12-03", day = 4, minute = 15 * 60 + 4 }, bab.parse_local_time("2026-12-03 4 15:04\n"))
        assert.is_nil(bab.parse_local_time("2026-12-03 8 15:04"))
        assert.is_nil(bab.parse_local_time(nil))
        assert.is_true(bab.valid_zone("America/New_York"))
        assert.is_true(bab.valid_zone("UTC"))
        assert.is_false(bab.valid_zone("../etc/passwd"))
        assert.is_false(bab.valid_zone("America/New York"))
        assert.is_false(bab.valid_zone("/etc/localtime"))
    end)

    it("open, closed, overnight and holidays", function()
        assert.is_true(bab.in_hours(hours, lt("2026-12-07", 1, "09:00")))
        assert.is_false(bab.in_hours(hours, lt("2026-12-07", 1, "17:00")))
        assert.is_false(bab.in_hours(hours, lt("2026-12-08", 2, "10:00")))
        assert.is_true(bab.in_hours(hours, lt("2026-12-11", 5, "23:30")))
        assert.is_true(bab.in_hours(hours, lt("2026-12-12", 6, "01:59")))   -- Friday night, after midnight
        assert.is_false(bab.in_hours(hours, lt("2026-12-12", 6, "02:00")))
        assert.is_false(bab.in_hours(hours, lt("2026-12-25", 5, "23:00")))  -- a holiday
        assert.is_nil(bab.in_hours(hours, nil))                              -- no clock: the bot answers
    end)

    it("the on-call shift decides the tiers, else the roster's order", function()
        local oc = {
            time_zone = "America/Chicago",
            tiers = { { label = "Primary", route_ids = { "oncall_a" }, ring_seconds = 20 },
                      { label = "Backup", route_ids = { "oncall_b" } } },
            shifts = { { days = { 1, 2, 3, 4, 5 }, start = "17:00", ["end"] = "08:00",
                         tier_route_ids = { { "oncall_b" }, { "oncall_a", "oncall_b" } } } },
        }
        local night = bab.on_call_tiers(oc, lt("2026-12-08", 2, "03:00"))  -- Tuesday 03:00 = Monday's shift
        assert.are.same({ "oncall_b" }, night[1].route_ids)
        assert.are.equal(20, night[1].ring_seconds)
        assert.are.same({ "oncall_a", "oncall_b" }, night[2].route_ids)
        assert.are.equal(25, night[2].ring_seconds)
        local day = bab.on_call_tiers(oc, lt("2026-12-08", 2, "12:00"))
        assert.are.same({ "oncall_a" }, day[1].route_ids)
        local weekend = bab.on_call_tiers(oc, lt("2026-12-13", 7, "03:00"))  -- Sunday 03:00: Saturday has no shift
        assert.are.same({ "oncall_a" }, weekend[1].route_ids)
        local unknown = bab.on_call_tiers(oc, nil)
        assert.are.equal(2, #unknown)
    end)
end)

describe("bab results and outcomes (contract B6)", function()
    it("maps bridge dispositions", function()
        assert.are.equal("answered", bab.route_result("SUCCESS"))
        assert.are.equal("busy", bab.route_result("USER_BUSY"))
        assert.are.equal("no_answer", bab.route_result("NO_ANSWER"))
        assert.are.equal("no_answer", bab.route_result("ALLOTTED_TIMEOUT"))
        assert.are.equal("failed", bab.route_result("NORMAL_TEMPORARY_FAILURE"))
        assert.are.equal("failed", bab.route_result(nil))
        assert.are.equal("no_answer", bab.combine_results({ "busy", "no_answer", "failed" }))
        assert.are.equal("failed", bab.combine_results({}))
    end)

    it("decides the outcome", function()
        local c = function(t) t.collection_order = t.collection_order or {} return bab.outcome(t) end
        assert.are.equal("routed", c({ route_result = "answered" }))
        assert.are.equal("fallback", c({ route_result = "answered", fallback_used = true }))
        assert.are.equal("do_not_call", c({ end_reason = "do_not_call", collection_order = { "x" } }))
        assert.are.equal("voicemail", c({ end_reason = "voicemail_reached" }))
        assert.are.equal("collected", c({ end_reason = "done", collection_order = { "message" } }))
        assert.are.equal("completed", c({ end_reason = "done" }))
        assert.are.equal("failed", c({ error = "not_ready" }))
        assert.are.equal("no_answer", c({ route_result = "no_answer" }))
        assert.are.equal("busy", c({ outbound_failure = "busy" }))
        assert.are.equal("caller_hangup", c({}))
        assert.are.equal("completed", c({ error = "caller_silent" }))
    end)

    it("reads the helper's result as data only", function()
        assert.are.same({ result = "end" }, bab.read_result('return {result = "end"}'))
        assert.is_nil(bab.read_result('return os.exit(1)'))
        assert.is_nil(bab.read_result('os.remove("/x") return {}'))
        assert.is_nil(bab.read_result("not lua"))
        assert.is_nil(bab.read_result(nil))
    end)

    it("decides a segment from the helper's result, checking the route again", function()
        local info = assert(bab.check_plan(plan()))
        local function seg(r, extra)
            local args = { ready = true, result = r, info = info }
            for k, v in pairs(extra or {}) do args[k] = v end
            return bab.segment_decision(args)
        end
        assert.are.same({ kind = "route", route = "sales" }, seg({ result = "route", route = "sales" }))
        assert.are.equal("invalid_route", seg({ result = "route", route = "+16175550123" }).reason)
        assert.are.equal("invalid_route", seg({ result = "route", route = "on_call" }).reason)
        assert.are.same({ kind = "end", reason = "done" }, seg({ result = "end", end_reason = "done" }))
        assert.are.equal("failed", seg({ result = "end", end_reason = "bored" }).kind)
        assert.are.same({ kind = "failed", reason = "provider_closed_1006" }, seg({ result = "error", reason = "provider_closed_1006" }))
        assert.are.same({ kind = "failed", reason = "x_y_z" }, seg({ result = "error", reason = "x y;z" }))
        assert.are.same({ kind = "hangup" }, seg(nil, { ready = false }))
        local zero = seg(nil, { dtmf_zero = true })
        assert.are.same({ "route", "front_desk", true }, { zero.kind, zero.route, zero.fallback })
        assert.are.equal("not_ready", seg(nil, { why = "not_ready" }).reason)
        assert.are.equal("silent", seg(nil, { silent = true }).kind)
        local handoff = seg({ result = "route", route = "front_desk", reason = "handoff_phrase" })
        assert.is_true(handoff.fallback)
    end)

    it("merges only declared collections, strings and known moods", function()
        local info = assert(bab.check_plan(plan()))
        local call = { started_ms = 1000 }
        bab.merge_result(call, {
            mood = "frustrated", model = "gemini-live-2.5-flash-native-audio",
            turns = { { ms = 1500, speaker = "bot", text = "Hi" }, { ms = 900, speaker = "caller", text = "Yo" },
                      { ms = 2000, speaker = "system", text = "x" } },
            collections = { { collect_id = "message", fields = { caller_name = "Dana", ssn = "1", callback = 5 } },
                            { collect_id = "ghost", fields = { a = "b" } } },
        }, info)
        assert.are.same({ { at_ms = 500, speaker = "bot", text = "Hi" }, { at_ms = 0, speaker = "caller", text = "Yo" } }, call.transcript)
        assert.are.same({ message = { caller_name = "Dana" } }, call.collections)
        assert.are.same({ "message" }, call.collection_order)
        assert.are.equal("frustrated", call.mood)
        bab.merge_result(call, { mood = "furious", model = "x y" }, info)
        assert.are.equal("frustrated", call.mood)
        assert.are.equal("gemini-live-2.5-flash-native-audio", call.model)
    end)
end)

describe("bab JSON (envelope and B6 body)", function()
    it("encodes escapes, arrays, nulls and raw JSON", function()
        assert.are.equal('{"a":[],"b":null,"c":"q\\"\\\\\\n\\u0001é","d":[1,2.5],"e":true}',
            bab.json_encode({ a = bab.array({}), b = bab.NULL, c = 'q"\\\n\1é', d = { 1, 2.5 }, e = true }))
        assert.are.equal('{"plan":{"x":1}}', bab.json_encode({ plan = bab.raw('{"x":1}') }))
    end)

    it("the envelope carries the raw plan and a bounded recap", function()
        local turns = {}
        for i = 1, 30 do turns[i] = { speaker = (i % 2 == 0) and "bot" or "caller", text = "t" .. i } end
        local text = bab.envelope_json({
            conversation_id = "15286521-27ee-4aca-9b28-c45b049decf9", segment = 2, direction = "inbound",
            failed_route = { id = "sales", result = "busy" }, transcript = turns,
            plan_text = '{"plan_version":1,"bot_id":12}',
        })
        local env = assert(json.decode(text))
        assert.are.equal(1, env.envelope_version)
        assert.are.equal(12, env.plan.bot_id)
        assert.are.equal("busy", env.failed_route.result)
        assert.are.equal(20, #env.recap)
        assert.are.equal("t30", env.recap[20].text)
        assert.is_false(env.test)
        assert.is_nil(env.contact)
    end)

    it("the B6 body has every contract field", function()
        local call = {
            call_uuid = "abc", bot_id = 12, bot_version = 3, customer_id = 1, direction = "inbound", test = false,
            caller = "+16175550111", called = "+16175550100", started_ms = 1764774245000, ended_ms = 1764774328000,
            talk_ms = 83000, segments = 1, routed_to = "sales", route_result = "answered", mood = "neutral",
            collections = { message = { caller_name = "Dana" } }, collection_order = { "message" },
            transcript = bab.array({ { at_ms = 1200, speaker = "caller", text = "Hi" } }), model = "m",
        }
        local body = assert(json.decode(bab.json_encode(bab.result_body(call))))
        assert.are.equal("routed", body.outcome)
        assert.are.equal(83, body.talk_seconds)
        assert.are.equal("2025-12-03T15:04:05Z", body.started_at)
        assert.are.equal("Dana", body.collections[1].fields.caller_name)
        assert.are.equal(1200, body.transcript[1].at_ms)
        local raw = bab.json_encode(bab.result_body(call))
        for _, key in ipairs({ "call_uuid", "bot_id", "bot_version", "customer_id", "direction", "test",
                               "outbound_call_id", "caller", "called", "started_at", "ended_at", "talk_seconds",
                               "segments", "outcome", "routed_to", "route_result", "caller_mood", "collections",
                               "transcript", "model", "error" }) do
            assert.is_true(raw:find('"' .. key .. '":', 1, true) ~= nil, key)
        end
        assert.is_true(raw:find('"outbound_call_id":null', 1, true) ~= nil)
    end)
end)
