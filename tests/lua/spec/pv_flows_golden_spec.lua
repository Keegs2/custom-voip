-- Integration: the documents the API's flow renderer produces
-- (tests/fixtures/pv_flows_golden/*.xml, written and checked by
-- tests/test_pv_flows_unit.py) are run through the real engine. If the
-- renderer starts emitting something the engine does not honour, or the
-- engine stops honouring something the renderer emits, this fails.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local H = require("pv_harness")

local contains = helpers.contains
local GOLDEN = (debug.getinfo(1, "S").source:match("^@(.*)/lua/spec/") or "tests") .. "/fixtures/pv_flows_golden/"
local BASE = "http://127.0.0.1:8088/v2/flow-doc/FLbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
local START = { voice_url = BASE .. "?sig=start" }

local function doc(name)
    local f = assert(io.open(GOLDEN .. name .. ".xml", "r"), "missing golden document " .. name)
    local text = f:read("*a")
    f:close()
    return text
end

local function no_refusals(run)
    local refused = H.events_of(run, "refused")
    assert.are.equal(0, #refused, refused[1] and ("refused: " .. tostring(refused[1].detail.code)) or nil)
end

describe("the API's flow documents on the engine", function()
    it("greeting + menu: key 1 forwards, nobody answers, the caller leaves a message", function()
        local run = H.run({ number = START, digits = { "1" },
            bridge = { { disposition = "NO_ANSWER" } },
            responses = {
                doc("doc_template_greeting_menu_start"),
                doc("doc_template_greeting_menu_key_1"),
                doc("doc_template_greeting_menu_unanswered"),
                doc("doc_template_greeting_menu_recorded"),
            } })
        no_refusals(run)
        assert.are.equal(4, #run.requests)
        -- menu → the server's own continuation, with the key
        assert.are.equal(BASE .. "/3/menu?e=digits&a=0&sig=SIG-menu", run.requests[2].url)
        assert.is_true(contains("&" .. run.requests[2].body .. "&", "&Digits=1&"))
        assert.are.same({ max = 1, terminators = "", timeout = 5000, interdigit = 5000 }, run.rec.get_digits[1])
        -- forward → the dial result
        assert.are.equal(1, #run.rec.bridges)
        assert.is_true(contains(run.rec.bridges[1], "6175550111"))
        assert.is_true(contains(run.rec.bridges[1], "call_timeout=25,"))
        assert.are.equal(BASE .. "/3/forward?e=dial&a=0&sig=SIG-forward", run.requests[3].url)
        assert.is_true(contains(run.requests[3].body, "DialCallStatus=no-answer"))
        -- message → the recording, once (the Redirect after <Record> is not also followed)
        assert.are.equal(1, #H.executes_of(run, "record"))
        assert.are.equal(BASE .. "/3/message?e=recorded&a=0&sig=SIG-message", run.requests[4].url)
        assert.is_true(contains(run.requests[4].body, "RecordingSid="))
        -- every request went to the platform with the caller's account
        for _, r in ipairs(run.requests) do
            assert.is_true(contains(r.body, "AccountSid="))
        end
        local spoken = table.concat(H.executes_of(run, "speak"), "\n")
        assert.is_true(contains(spoken, "Thanks for calling."))
        assert.is_true(contains(spoken, "Thank you. Goodbye."))
    end)

    it("menu: nothing pressed posts an empty key to the same continuation", function()
        local run = H.run({ number = START, digits = { "" },
            responses = { doc("doc_template_greeting_menu_start"), doc("doc_menu_no_key_gives_up") } })
        no_refusals(run)
        assert.are.equal(BASE .. "/3/menu?e=digits&a=0&sig=SIG-menu", run.requests[2].url)
        assert.is_true(contains("&" .. run.requests[2].body .. "&", "&Digits=&"))
    end)

    it("forward to two phones at once, recorded, with the announcement first", function()
        local run = H.run({ number = START, bridge = { { disposition = "SUCCESS", winner = 2 } },
            responses = { doc("doc_menu_key_1_forward"), doc("doc_forward_answered_then_ended") } })
        no_refusals(run)
        assert.is_true(contains(H.executes_of(run, "speak")[1], "This call may be recorded."))
        -- the announcement is spoken before anything rings
        assert.are.equal(1, #H.executes_of(run, "speak"))
        assert.are.equal(1, #run.rec.bridges)
        local b = run.rec.bridges[1]
        assert.is_true(contains(b, "6175550111") and contains(b, "6175550112"))
        assert.is_true(contains(b, "call_timeout=20,"))
        assert.is_true(contains(b, "origination_caller_id_number=6175550100"))
        assert.are.equal(1, #H.executes_of(run, "record_session"))
        assert.is_true(contains(run.requests[2].body, "DialCallStatus=completed"))
    end)

    it("an empty message still reaches the next block through the Redirect", function()
        local run = H.run({ number = START, record = { bytes = 44 },
            responses = { doc("doc_template_take_message_start"), doc("doc_template_take_message_recorded") } })
        no_refusals(run)
        assert.are.equal(2, #run.requests)
        assert.is_true(contains(run.requests[2].url, "e=recorded"))
        assert.is_false(contains(run.requests[2].body, "RecordingSid"))
    end)
end)
