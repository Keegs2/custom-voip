-- Engine changes for Programmable Voice flows (docs/PV_FLOWS_CONTRACT.md, F5):
--   1. <Dial ringAll="true">
--   2. the same-origin rule for the platform API base
--   3. the two follow-on document limits
--   4. the message spoken when a follow-on document cannot be fetched
-- and the instruction attributes the flow documents rely on (F4).
-- Driven through the real entry scripts by pv_harness.lua, like
-- pv_engine_spec.lua.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local H = require("pv_harness")

local contains = helpers.contains
local LIB = helpers.scripts_dir .. "lib/"

local SAY = "<Response><Say>Hello</Say></Response>"
local SORRY = "tts_commandline|slt|We're sorry, this call can't be completed right now."
local BASE = "http://127.0.0.1:8088"
local FLOW = BASE .. "/v2/flow-doc/FL0123456789abcdef0123456789abcdef"
local SECRET = "ingest-secret-for-tests-0123456789abcdef"

local function count(text, needle)
    return select(2, text:gsub(needle, ""))
end

local function refusals(run, code)
    local out = {}
    for _, e in ipairs(H.events_of(run, "refused")) do
        if e.detail.code == code then out[#out + 1] = e end
    end
    return out
end

local function dial(numbers, attrs, tail)
    local kids = {}
    for i, n in ipairs(numbers) do kids[i] = "<Number>" .. n .. "</Number>" end
    return string.format('<Response><Dial ringAll="true"%s>%s</Dial>%s</Response>',
        attrs and (" " .. attrs) or "", table.concat(kids), tail or "")
end

-- The legs of a ring-all bridge string: { { uuid=, sid=, vars=, endpoint= }, ... }
local function legs_of(bridge)
    local out = {}
    for vars, endpoint in bridge:gmatch("%[([^%]]*)%]([^,%[]+)") do
        local uuid = vars:match("origination_uuid=([%x%-]+)")
        out[#out + 1] = { uuid = uuid, sid = "CA" .. uuid:gsub("-", ""), vars = vars, endpoint = endpoint }
    end
    return out
end

-- ===========================================================================
-- F5.1  <Dial ringAll="true">
-- ===========================================================================
describe("<Dial ringAll>", function()
    local TWO = dial({ "+12125550142", "+12125550143" }, 'action="/after"')

    it("rings every number in ONE bridge; each leg keeps its own UUID, SID, slot, balance bound and CDR", function()
        local run = H.run({ responses = { TWO, SAY }, bridge = { { disposition = "SUCCESS", winner = 2 } },
            db = { pv_call_seconds = function(_, dest) return dest == "+12125550143" and 90 or 3600 end } })
        assert.are.equal(1, #run.rec.bridges)
        local b = run.rec.bridges[1]
        assert.are.equal(1, count(b, "{"))
        assert.are.equal(1, count(b, "}"))
        local shared = b:match("^{(.-)}")
        for _, part in ipairs({
            "call_timeout=30", "ignore_early_media=true", "product_type=api", "customer_id=7", "pv_customer_id=7",
            "pv_parent_call_sid=" .. H.CALL_SID, "pv_parent_uuid=" .. H.UUID, "pv_direction=outbound-dial",
            "force_process_cdr=true", "execute_on_originate='limit hash pv pv_7 -1'",
            "execute_on_ring='lua pv_leg.lua ringing'", "execute_on_answer_2='lua pv_leg.lua answered'",
            "origination_caller_id_number=6175550100", "sip_h_X-Carrier=primary", "sip_enable_soa=false",
        }) do
            assert.is_true(contains(shared, part))
        end
        -- Nothing that belongs to one leg is shared.
        assert.is_false(contains(shared, "origination_uuid"))
        assert.is_false(contains(shared, "pv_call_sid="))
        assert.is_false(contains(shared, "sched_hangup"))

        local legs = legs_of(b)
        assert.are.equal(2, #legs)
        assert.are.equal("sofia/external/2125550142@10.0.0.1:5060", legs[1].endpoint)
        assert.are.equal("sofia/external/2125550143@10.0.0.1:5060", legs[2].endpoint)
        assert.is_true(legs[1].uuid ~= legs[2].uuid)
        assert.is_true(contains(legs[1].vars, "pv_call_sid=" .. legs[1].sid))
        assert.is_true(contains(legs[2].vars, "pv_call_sid=" .. legs[2].sid))
        assert.is_true(contains(legs[1].vars, "execute_on_answer_1='sched_hangup +3600 ALLOTTED_TIMEOUT'"))
        assert.is_true(contains(legs[2].vars, "execute_on_answer_1='sched_hangup +90 ALLOTTED_TIMEOUT'"))

        -- Events: both legs start, both legs end; the loser was never answered.
        local init = H.events_of(run, "call.initiated")
        assert.are.equal(legs[1].sid, init[2].call_sid)
        assert.are.equal("+12125550142", init[2].detail.to)
        assert.are.equal(legs[2].sid, init[3].call_sid)
        assert.are.equal(H.CALL_SID, init[3].detail.parent_call_sid)
        local done = H.events_of(run, "call.completed")
        assert.are.equal(3, #done)
        assert.are.equal(legs[1].sid, done[1].call_sid)
        assert.are.equal("canceled", done[1].detail.status)
        assert.are.equal("LOSE_RACE", done[1].detail.hangup_cause)
        assert.are.equal(0, done[1].detail.billsec)
        assert.are.equal(legs[2].sid, done[2].call_sid)
        assert.are.equal("completed", done[2].detail.status)
        assert.is_true(done[2].detail.billsec > 0)
        assert.are.equal(H.CALL_SID, done[3].call_sid)

        -- The action gets the leg that answered.
        local body = run.requests[2].body
        assert.is_true(contains(body, "DialCallStatus=completed"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[2].sid))
        assert.is_true(contains(body, "DialCallDuration=" .. done[2].detail.billsec))
        assert.are.equal("true", H.events_of(run, "verb")[1].detail.attrs.ringAll)
    end)

    it("the caller hears ringback, and the bridge is recorded once on the caller's leg", function()
        local run = H.run({ responses = { dial({ "2125550142", "2125550143" }, 'record="true" action="/after"'), SAY } })
        assert.are.equal("%(2000,4000,440,480)", run.rec.set_map.ringback)
        assert.are.equal("false", run.rec.set_map.hangup_after_bridge)
        assert.are.equal(1, #H.executes_of(run, "record_session"))
        assert.are.equal(1, #H.executes_of(run, "stop_record_session"))
        assert.are.equal(1, #H.events_of(run, "recording"))
        assert.is_true(contains(run.requests[2].body, "RecordingSid="))
    end)

    it("checks every target before anything rings; a refused target is left out", function()
        local run = H.run({ responses = { dial({ "911", "19005550100", "2125550142", "+442071234567",
                                                 "2125550144", "2125550143" }) },
            db = { pv_call_seconds = function(_, dest) return dest == "+12125550144" and 0 or 3600 end } })
        assert.are.equal(1, #run.rec.bridges)
        local legs = legs_of(run.rec.bridges[1])
        assert.are.equal(2, #legs)
        assert.are.equal("sofia/external/2125550142@10.0.0.1:5060", legs[1].endpoint)
        assert.are.equal("sofia/external/2125550143@10.0.0.1:5060", legs[2].endpoint)
        assert.are.equal(1, #refusals(run, "emergency_not_supported"))
        assert.are.equal(2, #refusals(run, "destination_not_allowed"))
        assert.are.equal(1, #refusals(run, "insufficient_balance"))
        -- Every refusal came before the bridge.
        local first_bridge
        for i, e in ipairs(run.events) do
            if e.type == "call.initiated" and e.detail.direction == "outbound-dial" then first_bridge = i break end
        end
        for i, e in ipairs(run.events) do
            if e.type == "refused" then assert.is_true(i < first_bridge) end
        end
    end)

    it("emergency and service numbers never ring, alone or among others", function()
        local run = H.run({ number = { international_enabled = true },
            responses = { dial({ "911", "+1911", "933", "988", "411", "+911" }, 'action="/after"'), SAY } })
        assert.are.equal(0, #run.rec.bridges)
        assert.are.equal(6, #refusals(run, "emergency_not_supported"))
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=failed"))
        assert.is_false(contains(run.requests[2].body, "DialCallSid"))
        local mixed = H.run({ responses = { dial({ "911", "2125550142", "2125550143" }) } })
        assert.is_false(contains(mixed.rec.bridges[1], "911@"))
        assert.are.equal(2, #legs_of(mixed.rec.bridges[1]))
    end)

    it("when no target is left the dial fails as today: nothing rings, the action gets `failed`", function()
        local run = H.run({ db = { pv_unavailable = { pv_max_call_seconds = true } },
            responses = { dial({ "2125550142", "2125550143" }, 'action="/after"'), SAY } })
        assert.are.equal(0, #run.rec.bridges)
        assert.are.equal(2, #refusals(run, "limits_unavailable"))
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=failed"))
        assert.are.same({ "tts_commandline|slt|Hello" }, H.executes_of(run, "speak"))
    end)

    it("a target that is not a plain number cannot add a leg or a variable", function()
        local run = H.run({ responses = { dial({
            "2125550142,sofia/external/19005550100@10.0.0.1", "2125550143|loopback/9196/default",
            "${destination_number}", "[leg_timeout=1]2125550144", "2125550145]sofia/external/1@x,[a=b",
            "2125550142", "2125550143" }) } })
        local b = run.rec.bridges[1]
        assert.are.equal(2, count(b, "sofia/external/"))
        assert.are.equal(2, count(b, "%["))
        assert.is_false(contains(b, "|"))
        assert.is_false(contains(b, "$"))
        assert.are.equal(5, #refusals(run, "destination_not_allowed"))
    end)

    it("needs a free slot for every leg that rings; targets beyond the free slots are left out", function()
        local THREE = dial({ "2125550142", "2125550143", "2125550144" })
        -- Limit 5, 1 in use (this call): all three ring.
        local room = H.run({ responses = { THREE } })
        assert.are.equal(3, #legs_of(room.rec.bridges[1]))
        assert.are.equal(0, #H.events_of(room, "refused"))
        -- 3 in use: two free slots, the third number is refused.
        local two = H.run({ limit_usage = 3, responses = { THREE } })
        local legs = legs_of(two.rec.bridges[1])
        assert.are.equal(2, #legs)
        assert.are.equal("sofia/external/2125550143@10.0.0.1:5060", legs[2].endpoint)
        assert.are.equal(1, #refusals(two, "concurrency_limit"))
        -- 4 in use: one free slot: an ordinary single leg.
        local single = H.run({ limit_usage = 4, responses = { THREE } })
        assert.are.equal(1, #single.rec.bridges)
        assert.are.equal(0, count(single.rec.bridges[1], "%["))
        assert.matches("}sofia/external/2125550142@10%.0%.0%.1:5060$", single.rec.bridges[1])
        assert.are.equal(2, #refusals(single, "concurrency_limit"))
        -- At the limit: nothing rings.
        local full = H.run({ limit_usage = 5, responses = { THREE } })
        assert.are.equal(0, #full.rec.bridges)
        assert.are.equal(3, #refusals(full, "concurrency_limit"))
    end)

    it("fails closed when the concurrent-call counter does not answer", function()
        local asked = 0
        local run = H.run({ responses = { TWO, SAY }, api = function(line)
            if line:match("^limit_usage") then
                asked = asked + 1
                if asked > 1 then return "" end
            end
        end })
        assert.are.equal(0, #run.rec.bridges)
        assert.are.equal(1, #refusals(run, "limits_unavailable"))
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=failed"))
    end)

    it("at most 10 numbers: more is a limit refusal, nothing is looked up and nothing rings", function()
        local numbers = {}
        for i = 1, 11 do numbers[i] = string.format("21255501%02d", i) end
        local run = H.run({ number = { max_concurrent_calls = 50 },
            responses = { dial(numbers, 'action="/after"'), SAY } })
        assert.are.equal(0, #run.rec.bridges)
        local refused = H.events_of(run, "refused")
        assert.are.equal(1, #refused)
        assert.are.equal("limit", refused[1].detail.what)
        assert.are.equal("too_many_targets", refused[1].detail.code)
        assert.is_nil(run.db.last_call_seconds)
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=failed"))
        assert.is_nil(run.rec.hangups[2])
        -- Without an action the document goes on, as after any failed dial.
        local on = H.run({ number = { max_concurrent_calls = 50 },
            responses = { dial(numbers, nil, "<Say>Still here</Say>") } })
        assert.are.same({ "tts_commandline|slt|Still here" }, H.executes_of(on, "speak"))
        -- Exactly 10 ring.
        numbers[11] = nil
        local ten = H.run({ number = { max_concurrent_calls = 50 }, responses = { dial(numbers) } })
        assert.are.equal(10, #legs_of(ten.rec.bridges[1]))
        local seen = {}
        for _, leg in ipairs(legs_of(ten.rec.bridges[1])) do
            assert.is_nil(seen[leg.uuid])
            seen[leg.uuid] = true
        end
    end)

    it("the same number twice rings once", function()
        local run = H.run({ responses = { dial({ "2125550142", "+1 (212) 555-0142", "2125550143" }) } })
        assert.are.equal(2, #legs_of(run.rec.bridges[1]))
        local one_left = H.run({ responses = { dial({ "2125550142", "12125550142" }) } })
        assert.are.equal(1, #one_left.rec.bridges)
        assert.are.equal(0, count(one_left.rec.bridges[1], "%["))
    end)

    it("only numbers take part: with any other kind of target they ring one after another", function()
        local doc = '<Response><Dial ringAll="true"><Number>2125550142</Number><Client>alice</Client></Dial></Response>'
        local run = H.run({ responses = { doc }, bridge = { { disposition = "USER_BUSY" }, { disposition = "SUCCESS" } } })
        assert.are.equal(2, #run.rec.bridges)
        assert.matches("}sofia/external/2125550142@10%.0%.0%.1:5060$", run.rec.bridges[1])
        assert.matches("}verto%.rtc/alice@customer_7%.voiceplatform%.local$", run.rec.bridges[2])
        for _, b in ipairs(run.rec.bridges) do
            assert.are.equal(0, count(b, "%["))
            assert.is_true(contains(b, "ignore_early_media=false"))
        end
    end)

    it("without the attribute (or with ringAll=\"false\") nothing changes", function()
        for _, attr in ipairs({ "", ' ringAll="false"', ' ringAll="yes"', ' ringall="true"' }) do
            local run = H.run({ responses = { "<Response><Dial" .. attr
                .. "><Number>2125550142</Number><Number>2125550143</Number></Dial></Response>" },
                bridge = { { disposition = "USER_BUSY" }, { disposition = "SUCCESS" } } })
            assert.are.equal(2, #run.rec.bridges)
            for _, b in ipairs(run.rec.bridges) do
                assert.are.equal(0, count(b, "%["))
                assert.are.equal(1, count(b, "sofia/external/"))
                assert.is_true(contains(b, "ignore_early_media=false"))
            end
        end
    end)

    it("nobody answers: one status for the dial, and the SID of the first leg that ended that way", function()
        local function result(bridge)
            local run = H.run({ responses = { TWO, SAY }, bridge = { bridge } })
            local legs = legs_of(run.rec.bridges[1])
            local done = H.events_of(run, "call.completed")
            return run.requests[2].body, legs, done
        end
        -- One busy, one rang out: no-answer, the leg that rang out.
        local body, legs, done = result({ disposition = "NO_ANSWER", causes = { "USER_BUSY", "NO_ANSWER" } })
        assert.is_true(contains(body, "DialCallStatus=no-answer"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[2].sid))
        assert.is_true(contains(body, "DialCallDuration=0"))
        assert.are.equal("busy", done[1].detail.status)
        assert.are.equal("no-answer", done[2].detail.status)
        assert.are.equal(0, done[1].detail.billsec + done[2].detail.billsec)
        -- The order of the legs does not change the status.
        body, legs = result({ disposition = "USER_BUSY", causes = { "NO_ANSWER", "USER_BUSY" } })
        assert.is_true(contains(body, "DialCallStatus=no-answer"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[1].sid))
        -- All busy.
        body, legs = result({ disposition = "USER_BUSY", causes = { "USER_BUSY", "USER_BUSY" } })
        assert.is_true(contains(body, "DialCallStatus=busy"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[1].sid))
        -- One failed, one busy.
        body, legs = result({ disposition = "USER_BUSY", causes = { "NORMAL_TEMPORARY_FAILURE", "USER_BUSY" } })
        assert.is_true(contains(body, "DialCallStatus=busy"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[2].sid))
        -- All failed.
        body = result({ disposition = "NORMAL_TEMPORARY_FAILURE",
                        causes = { "NORMAL_TEMPORARY_FAILURE", "INVALID_NUMBER_FORMAT" } })
        assert.is_true(contains(body, "DialCallStatus=failed"))
        -- FreeSWITCH names no cause per leg: every leg ended as the bridge did.
        body, legs, done = result({ disposition = "USER_BUSY", no_causes = true })
        assert.is_true(contains(body, "DialCallStatus=busy"))
        assert.is_true(contains(body, "DialCallSid=" .. legs[1].sid))
        assert.are.equal("busy", done[2].detail.status)
    end)

    it("the caller giving up while the phones ring is `canceled` on every leg, and no action is fetched", function()
        local run = H.run({ responses = { TWO, SAY },
            bridge = { { disposition = "ORIGINATOR_CANCEL", parent_hangs_up = true } } })
        local done = H.events_of(run, "call.completed")
        assert.are.equal("canceled", done[1].detail.status)
        assert.are.equal("canceled", done[2].detail.status)
        assert.are.equal(1, #run.requests)
    end)

    it("finds the leg that answered without FreeSWITCH's peer record, and names a loser's cause without its list", function()
        local by_hook = H.run({ responses = { TWO, SAY },
            bridge = { { disposition = "SUCCESS", winner = 2, no_peer = true, answered_uuid = 2, no_causes = true } } })
        local legs = legs_of(by_hook.rec.bridges[1])
        assert.is_true(contains(by_hook.requests[2].body, "DialCallSid=" .. legs[2].sid))
        local done = H.events_of(by_hook, "call.completed")
        assert.are.equal("canceled", done[1].detail.status)
        assert.are.equal("LOSE_RACE", done[1].detail.hangup_cause)
        local blind = H.run({ responses = { TWO, SAY },
            bridge = { { disposition = "SUCCESS", no_peer = true, no_causes = true } } })
        assert.is_true(contains(blind.requests[2].body,
            "DialCallSid=" .. legs_of(blind.rec.bridges[1])[1].sid))
        assert.is_true(contains(blind.requests[2].body, "DialCallStatus=completed"))
    end)

    it("a leg that failed by itself while another answered keeps its own cause", function()
        local run = H.run({ responses = { dial({ "2125550142", "2125550143", "2125550144" }) },
            bridge = { { disposition = "SUCCESS", winner = 3, causes = { "USER_BUSY", "LOSE_RACE", "NONE" } } } })
        local done = H.events_of(run, "call.completed")
        assert.are.equal("busy", done[1].detail.status)
        assert.are.equal("canceled", done[2].detail.status)
        assert.are.equal("completed", done[3].detail.status)
    end)

    it("pv_leg.lua tells the parent which leg answered (ids only)", function()
        local text = helpers.read_file and helpers.read_file(helpers.scripts_dir .. "pv_leg.lua")
        if not text then
            local f = assert(io.open(helpers.scripts_dir .. "pv_leg.lua", "rb"))
            text = f:read("a")
            f:close()
        end
        assert.is_true(contains(text, '"uuid_setvar " .. parent .. " pv_dial_answered_uuid " .. own'))
        assert.is_true(contains(text, 'own:match("^[%x%-]+$")'))
    end)
end)

-- ===========================================================================
-- F5.2  Same origin for the platform API base
-- ===========================================================================
describe("the platform API base, from inside a document", function()
    local WAV = { status = 200, body = "RIFF\0\0\0\0WAVEfmt " .. string.rep("\0", 64) }

    it("lib/pv_net: check(url, { internal = false }) refuses the base like a private address", function()
        local pv_net = dofile(LIB .. "pv_net.lua")
        local net = pv_net.new({
            sanitize = dofile(LIB .. "sanitize.lua"), internal_url = dofile(LIB .. "internal_url.lua"),
            now_ms = function() return 0 end,
            popen = function() error("nothing may be resolved or fetched") end,
        }, { dir = "/dev/shm/pv/f", api_host = "127.0.0.1", api_port = "8088", token = "t",
             platform_hosts = { "203.0.113.5" } })
        local target, why, refused = net.check(FLOW, { internal = false })
        assert.is_nil(target)
        assert.are.equal("platform_address", why)
        assert.is_true(refused)
        assert.are.equal("internal", net.check(FLOW).kind)
        assert.are.equal("internal", net.check(FLOW, { internal = true }).kind)
        assert.is_true(net.is_internal(FLOW))
        assert.is_true(net.is_internal(BASE))
        for _, url in ipairs({ "https://127.0.0.1:8088/x", "http://127.0.0.1:80880/x", "http://127.0.0.1/x",
                               "http://127.0.0.1:8088@evil.example/x", "https://hooks.example.com/x", "" }) do
            assert.is_false(net.is_internal(url))
        end
    end)

    it("a customer's document cannot send the call to the platform API base", function()
        for _, doc in ipairs({
            "<Response><Redirect>" .. FLOW .. "</Redirect></Response>",
            '<Response><Redirect method="GET">' .. BASE .. "/v1/recordings/ingest</Redirect></Response>",
            '<Response><Gather action="' .. FLOW .. '/n1?e=digits&amp;a=0" actionOnEmptyResult="true"/></Response>',
            '<Response><Dial action="' .. FLOW .. '/n1?e=dial">2125550142</Dial></Response>',
            '<Response><Record action="' .. FLOW .. '/n1?e=recorded"/></Response>',
            '<Response><Enqueue action="' .. BASE .. '/x">support</Enqueue></Response>',
        }) do
            local run = H.run({ responses = { doc, SAY } })
            assert.are.equal(1, #run.requests)
            local refused = H.events_of(run, "refused")
            assert.are.equal(1, #refused)
            assert.are.equal("url", refused[1].detail.what)
            assert.are.equal("url_not_allowed", refused[1].detail.code)
            assert.are.equal("platform_address", refused[1].detail.message)
            assert.is_false(contains(table.concat(H.executes_of(run, "speak"), ";"), "Hello"))
            assert.is_false(contains(H.everything(run), SECRET))
            -- Not retried: one fetch event for the refused URL.
            assert.are.equal(2, #H.events_of(run, "fetch"))
        end
    end)

    it("nor play, hold or stream from it", function()
        local play = H.run({ responses = { "<Response><Play>" .. BASE .. "/v1/recordings/1/audio</Play></Response>", WAV } })
        assert.are.equal(1, #play.requests)
        assert.are.equal(0, #H.executes_of(play, "playback"))
        assert.are.equal("platform_address", H.events_of(play, "refused")[1].detail.message)
        local gather = H.run({ responses = { "<Response><Gather><Play>" .. BASE .. "/a.wav</Play></Gather></Response>", WAV } })
        assert.are.equal(1, #gather.requests)
        assert.are.equal(0, #H.executes_of(gather, "playback"))
        local hold = H.run({ responses = {
            '<Response><Conference waitUrl="' .. BASE .. '/hold.wav">Room A</Conference></Response>', WAV } })
        assert.are.equal(1, #hold.requests)
        assert.are.equal("silence_stream://-1", hold.rec.set_map.conference_moh_sound)
        local stream = H.run({ responses = { '<Response><Stream url="ws://127.0.0.1:8088/ws/ai-agent"/></Response>' } })
        for _, c in ipairs(stream.fw.api_calls) do
            assert.is_false(contains(tostring(c.args), "uuid_audio_stream"))
        end
        assert.are.equal("platform_address", H.events_of(stream, "refused")[1].detail.message)
    end)

    it("the fallback URL the platform stored is still tried after such a refusal", function()
        local run = H.run({ number = { fallback_url = "https://backup.example.com/voice" },
            responses = { "<Response><Redirect>" .. FLOW .. "</Redirect></Response>", SAY } })
        assert.are.equal(2, #run.requests)
        assert.are.equal("https://backup.example.com/voice", run.requests[2].url)
        assert.is_nil(H.header(run.requests[2], "X-Ingest-Secret"))
    end)

    it("a document from the platform API base may: absolute, relative, default action, media", function()
        local run = H.run({ number = { voice_url = FLOW .. "?sig=abc" }, digits = { "4", "" }, responses = {
            '<Response><Gather numDigits="1" action="' .. FLOW .. '/3/n1?e=digits&amp;a=0&amp;sig=def" method="POST"/></Response>',
            '<Response><Play>' .. BASE .. '/v2/media/greeting.wav</Play><Gather numDigits="1" action="/v2/flow-doc/rel" actionOnEmptyResult="true"/></Response>',
            WAV,
            '<Response><Redirect method="POST">' .. FLOW .. "/3/n9?sig=1</Redirect></Response>",
            SAY } })
        assert.are.equal(5, #run.requests)
        assert.are.equal(FLOW .. "/3/n1?e=digits&a=0&sig=def", run.requests[2].url)
        assert.is_true(contains(run.requests[2].body, "Digits=4"))
        assert.are.equal(BASE .. "/v2/media/greeting.wav", run.requests[3].url)
        assert.are.equal(BASE .. "/v2/flow-doc/rel", run.requests[4].url)
        assert.are.equal(FLOW .. "/3/n9?sig=1", run.requests[5].url)
        for _, r in ipairs(run.requests) do
            assert.are.equal(SECRET, H.header(r, "X-Ingest-Secret"))
            assert.are.equal("=http", r.proto)
            assert.is_nil(r.resolve)
        end
        assert.are.equal(0, #H.events_of(run, "refused"))
        assert.are.equal(1, #H.executes_of(run, "playback"))
        assert.are.same({ "tts_commandline|slt|Hello" }, H.executes_of(run, "speak"))
        assert.is_false(contains(H.everything(run), SECRET))
    end)

    it("after a hand-off to a customer server the call cannot come back to the platform API base", function()
        local run = H.run({ number = { voice_url = FLOW .. "?sig=abc" }, responses = {
            '<Response><Redirect method="POST">https://hooks.example.com/mine</Redirect></Response>',
            "<Response><Redirect>" .. FLOW .. "/3/n2?sig=x</Redirect></Response>",
            SAY } })
        assert.are.equal(2, #run.requests)
        assert.is_nil(H.header(run.requests[2], "X-Ingest-Secret"))
        assert.are.equal("platform_address", H.events_of(run, "refused")[1].detail.message)
        assert.are.equal(0, #H.executes_of(run, "speak"))
    end)

    it("a document served by the fallback URL is judged by where IT came from", function()
        local run = H.run({ number = { voice_url = FLOW .. "?sig=abc", fallback_url = "https://backup.example.com/v" },
            responses = { { status = 500, body = "" }, { status = 500, body = "" },
                          "<Response><Redirect>" .. FLOW .. "/3/n2</Redirect></Response>", SAY } })
        assert.are.equal("https://backup.example.com/v", run.requests[3].url)
        assert.are.equal("platform_address", H.events_of(run, "refused")[1].detail.message)
        -- The refused URL is never requested; the stored fallback is asked again.
        assert.are.equal(4, #run.requests)
        assert.are.equal("https://backup.example.com/v", run.requests[4].url)
        assert.is_nil(H.header(run.requests[4], "X-Ingest-Secret"))
    end)

    it("URLs the platform stored keep today's rule: a start URL and a live redirect may be the base", function()
        local redirect = { id = "1", command = "redirect",
                           args = H.json.encode({ url = BASE .. "/ivr/webhook/42", method = "POST" }) }
        local run = H.run({ mode = "reenter", db = { pv_commands = { redirect }, pv_number = H.number() },
            responses = { '<Response><Redirect>/ivr/webhook/42?step=2</Redirect></Response>', SAY } })
        assert.are.equal(2, #run.requests)
        assert.are.equal(SECRET, H.header(run.requests[1], "X-Ingest-Secret"))
        assert.are.equal(BASE .. "/ivr/webhook/42?step=2", run.requests[2].url)
        assert.are.equal(0, #H.events_of(run, "refused"))
    end)
end)

-- ===========================================================================
-- F5.3  Follow-on document limits
-- ===========================================================================
describe("follow-on document limits", function()
    local function many(doc, n)
        local list = {}
        for i = 1, n do list[i] = doc end
        return list
    end

    it("60 documents from the platform API base, then the call ends as a limit refusal", function()
        local loop = '<Response><Redirect method="POST">' .. FLOW .. "/3/n1?sig=1</Redirect></Response>"
        local run = H.run({ number = { voice_url = FLOW .. "?sig=abc" }, responses = many(loop, 100) })
        assert.are.equal(61, #run.requests)
        local refused = H.events_of(run, "refused")
        assert.are.equal(1, #refused)
        assert.are.equal("limit", refused[1].detail.what)
        assert.are.equal("too_many_redirects", refused[1].detail.code)
        assert.is_true(contains(refused[1].detail.message, "60"))
        assert.are.equal("limit", H.events_of(run, "call.completed")[1].detail.ended_by)
    end)

    it("10 documents from customer servers, as before", function()
        local loop = "<Response><Redirect>https://hooks.example.com/voice</Redirect></Response>"
        local run = H.run({ responses = many(loop, 30) })
        assert.are.equal(11, #run.requests)
        assert.is_true(contains(H.events_of(run, "refused")[1].detail.message, "10"))
    end)

    it("the two are counted separately", function()
        local internal = '<Response><Redirect method="POST">' .. FLOW .. "/3/n1?sig=1</Redirect></Response>"
        local handoff = '<Response><Redirect method="POST">https://hooks.example.com/mine</Redirect></Response>'
        local external = "<Response><Redirect>https://hooks.example.com/mine</Redirect></Response>"
        local responses = many(internal, 20)      -- start + 19 follow-ons from the platform
        responses[21] = handoff                   -- the 20th platform document hands off
        for i = 22, 60 do responses[i] = external end
        local run = H.run({ number = { voice_url = FLOW .. "?sig=abc" }, responses = responses })
        -- 1 start + 20 platform follow-ons + 10 customer documents.
        assert.are.equal(31, #run.requests)
        assert.is_true(contains(H.events_of(run, "refused")[1].detail.message, "10"))
    end)
end)

-- ===========================================================================
-- F5.4  A follow-on document that cannot be fetched
-- ===========================================================================
describe("a follow-on document that cannot be fetched", function()
    it("on an answered call: one apology through the <Say> path, then the call ends as before", function()
        local run = H.run({ digits = { "12" }, responses = {
            '<Response><Gather action="/menu"><Say>Press a key</Say></Gather><Say>Goodbye</Say></Response>' } })
        assert.are.same({ "tts_commandline|slt|Press a key", SORRY }, H.executes_of(run, "speak"))
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        assert.is_nil(run.rec.hangups[2])
        assert.are.equal("error", H.events_of(run, "call.completed")[1].detail.ended_by)
        -- The fetch budget is unchanged: two tries, no third.
        assert.are.equal(3, #run.requests)
    end)

    it("after the fallback URL failed too, still once", function()
        local run = H.run({ number = { fallback_url = "https://backup.example.com/voice" }, digits = { "1" },
            responses = { '<Response><Gather action="/menu"/></Response>' } })
        assert.are.equal(5, #run.requests)
        assert.are.same({ SORRY }, H.executes_of(run, "speak"))
    end)

    it("an API-placed call (already answered) hears it too; a refused URL counts as not fetched", function()
        local run = H.run({ mode = "rest", responses = {
            "<Response><Redirect>https://10.0.0.5/next</Redirect></Response>" } })
        assert.are.same({ SORRY }, H.executes_of(run, "speak"))
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        local invalid = H.run({ mode = "rest", responses = {
            "<Response><Redirect>https://hooks.example.com/next</Redirect></Response>", "not xml" } })
        assert.are.same({ SORRY }, H.executes_of(invalid, "speak"))
    end)

    it("before the call is answered nothing is said and the call is not answered", function()
        local run = H.run({ responses = { "<Response><Redirect>https://hooks.example.com/next</Redirect></Response>" } })
        assert.are.equal(0, #H.executes_of(run, "speak"))
        assert.are.equal(0, run.rec.answered)
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        assert.are.equal(0, H.events_of(run, "call.completed")[1].detail.billsec)
    end)

    it("says nothing when a live command took the channel, or when the limit of documents ended the call", function()
        local taken = H.run({ digits = { "1" }, state = "CS_ROUTING",
            ready = function(run) return #run.requests < 2 end,
            responses = { '<Response><Gather action="/menu"/></Response>' } })
        assert.are.equal(0, #H.executes_of(taken, "speak"))
        assert.are.equal(0, #taken.rec.hangups)
        local loop = "<Response><Say>x</Say><Redirect>https://hooks.example.com/voice</Redirect></Response>"
        local responses = {}
        for i = 1, 30 do responses[i] = loop end
        local limited = H.run({ responses = responses })
        assert.is_false(contains(table.concat(H.executes_of(limited, "speak"), ";"), "sorry"))
    end)
end)

-- ===========================================================================
-- F4  What the flow documents rely on
-- ===========================================================================
describe("the instructions a flow document uses (F4)", function()
    local ACTION = FLOW .. "/3/n1?e=digits&amp;a=0&amp;sig=1"
    local MENU = '<Response><Gather numDigits="1" finishOnKey="" timeout="5" actionOnEmptyResult="true" action="'
        .. ACTION .. '" method="POST"><Say>Press one for sales.</Say></Gather></Response>'
    local START = { voice_url = FLOW .. "?sig=abc" }

    it("menu: one key, no finish key, 5 s, and an empty Digits is posted when nothing is pressed", function()
        local run = H.run({ number = START, digits = { "" }, responses = { MENU, SAY } })
        assert.are.same({ max = 1, terminators = "", timeout = 5000, interdigit = 5000 }, run.rec.get_digits[1])
        assert.are.equal("POST", run.requests[2].method)
        assert.are.equal(FLOW .. "/3/n1?e=digits&a=0&sig=1", run.requests[2].url)
        assert.is_true(contains("&" .. run.requests[2].body .. "&", "&Digits=&"))
    end)

    it("menu: # and * are ordinary keys, during the prompt and after it", function()
        local hash = H.run({ number = START, digits = { "#" }, responses = { MENU, SAY } })
        assert.is_true(contains(hash.requests[2].body, "Digits=%23"))
        local star = H.run({ number = START, keys = { "*" }, responses = { MENU, SAY } })
        assert.is_true(contains(star.requests[2].body, "Digits=%2A"))
        assert.is_nil(star.rec.get_digits)
    end)

    it("message: maxLength, a beep, # ends it, 5 s of silence ends it; the action gets the recording", function()
        local run = H.run({ number = START, responses = {
            '<Response><Record maxLength="120" playBeep="true" finishOnKey="#" timeout="5" action="'
            .. FLOW .. '/3/n4?e=recorded&amp;sig=1" method="POST"/></Response>', SAY } })
        assert.are.equal("tone_stream://%(1000,0,640)", H.executes_of(run, "playback")[1])
        assert.matches("^/dev/shm/pv/rec/[%x%-]+%.wav 120 200 5$", H.executes_of(run, "record")[1])
        assert.is_true(contains(table.concat(H.executes_of(run, "set"), ";"), "playback_terminators=#"))
        assert.are.equal(FLOW .. "/3/n4?e=recorded&sig=1", run.requests[2].url)
        assert.is_true(contains(run.requests[2].body, "RecordingSid="))
        assert.is_true(contains(run.requests[2].body, "RecordingDuration=1"))
    end)

    it("message: an EMPTY recording posts nothing: the next instruction of the same document runs", function()
        local run = H.run({ number = START, record = { bytes = 44 }, responses = {
            '<Response><Record maxLength="120" timeout="5" action="' .. FLOW .. '/3/n4?e=recorded"/>'
            .. '<Redirect method="POST">' .. FLOW .. "/3/n4?e=recorded&amp;empty=1</Redirect></Response>", SAY } })
        assert.are.equal(2, #run.requests)
        assert.are.equal(FLOW .. "/3/n4?e=recorded&empty=1", run.requests[2].url)
        assert.is_false(contains(run.requests[2].body, "RecordingSid"))
    end)

    it("forward: timeout, callerId, record and the DialCallStatus the action receives", function()
        local doc = '<Response><Dial timeout="25" callerId="+16175550100" record="true" ringAll="true" action="'
            .. FLOW .. '/3/n5?e=dial&amp;sig=1" method="POST"><Number>+12125550142</Number><Number>+12125550143</Number></Dial></Response>'
        local run = H.run({ number = START, responses = { doc, "<Response><Hangup/></Response>" } })
        assert.is_true(contains(run.rec.bridges[1], "call_timeout=25,"))
        assert.is_true(contains(run.rec.bridges[1], "origination_caller_id_number=6175550100,"))
        assert.are.equal(1, #H.executes_of(run, "record_session"))
        assert.are.equal("POST", run.requests[2].method)
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=completed"))
        for disposition, status in pairs({ USER_BUSY = "busy", NO_ANSWER = "no-answer", NO_USER_RESPONSE = "no-answer",
                                           PROGRESS_TIMEOUT = "no-answer", ALLOTTED_TIMEOUT = "no-answer",
                                           NORMAL_TEMPORARY_FAILURE = "failed", CALL_REJECTED = "failed" }) do
            local r = H.run({ number = START, responses = { doc, SAY }, bridge = { { disposition = disposition } } })
            assert.is_true(contains(r.requests[2].body, "DialCallStatus=" .. status .. "&"))
        end
    end)

    it("say: the three voice names reach the speech engine as plain tokens", function()
        local run = H.run({ number = START, responses = {
            '<Response><Say voice="default">a</Say><Say voice="female">b</Say><Say voice="male">c</Say></Response>' } })
        assert.are.same({ "tts_commandline|default|a", "tts_commandline|female|b", "tts_commandline|male|c" },
            H.executes_of(run, "speak"))
    end)
end)
