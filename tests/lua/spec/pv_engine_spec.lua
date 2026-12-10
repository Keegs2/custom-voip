-- The Programmable Voice engine (handlers/api_voice.lua) through its real
-- entry scripts, against the fake session (contract K9, items 1-15).
-- pv_harness.lua answers curl / getent / stat and keeps the files in memory.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local H = require("pv_harness")

local contains = helpers.contains
local hmac = dofile(helpers.scripts_dir .. "lib/hmac_sha256.lua")
local pv_sign = dofile(helpers.scripts_dir .. "lib/pv_sign.lua")

local SAY = "<Response><Say>Hello</Say></Response>"

local function one(run, kind)
    local list = H.events_of(run, kind)
    assert.are.equal(1, #list)
    return list[1]
end

local function index_of(run, app)
    for i, e in ipairs(run.rec.executes) do
        if e.app == app then return i end
    end
    return nil
end

-- ===========================================================================
-- Item 1: entry and limits
-- ===========================================================================
describe("inbound entry (pv_fs_number)", function()
    it("accepts the call: slot, ringing, fetch, then the document", function()
        local run = H.run({ responses = { SAY } })
        assert.are.equal("hash pv pv_7 5 !USER_BUSY", H.executes_of(run, "limit")[1])
        assert.is_not_nil(index_of(run, "ring_ready"))
        assert.are.equal("tts_commandline|slt|Hello", H.executes_of(run, "speak")[1])
        assert.are.equal("api", run.rec.set_map.product_type)
        assert.are.equal("7", run.rec.set_map.customer_id)
        assert.are.equal(H.CALL_SID, run.rec.set_map.pv_call_sid)
        assert.are.equal("inbound", run.rec.set_map.pv_direction)
        local init = one(run, "call.initiated")
        assert.are.equal(H.CALL_SID, init.call_sid)
        assert.are.equal("7", init.customer_id)
        assert.are.same({
            direction = "inbound", from = "+15558675309", to = "+16175550100",
            number_did = "+16175550100", voice_url = "https://hooks.example.com/voice", node = "test-fs-1",
        }, init.detail)
        assert.are.equal("NORMAL_CLEARING", run.rec.hangups[1])
    end)

    it("sets the duration limit and the per-leg media settings before the leg is answered", function()
        local run = H.run({ responses = { SAY }, db = { pv_inbound_seconds = 900 } })
        assert.are.equal("sched_hangup +900 ALLOTTED_TIMEOUT", run.rec.set_map.execute_on_answer_1)
        assert.are.equal("lua pv_leg.lua answered", run.rec.set_map.execute_on_answer_2)
        assert.are.equal("soft", run.rec.set_map.rtp_timer_name)
        assert.are.equal("60:200", run.rec.set_map.jitterbuffer_msec)
        assert.are.equal(1, run.rec.answered)
        local capped = H.run({ responses = { SAY }, db = { pv_inbound_seconds = 999999 } })
        assert.are.equal("sched_hangup +14400 ALLOTTED_TIMEOUT", capped.rec.set_map.execute_on_answer_1)
    end)

    it("refuses a disabled number and an inactive account with 603, before any fetch", function()
        for code, over in pairs({ number_disabled = { enabled = false },
                                  account_not_active = { customer_active = false } }) do
            local run = H.run({ number = over, responses = { SAY } })
            assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal(0, run.rec.answered)
            local refused = one(run, "refused")
            assert.are.equal("destination", refused.detail.what)
            assert.are.equal(code, refused.detail.code)
            assert.are.equal("failed", one(run, "call.completed").detail.status)
        end
    end)

    it("no balance: 603 and a `refused` balance event", function()
        local run = H.run({ db = { pv_inbound_seconds = 0 }, responses = { SAY } })
        assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
        assert.are.equal(0, #run.requests)
        assert.are.equal("insufficient_balance", one(run, "refused").detail.code)
        assert.are.equal("balance", one(run, "refused").detail.what)
        assert.are.equal("limit", one(run, "call.completed").detail.ended_by)
    end)

    it("fails closed when the balance cannot be read", function()
        local run = H.run({ db = { pv_unavailable = { pv_max_inbound_seconds = true } }, responses = { SAY } })
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        assert.are.equal(0, #run.requests)
        assert.are.equal("limits_unavailable", one(run, "refused").detail.code)
    end)

    it("at the concurrent-call limit the leg is refused busy", function()
        local run = H.run({ over_limit = true, responses = { SAY } })
        assert.are.equal("USER_BUSY", run.rec.hangups[1])
        assert.are.equal(0, #run.requests)
        local refused = one(run, "refused")
        assert.are.equal("concurrency", refused.detail.what)
        assert.are.equal("concurrency_limit", refused.detail.code)
        local done = one(run, "call.completed")
        assert.are.equal("busy", done.detail.status)
        assert.are.equal("limit", done.detail.ended_by)
    end)

    it("fails closed when the limit is unknown or the counter does not answer", function()
        for _, opts in ipairs({
            { number = { max_concurrent_calls = 0 } },
            { db = { pv_number = (function() local n = H.number() n.max_concurrent_calls = nil return n end)() } },
            { api = function(line) if line:match("^limit_usage") then return "" end end },
            { api = function(line) if line:match("^limit_usage") then return "-ERR no such command" end end },
        }) do
            opts.responses = { SAY }
            local run = H.run(opts)
            assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal("limits_unavailable", one(run, "refused").detail.code)
        end
    end)

    it("a number without a voice URL is refused, not answered", function()
        local run = H.run({ db = { pv_number = (function() local n = H.number() n.voice_url = nil return n end)() } })
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        assert.are.equal(0, run.rec.answered)
        assert.are.equal("no_voice_url", one(run, "refused").detail.code)
    end)

    it("an anonymous caller is reported as such", function()
        local run = H.run({ responses = { SAY }, vars = { caller_id_number = "anonymous", sip_from_user = "anonymous" } })
        assert.are.equal("anonymous", one(run, "call.initiated").detail.from)
    end)
end)

describe("API-placed leg (pv_fs_call)", function()
    it("runs the document of the call the API recorded", function()
        local run = H.run({ mode = "rest", responses = { SAY } })
        assert.are.equal("tts_commandline|slt|Hello", H.executes_of(run, "speak")[1])
        assert.are.equal("hash pv pv_7 5 !USER_BUSY", H.executes_of(run, "limit")[1])
        assert.are.equal("outbound-api", run.rec.set_map.pv_direction)
        assert.are.equal(0, #H.events_of(run, "call.initiated"))
        local body = run.requests[1].body
        assert.is_true(contains(body, "Direction=outbound-api"))
        assert.is_true(contains(body, "From=%2B16175550100&To=%2B12125550142"))
        assert.is_true(contains(body, "CallStatus=in-progress"))
    end)

    it("schedules the maximum duration inside FreeSWITCH", function()
        local run = H.run({ mode = "rest", call = { max_duration_seconds = 600 }, responses = { SAY } })
        local seen
        for _, c in ipairs(run.fw.api_calls) do
            if tostring(c.args):match("^sched_hangup") then seen = c.args end
        end
        assert.are.equal("sched_hangup +600 " .. H.UUID .. " ALLOTTED_TIMEOUT", seen)
    end)

    it("hangs up a leg the API did not record, without fetching anything", function()
        local run = H.run({ mode = "rest", call = false, responses = { SAY } })
        assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
        assert.are.equal(0, #run.requests)
        assert.are.equal(0, #run.rec.bridges)
        local down = H.run({ mode = "rest", db = { pv_unavailable = { lookup_pv_call = true } }, responses = { SAY } })
        assert.are.equal("CALL_REJECTED", down.rec.hangups[1])
        assert.are.equal(0, #down.requests)
    end)

    it("refuses on any mismatch between the leg and the recorded call", function()
        for _, opts in ipairs({
            { vars = { pv_origin = false } },
            { vars = { pv_call_sid = "CA" .. string.rep("0", 32) } },
            { vars = { pv_customer_id = "8" } },
            { call = { call_sid = "CA" .. string.rep("0", 32) } },
            { vars = { destination_number = "2125550143" } },
            { vars = { destination_number = false } },
            { vars = { origination_caller_id_number = "6175550199" } },
            { vars = { origination_caller_id_number = false, ani = "6175550199" } },
            { vars = { origination_caller_id_number = false, ani = false } },
        }) do
            opts.mode, opts.responses = "rest", { SAY }
            local run = H.run(opts)
            assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal("call_mismatch", one(run, "refused").detail.code)
        end
    end)

    it("runs a leg whose caller_id_number is the dialed number (answered outbound legs are flipped)", function()
        -- The harness default is the real shape. The ANI alone is enough too.
        local run = H.run({ mode = "rest", responses = { SAY } })
        assert.are.equal(0, #H.events_of(run, "refused"))
        assert.are.equal(1, #run.requests)
        local by_ani = H.run({ mode = "rest", responses = { SAY },
                               vars = { origination_caller_id_number = false } })
        assert.are.equal(0, #H.events_of(by_ani, "refused"))
        assert.are.equal(1, #by_ani.requests)
    end)

    it("never runs a call to an emergency or service number", function()
        for _, to in ipairs({ "+911", "911", "+1911", "1911", "933", "+411", "611", "988" }) do
            local run = H.run({ mode = "rest", call = { to_number = to },
                                vars = { destination_number = (to:gsub("^%+", "")) }, responses = { SAY } })
            assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal(0, #H.executes_of(run, "speak"))
            local refused = one(run, "refused")
            assert.are.equal("destination", refused.detail.what)
            assert.are.equal("emergency_not_supported", refused.detail.code)
        end
    end)

    it("applies the destination policy: premium, non-US/CA and international", function()
        for _, to in ipairs({ "+19005550100", "+12129765550", "+18765550100", "+442071234567", "+12125559760000" }) do
            local run = H.run({ mode = "rest", call = { to_number = to },
                                vars = { destination_number = (to:gsub("^%+1?", "")) }, responses = { SAY } })
            assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal("destination_not_allowed", one(run, "refused").detail.code)
        end
        local intl = H.run({ mode = "rest", call = { to_number = "+442071234567", international_enabled = true },
                             vars = { destination_number = "442071234567" }, responses = { SAY } })
        assert.are.equal(1, #H.executes_of(intl, "speak"))
    end)

    it("fails closed without a time allowance or when the limit cannot be set", function()
        local zero = H.run({ mode = "rest", call = { max_duration_seconds = 0 }, responses = { SAY } })
        assert.are.equal("insufficient_balance", one(zero, "refused").detail.code)
        assert.are.equal(0, #zero.requests)
        local unset = H.run({ mode = "rest", responses = { SAY },
            api = function(line) if line:match("^sched_hangup") then return "-ERR" end end })
        assert.are.equal("limits_unavailable", one(unset, "refused").detail.code)
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", unset.rec.hangups[1])
        assert.are.equal(0, #unset.requests)
    end)

    it("reports how the call ended", function()
        local run = H.run({ mode = "rest", responses = { SAY } })
        local done = one(run, "call.completed")
        assert.are.equal("completed", done.detail.status)
        assert.is_nil(done.detail.ended_by)
        local hung = H.run({ mode = "rest", responses = { "<Response><Pause length='5'/></Response>" },
            ready = function(r) return #r.rec.executes < 3 end,
            vars = { hangup_cause = "NORMAL_CLEARING" } })
        assert.are.equal("callee", one(hung, "call.completed").detail.ended_by)
        local killed = H.run({ mode = "rest", responses = { "<Response><Pause length='5'/></Response>" },
            ready = function(r) return #r.rec.executes < 3 end,
            vars = { hangup_cause = "MANAGER_REQUEST" } })
        assert.are.equal("api", one(killed, "call.completed").detail.ended_by)
        local capped = H.run({ mode = "rest", responses = { "<Response><Pause length='5'/></Response>" },
            ready = function(r) return #r.rec.executes < 3 end,
            vars = { hangup_cause = "ALLOTTED_TIMEOUT" } })
        assert.are.equal("limit", one(capped, "call.completed").detail.ended_by)
    end)
end)

-- ===========================================================================
-- Item 2: fetch before answer
-- ===========================================================================
describe("fetch before answer", function()
    it("rings, fetches, and answers only when an instruction needs media", function()
        local run = H.run({ responses = { SAY } })
        assert.is_true(index_of(run, "ring_ready") < index_of(run, "speak"))
        assert.are.equal(1, run.rec.answered)
        assert.is_true(contains(run.requests[1].body, "CallStatus=ringing"))
    end)

    it("<Reject> really rejects: busy is 486, otherwise 603, and the call is never answered", function()
        local busy = H.run({ responses = { '<Response><Reject reason="busy"/></Response>' } })
        assert.are.equal("USER_BUSY", busy.rec.hangups[1])
        assert.are.equal(0, busy.rec.answered)
        assert.are.equal("busy", one(busy, "call.completed").detail.status)
        local rejected = H.run({ responses = { "<Response><Reject/></Response>" } })
        assert.are.equal("CALL_REJECTED", rejected.rec.hangups[1])
        assert.are.equal(0, rejected.rec.answered)
    end)

    it("<Reject> after an answer just ends the call", function()
        local run = H.run({ responses = { "<Response><Say>Bye</Say><Reject/></Response>" } })
        assert.are.equal("NORMAL_CLEARING", run.rec.hangups[1])
    end)

    it("a dead webhook is bounded: 2 tries of 3 s, then the fallback the same way, never answered", function()
        local run = H.run({ number = { fallback_url = "https://backup.example.com/voice" }, responses = {} })
        assert.are.equal(4, #run.requests)
        assert.are.equal("https://hooks.example.com/voice", run.requests[2].url)
        assert.are.equal("https://backup.example.com/voice", run.requests[3].url)
        for _, r in ipairs(run.requests) do
            assert.is_true(contains(r.config, "max-time = 3"))
        end
        assert.are.equal(0, run.rec.answered)
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        local fetches = H.events_of(run, "fetch")
        assert.are.same({ "voice", "voice", "fallback", "fallback" },
            { fetches[1].detail.purpose, fetches[2].detail.purpose, fetches[3].detail.purpose, fetches[4].detail.purpose })
        assert.are.equal("connect_failed", fetches[1].detail.error)
        local done = one(run, "call.completed")
        assert.are.equal("failed", done.detail.status)
        assert.are.equal("error", done.detail.ended_by)
    end)

    it("without a fallback URL there are two requests and no more", function()
        local run = H.run({ responses = {} })
        assert.are.equal(2, #run.requests)
        assert.are.equal(0, run.rec.answered)
    end)

    it("the fallback document is used when the voice URL fails", function()
        local run = H.run({ number = { fallback_url = "https://backup.example.com/voice" },
                            responses = { { status = 500, body = "oops" }, { status = 502 }, SAY } })
        assert.are.equal(1, #H.executes_of(run, "speak"))
        assert.are.equal("https://backup.example.com/voice", run.requests[3].url)
    end)

    it("a client error is not retried on the same URL", function()
        local run = H.run({ responses = { { status = 404, body = "" } } })
        assert.are.equal(1, #run.requests)
    end)

    it("stops fetching when the caller gives up while it rings", function()
        local run = H.run({ responses = {}, ready = function(r) return #r.requests == 0 end,
                            vars = { hangup_cause = "ORIGINATOR_CANCEL" } })
        assert.are.equal(1, #run.requests)
        assert.are.equal(0, #run.rec.hangups)
        local done = one(run, "call.completed")
        assert.are.equal("canceled", done.detail.status)
        assert.are.equal("caller", done.detail.ended_by)
    end)
end)

-- ===========================================================================
-- Item 3: fetch hygiene and the run-time URL rule
-- ===========================================================================
describe("fetch hygiene", function()
    it("only a 2xx body is a document: an error page is never executed", function()
        local run = H.run({ responses = { { status = 500, body = SAY }, { status = 302, body = SAY } } })
        assert.are.equal(0, #H.executes_of(run, "speak"))
        local fetches = H.events_of(run, "fetch")
        assert.are.equal("http_500", fetches[1].detail.error)
        assert.are.equal(500, fetches[1].detail.status_code)
        assert.are.equal("redirect_not_followed", fetches[2].detail.error)
    end)

    it("a document over 64 KiB or one that is not XML is an error", function()
        local big = H.run({ responses = { "<Response>" .. string.rep("<Pause/>", 9000) .. "</Response>" } })
        assert.are.equal("too_large", H.events_of(big, "fetch")[1].detail.error)
        assert.are.equal(0, big.rec.answered)
        local bad = H.run({ responses = { "<html>not a document" } })
        assert.are.equal("invalid_document", H.events_of(bad, "fetch")[1].detail.error)
        assert.are.equal(1, #bad.requests)
    end)

    it("the request is pinned to the address that was checked", function()
        local run = H.run({ responses = { SAY } })
        assert.are.equal("hooks.example.com:443:" .. H.PUBLIC_IP, run.requests[1].resolve)
        assert.are.equal("=https", run.requests[1].proto)
        assert.is_true(contains(run.requests[1].config, "max-redirs = 0"))
    end)

    it("a voice URL that resolves to a private address is never fetched", function()
        for _, ip in ipairs({ "10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.10.2" }) do
            local run = H.run({ dns = { ["hooks.example.com"] = { ip } }, responses = { SAY } })
            assert.are.equal(0, #run.requests)
            assert.are.equal(0, run.rec.answered)
            local refused = one(run, "refused")
            assert.are.equal("url", refused.detail.what)
            assert.are.equal("url_not_allowed", refused.detail.code)
            assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        end
    end)

    it("URLs that arrive inside a document get the same check", function()
        for _, doc in ipairs({
            "<Response><Redirect>https://internal.example.com/next</Redirect></Response>",
            "<Response><Redirect>https://10.0.0.5/next</Redirect></Response>",
            "<Response><Redirect>http://hooks.example.com/next</Redirect></Response>",
            "<Response><Redirect>https://169.254.169.254/latest/meta-data</Redirect></Response>",
            '<Response><Gather action="https://internal.example.com/g" actionOnEmptyResult="true"/></Response>',
        }) do
            local run = H.run({ dns = { ["internal.example.com"] = { "192.168.10.2" } }, responses = { doc, SAY } })
            assert.are.equal(1, #run.requests)
            -- (An answered call hears the engine's one apology: pv_flows_spec.)
            assert.is_false(contains(table.concat(H.executes_of(run, "speak"), ";"), "Hello"))
            assert.is_true(#H.events_of(run, "refused") >= 1)
            assert.are.equal("url", H.events_of(run, "refused")[1].detail.what)
        end
    end)

    it("a name that stops resolving is retried, then the call ends", function()
        local run = H.run({ dns = { ["hooks.example.com"] = {} }, responses = { SAY } })
        assert.are.equal(0, #run.requests)
        assert.are.equal(2, #H.events_of(run, "fetch"))
        assert.are.equal("dns_failure", H.events_of(run, "fetch")[1].detail.error)
        assert.are.equal(0, #H.events_of(run, "refused"))
    end)

    it("the platform API base is fetched over http with the ingest secret; a customer URL never gets it", function()
        local SECRET = "ingest-secret-for-tests-0123456789abcdef"
        local internal = H.run({ number = { voice_url = "http://127.0.0.1:8088/ivr/webhook/42" }, responses = {
            "<Response><Redirect>https://hooks.example.com/next</Redirect></Response>", SAY } })
        assert.are.equal(SECRET, H.header(internal.requests[1], "X-Ingest-Secret"))
        assert.are.equal("=http", internal.requests[1].proto)
        assert.is_nil(internal.requests[1].resolve)
        assert.is_nil(H.header(internal.requests[2], "X-Ingest-Secret"))
        assert.are.equal(1, #H.executes_of(internal, "speak"))
        for _, url in ipairs({ "http://127.0.0.1:80880/ivr/webhook/42",
                               "http://127.0.0.1.evil.example:8088/ivr/webhook/42",
                               "http://127.0.0.1:8088@evil.example/ivr/webhook/42",
                               "http://api:8000/ivr/webhook/42" }) do
            local run = H.run({ number = { voice_url = url }, responses = { SAY } })
            assert.are.equal(0, #run.requests)
            assert.are.equal(0, #H.executes_of(run, "speak"))
        end
        assert.is_false(contains(H.everything(internal), SECRET))
    end)
end)

-- ===========================================================================
-- Item 4: signing
-- ===========================================================================
describe("signing (K5)", function()
    local S1 = "3f6c1d0a9b8e7f605142332415069788a1b2c3d4e5f60718293a4b5c6d7e8f90"
    local S2 = "0f1e2d3c4b5a69788796a5b4c3d2e1f00112233445566778899aabbccddeeff0"

    local function expected(req, secrets, params)
        local t = tonumber(H.header(req, "X-Crag-Signature"):match("^t=(%d+)"))
        return pv_sign.headers(hmac, { secrets = secrets, t = t, method = req.method, url = req.url,
                                       body = req.body, params = params })
    end

    it("signs every fetch of an inbound call with both headers, one v1 per secret", function()
        local run = H.run({ db = { pv_secrets = { S1, S2 } }, responses = {
            '<Response><Gather numDigits="1"><Say>Press</Say></Gather></Response>', SAY }, keys = { "4" } })
        assert.are.equal(2, #run.requests)
        local first = run.requests[1]
        local want = expected(first, { S1, S2 }, {
            CallSid = H.CALL_SID, AccountSid = "AC" .. string.rep("a", 32), From = "+15558675309",
            To = "+16175550100", CallStatus = "ringing", Direction = "inbound", ApiVersion = "v2",
        })
        assert.are.equal(want["X-Crag-Signature"], H.header(first, "X-Crag-Signature"))
        assert.are.equal(want["X-Revup-Signature"], H.header(first, "X-Revup-Signature"))
        assert.are.equal(2, select(2, H.header(first, "X-Crag-Signature"):gsub("v1=", "")))
        assert.are.equal(H.CALL_SID, H.header(first, "X-Crag-Call-Sid"))
        assert.is_not_nil(H.header(run.requests[2], "X-Crag-Signature"))
        assert.is_true(H.events_of(run, "fetch")[1].detail.signed)
    end)

    it("signs API-placed calls too", function()
        local run = H.run({ mode = "rest", db = { pv_secrets = { S1 } }, responses = { SAY } })
        assert.is_not_nil(H.header(run.requests[1], "X-Crag-Signature"))
        assert.is_not_nil(H.header(run.requests[1], "X-Revup-Signature"))
        assert.are.equal(7, run.db.last_secrets_customer)
    end)

    it("a GET is signed over the URL exactly as sent", function()
        local run = H.run({ number = { voice_method = "GET", voice_url = "https://hooks.example.com/voice?tenant=a%20b" },
                            db = { pv_secrets = { S1 } }, responses = { SAY } })
        local req = run.requests[1]
        assert.are.equal("GET", req.method)
        assert.is_nil(req.body)
        assert.is_true(contains(req.url, "https://hooks.example.com/voice?tenant=a%20b&AccountSid="))
        local want = expected(req, { S1 }, {})
        assert.are.equal(want["X-Crag-Signature"], H.header(req, "X-Crag-Signature"))
        assert.are.equal(want["X-Revup-Signature"], H.header(req, "X-Revup-Signature"))
    end)

    it("a customer with no secret gets unsigned requests and signed:false", function()
        local run = H.run({ responses = { SAY } })
        assert.is_nil(H.header(run.requests[1], "X-Crag-Signature"))
        assert.is_nil(H.header(run.requests[1], "X-Revup-Signature"))
        assert.is_false(H.events_of(run, "fetch")[1].detail.signed)
    end)

    it("sends nothing when the secrets cannot be read", function()
        local run = H.run({ db = { pv_unavailable = { pv_signing_secrets = true } }, responses = { SAY } })
        assert.are.equal(0, #run.requests)
        assert.are.equal("signing_unavailable", H.events_of(run, "fetch")[1].detail.error)
        assert.are.equal(0, run.rec.answered)
    end)

    it("no secret and no signature in a channel variable, an event, a log line or a command line", function()
        local run = H.run({ db = { pv_secrets = { S1, S2 } }, responses = {
            "<Response><Say>Your secret is ${webhook_signing_secret}</Say><Dial>2125550142</Dial></Response>" } })
        local all = H.everything(run)
        assert.is_false(contains(all, S1))
        assert.is_false(contains(all, S2))
        assert.is_false(contains(all, "v1="))
        assert.is_false(contains(all, H.header(run.requests[1], "X-Revup-Signature")))
        assert.is_nil(run.rec.set_map.webhook_signing_secret)
        assert.is_nil(run.rec.set_map.voice_url)
        assert.is_nil(run.rec.set_map.fallback_url)
    end)
end)

-- ===========================================================================
-- Items 5 and 6: events; no status callback from the engine
-- ===========================================================================
describe("events (K3)", function()
    it("reports the call, each fetch and each instruction, in order", function()
        local run = H.run({ responses = { '<Response><Say voice="alice" secret="x">Hi</Say><Pause length="2"/><Hangup/></Response>' } })
        local kinds = {}
        for i, e in ipairs(run.events) do kinds[i] = e.type end
        assert.are.same({ "call.initiated", "fetch", "verb", "verb.done", "verb", "verb.done",
                          "verb", "verb.done", "call.completed" }, kinds)
        local say = H.events_of(run, "verb")[1].detail
        assert.are.same({ index = 1, name = "Say", attrs = { voice = "alice" } }, say)
        assert.are.same({ index = 1, result = "ok" }, H.events_of(run, "verb.done")[1].detail)
        local fetch = one(run, "fetch").detail
        assert.are.equal("voice", fetch.purpose)
        assert.are.equal("POST", fetch.method)
        assert.are.equal(1, fetch.attempt)
        assert.are.equal(200, fetch.status_code)
        assert.are.equal(42, fetch.latency_ms)
        assert.is_nil(fetch.error)
        local ids = {}
        for _, e in ipairs(run.events) do
            assert.is_nil(ids[e.id])
            ids[e.id] = true
            assert.matches("^%d%d%d%d%-%d%d%-%d%dT%d%d:%d%d:%d%d%.%d%d%dZ$", e.at)
            assert.are.equal(H.CALL_SID, e.call_sid)
        end
    end)

    it("never reports spoken text, <Sip> credentials or a stream URL", function()
        local run = H.run({ responses = { table.concat({
            "<Response><Say>my pin is 4321</Say>",
            '<Dial><Sip username="u1" password="hunter2">sip:a@pbx.example.com</Sip></Dial>',
            '<Stream url="wss://ai.example.com/s?token=tok123"/>',
            "</Response>" }) } })
        local all = H.everything(run)
        for _, secret in ipairs({ "4321\"", "hunter2", "tok123" }) do
            for _, e in ipairs(run.events) do
                assert.is_false(contains(e.body, secret))
            end
        end
        assert.is_false(contains(all, "hunter2"))
    end)

    it("completion is reported once, with the K2 status", function()
        local run = H.run({ responses = { SAY } })
        local done = one(run, "call.completed").detail
        assert.are.equal("completed", done.status)
        assert.are.equal("NORMAL_CLEARING", done.hangup_cause)
        assert.is_nil(done.ended_by)
    end)

    it("the engine sends no status callback: only instruction fetches leave it", function()
        local run = H.run({ responses = { SAY } })
        assert.are.equal(1, #run.requests)
        assert.is_false(contains(H.everything(run), "/status"))
        assert.is_nil(run.rec.set_map.status_callback)
        local rest = H.run({ mode = "rest", responses = { SAY } })
        assert.are.equal(1, #rest.requests)
        assert.is_nil(rest.rec.set_map.status_callback)
    end)
end)

-- ===========================================================================
-- Item 7: <Play> and waitUrl
-- ===========================================================================
describe("<Play> of a URL", function()
    local WAV = "RIFF\36\0\0\0WAVEfmt " .. string.rep("\0", 64)

    it("is fetched by the engine (checked, pinned, capped) and played from the tmpfs cache", function()
        local run = H.run({ responses = { "<Response><Play>https://cdn.example.com/a/hello.wav</Play></Response>", WAV } })
        local media = run.requests[2]
        assert.are.equal("GET", media.method)
        assert.are.equal("https://cdn.example.com/a/hello.wav", media.url)
        assert.are.equal("cdn.example.com:443:" .. H.PUBLIC_IP, media.resolve)
        assert.is_true(contains(media.config, "max-filesize = 5242880"))
        assert.is_nil(H.header(media, "X-Crag-Signature"))
        local played = H.executes_of(run, "playback")[1]
        assert.matches("^/dev/shm/pv/media/%x+%.wav$", played)
        assert.is_not_nil(run.files[played])
    end)

    it("plays a cached file without fetching again, and recognises MP3", function()
        local first = H.run({ responses = { "<Response><Play>https://cdn.example.com/a.mp3</Play></Response>",
                                            "ID3\4\0\0\0\0\0\0audio" } })
        local path = H.executes_of(first, "playback")[1]
        assert.matches("%.mp3$", path)
        local again = H.run({ files = { [path] = "ID3" }, responses = {
            '<Response><Play loop="2">https://cdn.example.com/a.mp3</Play></Response>' } })
        assert.are.equal(1, #again.requests)
        assert.are.same({ path, path }, H.executes_of(again, "playback"))
    end)

    it("refuses what is not audio, a private host, a file path and plain http", function()
        local run = H.run({ dns = { ["lan.example.com"] = { "10.0.0.9" } }, responses = { table.concat({
            "<Response>",
            "<Play>https://cdn.example.com/page.html</Play>",
            "<Play>https://lan.example.com/a.wav</Play>",
            "<Play>/usr/local/freeswitch/conf/freeswitch.xml</Play>",
            "<Play>http://cdn.example.com/a.wav</Play>",
            "<Play>file_string://a!b</Play>",
            "<Play>https://cdn.example.com/${uuid}.wav</Play>",
            "</Response>" }), "<html>hello</html>" } })
        assert.are.equal(0, #H.executes_of(run, "playback"))
        assert.are.equal(2, #run.requests)
        for path in pairs(run.files) do
            assert.is_false(contains(path, "/media/"))
        end
    end)

    it("waitUrl hold music is the same cached local file, else silence", function()
        local run = H.run({ responses = {
            '<Response><Enqueue waitUrl="https://cdn.example.com/hold.wav">support</Enqueue></Response>', WAV } })
        assert.matches("^fifo_7_support in undef /dev/shm/pv/media/%x+%.wav$", H.executes_of(run, "fifo")[1])
        local silent = H.run({ responses = {
            '<Response><Enqueue waitUrl="/etc/passwd undef x">support</Enqueue></Response>' } })
        assert.are.equal("fifo_7_support in undef silence_stream://-1", H.executes_of(silent, "fifo")[1])
        local conf = H.run({ responses = {
            '<Response><Conference waitUrl="local_stream://moh">Room A</Conference></Response>' } })
        assert.are.equal("silence_stream://-1", conf.rec.set_map.conference_moh_sound)
        assert.are.equal("conf_7_room_a@default+flags{speak}", H.executes_of(conf, "conference")[1])
    end)
end)

-- ===========================================================================
-- Item 8: <Gather>
-- ===========================================================================
describe("<Gather>", function()
    local PROMPT = '<Response><Gather numDigits="4"><Say voice="alice">Enter your code</Say><Say>or hold</Say></Gather><Say>Goodbye</Say></Response>'

    it("a key press stops the prompt and is the first digit (barge-in)", function()
        local run = H.run({ responses = { PROMPT, SAY }, keys = { "1" }, digits = { "234" } })
        local sets = H.executes_of(run, "set")
        assert.is_true(contains(table.concat(sets, ";"), "playback_terminators=1234567890*#"))
        assert.are.equal("playback_terminators=none", sets[#sets])
        -- the second prompt is skipped once a key was pressed
        assert.are.same({ "tts_commandline|alice|Enter your code", "tts_commandline|slt|Hello" },
            H.executes_of(run, "speak"))
        assert.are.equal(3, run.rec.get_digits[1].max)
        assert.is_true(contains(run.requests[2].body, "Digits=1234"))
    end)

    it("nested <Say> uses the engine's voice, not a hard-coded one", function()
        local run = H.run({ responses = { PROMPT }, digits = { "" } })
        local speaks = H.executes_of(run, "speak")
        assert.are.equal("tts_commandline|alice|Enter your code", speaks[1])
        assert.are.equal("tts_commandline|slt|or hold", speaks[2])
        assert.is_false(contains(table.concat(speaks, ";"), "flite|kal"))
    end)

    it("without `action` the digits are posted to the current document URL", function()
        local run = H.run({ responses = { '<Response><Gather numDigits="1"/></Response>', SAY }, digits = { "7" } })
        assert.are.equal("https://hooks.example.com/voice", run.requests[2].url)
        assert.is_true(contains(run.requests[2].body, "Digits=7"))
        assert.are.equal("action", H.events_of(run, "fetch")[2].detail.purpose)
        assert.is_nil(run.rec.set_map.gathered_digits)
    end)

    it("defaults: any number of digits, 5 s, finish on #", function()
        local run = H.run({ responses = { "<Response><Gather/></Response>" } })
        assert.are.same({ max = 128, terminators = "#", timeout = 5000, interdigit = 5000 }, run.rec.get_digits[1])
    end)

    it("no input falls through to the next instruction; actionOnEmptyResult posts anyway", function()
        local run = H.run({ responses = { PROMPT } })
        assert.are.equal(1, #run.requests)
        local speaks = H.executes_of(run, "speak")
        assert.are.equal("tts_commandline|slt|Goodbye", speaks[#speaks])
        assert.are.equal("no_input", H.events_of(run, "verb.done")[1].detail.result)
        local empty = H.run({ responses = { '<Response><Gather actionOnEmptyResult="true" action="/empty"/></Response>', SAY } })
        assert.are.equal("https://hooks.example.com/empty", empty.requests[2].url)
        assert.is_true(contains(empty.requests[2].body, "Digits=&"))
    end)

    it("the finish key as the first key ends the gather with no digits", function()
        local run = H.run({ responses = { PROMPT }, keys = { "#" } })
        assert.is_nil(run.rec.get_digits)
        assert.are.equal(1, #run.requests)
    end)

    it("finishOnKey, numDigits and timeout are validated values", function()
        local run = H.run({ responses = {
            '<Response><Gather numDigits="1" finishOnKey="#,x=1" timeout="99999"><Say>Press ${customer_id}</Say><Play>/etc/passwd</Play><Say>Press one</Say></Gather></Response>' } })
        assert.are.same({ "tts_commandline|slt|Press one" }, H.executes_of(run, "speak"))
        assert.are.equal(0, #H.executes_of(run, "playback"))
        assert.are.equal("#", run.rec.get_digits[1].terminators)
        assert.are.equal(120000, run.rec.get_digits[1].timeout)
    end)

    it("a failed action fetch ends the call instead of running on", function()
        local run = H.run({ responses = { PROMPT }, digits = { "12" } })
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        local speaks = H.executes_of(run, "speak")
        assert.is_false(contains(table.concat(speaks, ";"), "Goodbye"))
        assert.are.equal("error", one(run, "call.completed").detail.ended_by)
    end)
end)

-- ===========================================================================
-- Items 9 and 10: <Dial>
-- ===========================================================================
describe("<Dial>", function()
    local DIAL = "<Response><Dial>+1 (212) 555-0142</Dial></Response>"

    it("the leg is a child call: its own UUID, SID, limit, CDR and events", function()
        local run = H.run({ responses = { DIAL } })
        assert.are.equal(1, #run.rec.bridges)
        local b = run.rec.bridges[1]
        assert.matches("}sofia/external/2125550142@10%.0%.0%.1:5060$", b)
        local leg_uuid = b:match("origination_uuid=([%x%-]+)")
        local leg_sid = "CA" .. leg_uuid:gsub("-", "")
        for _, part in ipairs({
            "pv_call_sid=" .. leg_sid, "pv_parent_call_sid=" .. H.CALL_SID, "pv_parent_uuid=" .. H.UUID,
            "pv_direction=outbound-dial", "product_type=api", "customer_id=7", "force_process_cdr=true",
            "execute_on_originate='limit hash pv pv_7 -1'", "execute_on_ring='lua pv_leg.lua ringing'",
            "execute_on_answer_1='sched_hangup +3600 ALLOTTED_TIMEOUT'",
            "execute_on_answer_2='lua pv_leg.lua answered'",
            "origination_caller_id_number=6175550100", "sip_h_X-Carrier=primary",
        }) do
            assert.is_true(contains(b, part))
        end
        local init = H.events_of(run, "call.initiated")[2]
        assert.are.equal(leg_sid, init.call_sid)
        assert.are.equal("outbound-dial", init.detail.direction)
        assert.are.equal(H.CALL_SID, init.detail.parent_call_sid)
        assert.are.equal("+12125550142", init.detail.to)
        assert.are.equal("6175550100", init.detail.from)
        local done = H.events_of(run, "call.completed")[1]
        assert.are.equal(leg_sid, done.call_sid)
        assert.are.equal("completed", done.detail.status)
        assert.is_true(done.detail.billsec > 0)
        assert.are.equal(H.CALL_SID, H.events_of(run, "call.completed")[2].call_sid)
    end)

    it("the caller hears ringback while the far end rings", function()
        local run = H.run({ responses = { DIAL } })
        assert.are.equal("%(2000,4000,440,480)", run.rec.set_map.ringback)
        assert.are.equal("%(2000,4000,440,480)", run.rec.set_map.transfer_ringback)
        assert.are.equal("false", run.rec.set_map.hangup_after_bridge)
        assert.are.equal(1, run.rec.answered)
    end)

    it("answerOnBridge keeps the caller ringing until the far end answers", function()
        local run = H.run({ responses = { '<Response><Dial answerOnBridge="true">2125550142</Dial></Response>' },
                            bridge = { { disposition = "NO_ANSWER" } } })
        assert.are.equal(0, run.rec.answered)
        assert.are.equal("no-answer", H.events_of(run, "call.completed")[1].detail.status)
        local parent = H.events_of(run, "call.completed")[2].detail
        assert.are.equal(0, parent.billsec)
        local ok = H.run({ responses = { '<Response><Dial answerOnBridge="true">2125550142</Dial></Response>' },
                           bridge = { { disposition = "SUCCESS", answers_parent = true } } })
        assert.is_not_nil(ok.rec.set_map.pv_answered_ms)
        assert.are.equal("completed", H.events_of(ok, "call.completed")[2].detail.status)
    end)

    it("timeLimit and the balance both bound the leg; hangupOnStar sets the key", function()
        local run = H.run({ responses = { '<Response><Dial timeLimit="120" hangupOnStar="true" timeout="20">2125550142</Dial></Response>' } })
        assert.is_true(contains(run.rec.bridges[1], "execute_on_answer_1='sched_hangup +120 ALLOTTED_TIMEOUT'"))
        assert.is_true(contains(run.rec.bridges[1], "call_timeout=20,"))
        assert.are.equal("*", run.rec.set_map.bridge_terminate_key)
        local poor = H.run({ db = { pv_call_seconds = 45 },
            responses = { '<Response><Dial timeLimit="120">2125550142</Dial></Response>' } })
        assert.is_true(contains(poor.rec.bridges[1], "sched_hangup +45 ALLOTTED_TIMEOUT"))
        assert.are.equal("+12125550142", poor.db.last_call_seconds.destination)
        assert.are.equal("", H.run({ responses = { DIAL } }).rec.set_map.bridge_terminate_key)
    end)

    it("no balance for the destination, or an unreadable balance: the leg is not dialed", function()
        local zero = H.run({ db = { pv_call_seconds = 0 }, responses = { DIAL } })
        assert.are.equal(0, #zero.rec.bridges)
        assert.are.equal("insufficient_balance", one(zero, "refused").detail.code)
        local down = H.run({ db = { pv_unavailable = { pv_max_call_seconds = true } }, responses = { DIAL } })
        assert.are.equal(0, #down.rec.bridges)
        assert.are.equal("limits_unavailable", one(down, "refused").detail.code)
    end)

    it("a leg counts against the concurrent-call limit and is refused at it", function()
        local full = H.run({ limit_usage = 5, responses = { DIAL } })
        assert.are.equal(0, #full.rec.bridges)
        assert.are.equal("concurrency_limit", one(full, "refused").detail.code)
        local blind = H.run({ responses = { DIAL }, api = (function()
            local asked = 0
            return function(line)
                if line:match("^limit_usage") then
                    asked = asked + 1
                    if asked > 1 then return "" end
                end
            end
        end)() })
        assert.are.equal(0, #blind.rec.bridges)
        assert.are.equal("limits_unavailable", one(blind, "refused").detail.code)
    end)

    it("emergency and service numbers are never dialed", function()
        local run = H.run({ number = { international_enabled = true }, responses = { table.concat({
            "<Response><Dial>", "<Number>911</Number>", "<Number>+1911</Number>", "<Number>933</Number>",
            "<Number>411</Number>", "<Number>+911</Number>", "</Dial></Response>" }) } })
        assert.are.equal(0, #run.rec.bridges)
        local refused = H.events_of(run, "refused")
        assert.are.equal(5, #refused)
        for _, r in ipairs(refused) do
            assert.are.equal("emergency_not_supported", r.detail.code)
        end
    end)

    it("applies the destination policy and refuses injected targets", function()
        local run = H.run({ responses = { table.concat({
            "<Response><Dial>",
            "<Number>19005550100</Number>", "<Number>18765550100</Number>", "<Number>+442071234567</Number>",
            "<Number>2125550142,sofia/external/19005550100@10.0.0.1</Number>",
            "<Number>2125550143|loopback/9196/default</Number>",
            "<Number>${destination_number}</Number>", "<Number>[leg_timeout=1]2125550144</Number>",
            "<Number>2125550142</Number>",
            "</Dial></Response>" }) } })
        assert.are.equal(1, #run.rec.bridges)
        assert.matches("}sofia/external/2125550142@", run.rec.bridges[1])
        assert.are.equal(7, #H.events_of(run, "refused"))
        local intl = H.run({ number = { international_enabled = true },
                             responses = { "<Response><Dial>+442071234567</Dial></Response>" } })
        assert.matches("}sofia/external/442071234567@10%.0%.0%.1:5060$", intl.rec.bridges[1])
    end)

    it("targets ring one after another until one answers", function()
        local run = H.run({ responses = { "<Response><Dial><Number>2125550142</Number><Number>2125550143</Number><Number>2125550144</Number></Dial></Response>" },
                            bridge = { { disposition = "USER_BUSY" }, { disposition = "SUCCESS" } } })
        assert.are.equal(2, #run.rec.bridges)
        local legs = H.events_of(run, "call.completed")
        assert.are.equal("busy", legs[1].detail.status)
        assert.are.equal("completed", legs[2].detail.status)
        assert.is_true(legs[1].call_sid ~= legs[2].call_sid)
        for _, b in ipairs(run.rec.bridges) do
            assert.are.equal(1, select(2, b:gsub("sofia/external/", "")))
            assert.is_false(contains(b, "|"))
        end
    end)

    it("callerId must be a number the customer owns", function()
        local OWN = { owned_numbers = { ["7:6175550199"] = true } }
        local owned = H.run({ db = OWN, responses = { '<Response><Dial callerId="+16175550199">2125550142</Dial></Response>' } })
        assert.is_true(contains(owned.rec.bridges[1], "origination_caller_id_number=6175550199,"))
        for _, cid in ipairs({ "+12025550111", "6175550199,x=${uuid}", "" }) do
            local run = H.run({ db = { owned_numbers = OWN.owned_numbers },
                responses = { '<Response><Dial callerId="' .. cid .. '">2125550142</Dial></Response>' } })
            assert.is_true(contains(run.rec.bridges[1], "origination_caller_id_number=6175550100,"))
        end
        local down = H.run({ db = { owned_numbers = OWN.owned_numbers, owns_unavailable = true },
            responses = { '<Response><Dial callerId="+16175550199">2125550142</Dial></Response>' } })
        assert.is_true(contains(down.rec.bridges[1], "origination_caller_id_number=6175550100,"))
    end)

    it("a peer-supplied Call-ID cannot break out of the variable block", function()
        local run = H.run({ responses = { DIAL }, vars = { sip_call_id = "abc}sofia/external/19005550100@10.0.0.1,x={y" } })
        local b = run.rec.bridges[1]
        assert.are.equal(1, select(2, b:gsub("{", "")))
        assert.are.equal(1, select(2, b:gsub("}", "")))
        assert.are.equal(1, select(2, b:gsub("sofia/external/", "")))
    end)

    it("posts the result to `action`, and a failed action fetch ends the call", function()
        local run = H.run({ responses = { '<Response><Dial action="/after">2125550142</Dial><Say>not reached</Say></Response>', SAY },
                            bridge = { { disposition = "NO_ANSWER" } } })
        local body = run.requests[2].body
        assert.are.equal("https://hooks.example.com/after", run.requests[2].url)
        assert.is_true(contains(body, "DialCallStatus=no-answer"))
        assert.is_true(contains(body, "DialCallDuration=0"))
        assert.is_true(contains(body, "DialCallSid=CA"))
        assert.are.same({ "tts_commandline|slt|Hello" }, H.executes_of(run, "speak"))
        local dead = H.run({ responses = { '<Response><Dial action="/after">2125550142</Dial><Say>not reached</Say></Response>' } })
        assert.are.same({ "tts_commandline|slt|We're sorry, this call can't be completed right now." },
            H.executes_of(dead, "speak"))
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", dead.rec.hangups[1])
    end)

    it("without `action` the document continues after the leg ends", function()
        local run = H.run({ responses = { "<Response><Dial>2125550142</Dial><Say>Still here</Say></Response>" } })
        assert.are.same({ "tts_commandline|slt|Still here" }, H.executes_of(run, "speak"))
    end)

    it("<Sip> is off unless PV_SIP_DIAL_ENABLED=true", function()
        local doc = "<Response><Dial><Sip>sip:agent@pbx.example.com:5080</Sip></Dial></Response>"
        for _, env in ipairs({ {}, { PV_SIP_DIAL_ENABLED = "false" }, { PV_SIP_DIAL_ENABLED = "1" },
                               { PV_SIP_DIAL_ENABLED = "TRUE" } }) do
            local run = H.run({ env = env, responses = { doc } })
            assert.are.equal(0, #run.rec.bridges)
            local refused = one(run, "refused")
            assert.are.equal("destination", refused.detail.what)
            assert.are.equal("sip_dial_disabled", refused.detail.code)
        end
    end)

    it("with the flag: a public sip:user@host only, and never with credentials", function()
        local run = H.run({ env = { PV_SIP_DIAL_ENABLED = "true" }, responses = { table.concat({
            "<Response><Dial>",
            "<Sip>sip:a@127.0.0.1:5080</Sip>", "<Sip>sip:a@10.0.0.1</Sip>", "<Sip>sip:a@203.0.113.5</Sip>",
            "<Sip>sip:a@169.254.169.254</Sip>", "<Sip>sip:a@customer_7.voiceplatform.local</Sip>",
            "<Sip>sip:a@pbx.example.com;transport=tcp</Sip>",
            '<Sip username="user1" password="p4ss-word">sip:a@pbx.example.com</Sip>',
            "<Sip>sip:agent@pbx.example.com:5080</Sip>",
            "</Dial></Response>" }) } })
        assert.are.equal(1, #run.rec.bridges)
        assert.matches("}sofia/external/sip:agent@pbx%.example%.com:5080$", run.rec.bridges[1])
        local all = H.everything(run)
        assert.is_false(contains(all, "p4ss-word"))
        assert.is_false(contains(all, "sip_auth_password"))
        assert.is_false(contains(all, "sip_auth_username"))
    end)

    it("<Client> is a plain identity on the customer's own domain", function()
        local run = H.run({ responses = { table.concat({
            "<Response><Dial>", "<Client>alice.smith</Client>",
            "<Client>bob,sofia/external/x@evil.example</Client>",
            "<Client>carol@customer_8.voiceplatform.local</Client>", "</Dial></Response>" }) },
            bridge = { { disposition = "SUCCESS" } } })
        assert.are.equal(1, #run.rec.bridges)
        assert.matches("}verto%.rtc/alice%.smith@customer_7%.voiceplatform%.local$", run.rec.bridges[1])
    end)
end)

-- ===========================================================================
-- Item 11: live commands
-- ===========================================================================
describe("live commands (pv_control)", function()
    local function redirect(url, method)
        return { id = "1", command = "redirect", args = H.json.encode({ url = url, method = method }) }
    end

    it("takes the command queued for this channel and runs the new document", function()
        local run = H.run({ mode = "reenter", db = { pv_commands = { redirect("https://hooks.example.com/new", "POST") },
                                                    pv_number = H.number() }, responses = { SAY } })
        assert.are.equal(H.UUID, run.db.last_command_uuid)
        assert.are.equal("https://hooks.example.com/new", run.requests[1].url)
        assert.are.equal("redirect", one(run, "fetch").detail.purpose)
        assert.are.equal(1, #H.executes_of(run, "speak"))
        assert.are.equal(0, #H.executes_of(run, "limit"))
        assert.are.equal(0, #H.events_of(run, "call.initiated"))
        assert.are.equal("NORMAL_CLEARING", run.rec.hangups[1])
        assert.is_true(contains(run.requests[1].body, "CallSid=" .. H.CALL_SID))
        assert.is_true(contains(run.requests[1].body, "Direction=inbound"))
    end)

    it("works for an API-placed call and honours GET", function()
        local run = H.run({ mode = "reenter", vars = { pv_mode = "rest", pv_direction = "outbound-api" },
            db = { pv_commands = { redirect("https://hooks.example.com/new", "GET") }, pv_call = H.call() },
            responses = { SAY } })
        assert.are.equal("GET", run.requests[1].method)
        assert.is_true(contains(run.requests[1].url, "Direction=outbound-api"))
    end)

    it("the redirect URL gets the run-time URL check again", function()
        local run = H.run({ mode = "reenter", dns = { ["hooks.example.com"] = { "10.0.0.5" } },
            db = { pv_commands = { redirect("https://hooks.example.com/new") } }, responses = { SAY } })
        assert.are.equal(0, #run.requests)
        assert.are.equal("url_not_allowed", one(run, "refused").detail.code)
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
    end)

    it("no command, an unknown command or an unreadable queue ends the call", function()
        for _, db in ipairs({
            {},
            { pv_commands = { { id = "1", command = "explode", args = "{}" } } },
            { pv_commands = { { id = "1", command = "redirect", args = "not json" } } },
            { pv_unavailable = { pv_take_command = true } },
        }) do
            local run = H.run({ mode = "reenter", db = db, responses = { SAY } })
            assert.are.equal(0, #run.requests)
            assert.are.equal("NORMAL_TEMPORARY_FAILURE", run.rec.hangups[1])
        end
    end)

    it("a channel that is not a Programmable Voice call is hung up and reports nothing", function()
        for _, vars in ipairs({ { pv_call_sid = false }, { pv_call_sid = "CA" .. string.rep("9", 32) },
                                { pv_customer_id = false }, { pv_mode = "other" } }) do
            local run = H.run({ mode = "reenter", vars = vars,
                db = { pv_commands = { redirect("https://hooks.example.com/new") } }, responses = { SAY } })
            assert.are.equal("CALL_REJECTED", run.rec.hangups[1])
            assert.are.equal(0, #run.requests)
            assert.are.equal(0, #run.events)
        end
    end)

    it("the script that loses the channel to a command leaves it alone", function()
        -- The transfer makes the session not ready while the channel is in
        -- CS_ROUTING: no hang-up, no completion event, no further fetch.
        local run = H.run({ responses = { "<Response><Pause length='30'/><Say>later</Say></Response>" },
            ready = function(r) return index_of(r, "sleep") == nil end, state = "CS_ROUTING" })
        assert.are.equal(0, #run.rec.hangups)
        assert.are.equal(0, #H.events_of(run, "call.completed"))
        assert.are.equal(0, #H.executes_of(run, "speak"))
        assert.are.equal(1, #run.requests)
    end)

    it("the same during a <Dial>: no action fetch after the transfer", function()
        local run = H.run({ responses = { '<Response><Dial action="/after">2125550142</Dial></Response>' },
            ready = function(r) return #r.rec.bridges == 0 end, state = "CS_ROUTING" })
        assert.are.equal(1, #run.requests)
        assert.are.equal(0, #run.rec.hangups)
        assert.are.equal(H.CALL_SID ~= nil, true)
        for _, e in ipairs(H.events_of(run, "call.completed")) do
            assert.is_true(e.call_sid ~= H.CALL_SID)
        end
    end)
end)

-- ===========================================================================
-- Item 12: <Connect><Stream>
-- ===========================================================================
describe("<Connect><Stream>", function()
    local DOC = '<Response><Connect><Stream url="wss://ai.example.com/s?token=tok123"/></Connect><Say>After</Say></Response>'
    local function ev(kind) return { headers = { ["Unique-ID"] = H.UUID, ["Event-Subclass"] = "mod_audio_stream::" .. kind } } end

    local function stream_calls(run)
        local out = {}
        for _, c in ipairs(run.fw.api_calls) do
            if tostring(c.args):match("^uuid_audio_stream") then out[#out + 1] = c.args end
        end
        return out
    end

    it("ends when the WebSocket peer goes away, and the document continues", function()
        local run = H.run({ responses = { DOC }, consumer_events = { ev("connect"), ev("disconnect") } })
        local calls = stream_calls(run)
        assert.are.equal("uuid_audio_stream " .. H.UUID .. " start wss://ai.example.com/s?token=tok123 mono 8000", calls[1])
        assert.are.equal("uuid_audio_stream " .. H.UUID .. " stop", calls[2])
        assert.are.same({ "tts_commandline|slt|After" }, H.executes_of(run, "speak"))
        assert.are.equal("stream_ended", H.events_of(run, "verb.done")[1].detail.result)
        assert.is_true(#H.executes_of(run, "sleep") <= 2)
    end)

    it("never leaves an open silent call when the peer does not connect", function()
        local run = H.run({ responses = { DOC } })
        assert.are.equal(10, #H.executes_of(run, "sleep"))
        assert.are.equal("connect_timeout", H.events_of(run, "verb.done")[1].detail.result)
        assert.are.equal("uuid_audio_stream " .. H.UUID .. " stop", stream_calls(run)[2])
        assert.are.equal(1, #H.executes_of(run, "speak"))
        local err = H.run({ responses = { DOC }, consumer_events = { ev("error") } })
        assert.are.equal("connect_failed", H.events_of(err, "verb.done")[1].detail.result)
    end)

    it("ignores stream events of other calls", function()
        local other = { headers = { ["Unique-ID"] = "another-call", ["Event-Subclass"] = "mod_audio_stream::disconnect" } }
        local run = H.run({ responses = { DOC }, consumer_events = { ev("connect"), other, other, ev("disconnect") } })
        assert.are.equal("stream_ended", H.events_of(run, "verb.done")[1].detail.result)
    end)

    it("is not started without the module, with a bad URL or toward a private host", function()
        local absent = H.run({ responses = { DOC },
            api = function(line) if line:match("^module_exists") then return "false" end end })
        assert.are.equal(0, #stream_calls(absent))
        assert.are.equal(1, #H.executes_of(absent, "speak"))
        local bad = H.run({ responses = { '<Response><Stream url="wss://ai.example.com/s mono 16000 extra"/></Response>' } })
        assert.are.equal(0, #stream_calls(bad))
        local private = H.run({ dns = { ["ai.example.com"] = { "10.0.0.8" } }, responses = { DOC } })
        assert.are.equal(0, #stream_calls(private))
        assert.are.equal("url_not_allowed", one(private, "refused").detail.code)
        local plain = H.run({ responses = { '<Response><Stream url="ws://ai.example.com/s"/></Response>' } })
        assert.are.equal(0, #stream_calls(plain))
    end)

    it("a hosted flow may stream to the platform API base; the URL is never logged", function()
        local url = "ws://127.0.0.1:8088/ws/ai-agent?agent=12&k=ingest-secret-for-tests-0123456789abcdef"
        local run = H.run({ number = { voice_url = "http://127.0.0.1:8088/ivr/webhook/ai-agent/12" },
            responses = { '<Response><Connect><Stream url="' .. url:gsub("&", "&amp;") .. '"/></Connect></Response>' },
            consumer_events = { ev("connect"), ev("disconnect") } })
        assert.are.equal("uuid_audio_stream " .. H.UUID .. " start " .. url .. " mono 8000", stream_calls(run)[1])
        for _, l in ipairs(run.logs) do
            assert.is_false(contains(l, "ws/ai-agent"))
            assert.is_false(contains(l, "ingest-secret"))
        end
        for _, e in ipairs(run.events) do
            assert.is_false(contains(e.body, "ingest-secret"))
        end
    end)
end)

-- ===========================================================================
-- Item 13: recordings
-- ===========================================================================
describe("recordings", function()
    local REC = '<Response><Record maxLength="30" action="/recorded"/></Response>'

    local function job(run)
        for path, text in pairs(run.files) do
            if path:match("%.job$") then return path, H.json.decode(text) end
        end
    end

    it("<Record> writes to the tmpfs spool, queues the upload and reports the recording", function()
        local run = H.run({ responses = { REC, SAY } })
        local data = H.executes_of(run, "record")[1]
        local path, id = data:match("^(/dev/shm/pv/rec/([%x%-]+)%.wav) 30 200 5$")
        assert.is_not_nil(path)
        local job_path, entry = job(run)
        assert.are.equal("/dev/shm/pv/rec/" .. id .. ".job", job_path)
        assert.are.equal(id, entry.recording_uuid)
        assert.are.equal(7, entry.customer_id)
        assert.are.equal(H.CALL_SID, entry.call_sid)
        assert.are.equal(1000, entry.duration_ms)
        assert.are.equal("record", entry.source)
        assert.are.same({ recording_uuid = id, seconds = 1, channels = 1, source = "record" },
            one(run, "recording").detail)
        local launched
        for _, c in ipairs(run.fw.api_calls) do
            if c.args == "luarun pv_rec_upload.lua " .. id then launched = true end
        end
        assert.is_true(launched)
    end)

    it("the customer gets the recording id, never a path or a URL", function()
        local run = H.run({ responses = { REC, SAY } })
        local body = run.requests[2].body
        assert.is_true(contains(body, "RecordingSid="))
        assert.is_true(contains(body, "RecordingDuration=1"))
        assert.is_false(contains(body, "RecordingUrl"))
        assert.is_false(contains(body, "shm"))
        assert.is_false(contains(body, "spool"))
        for _, e in ipairs(run.events) do
            assert.is_false(contains(e.body, "/dev/shm"))
        end
        assert.is_nil(run.rec.set_map.RecordingUrl)
    end)

    it("the length is capped and finishOnKey is one key", function()
        local run = H.run({ responses = { '<Response><Record maxLength="999999" finishOnKey="#,record_stereo=true"/></Response>' } })
        assert.matches(" 3600 200 5$", H.executes_of(run, "record")[1])
        assert.is_true(contains(table.concat(H.executes_of(run, "set"), ";"), "playback_terminators=#;"))
        local short = H.run({ env = { PV_RECORD_MAX_SECONDS = "120" }, responses = { "<Response><Record/></Response>" } })
        assert.matches(" 120 200 5$", H.executes_of(short, "record")[1])
    end)

    it("refuses to record when the spool is not a tmpfs or has no room", function()
        for _, stat in ipairs({ "ext2/ext3 99999999 4096\n", "tmpfs 100 4096\n", "" }) do
            local run = H.run({ stat = stat, responses = { REC, SAY } })
            assert.are.equal(0, #H.executes_of(run, "record"))
            local refused = one(run, "refused")
            assert.are.equal("limit", refused.detail.what)
            assert.are.equal("recording_unavailable", refused.detail.code)
            assert.are.equal(0, #H.events_of(run, "recording"))
        end
    end)

    it("an empty recording is discarded and not reported", function()
        local run = H.run({ record = { bytes = 44, ms = 0 }, responses = { REC, SAY } })
        assert.are.equal(0, #H.events_of(run, "recording"))
        assert.is_nil(job(run))
        for path in pairs(run.files) do
            assert.is_false(contains(path, "/rec/"))
        end
    end)

    it("<Dial record> records the bridge with a hard limit and reports it", function()
        local run = H.run({ responses = { '<Response><Dial record="record-from-answer-dual" action="/after">2125550142</Dial></Response>', SAY } })
        local start = H.executes_of(run, "record_session")[1]
        local path = start:match("^(/dev/shm/pv/rec/[%x%-]+%.wav) %+3600$")
        assert.is_not_nil(path)
        assert.are.equal(path, H.executes_of(run, "stop_record_session")[1])
        assert.is_true(contains(table.concat(H.executes_of(run, "set"), ";"), "RECORD_STEREO=true"))
        local event = one(run, "recording").detail
        assert.are.equal("dial", event.source)
        assert.are.equal(2, event.channels)
        local _, entry = job(run)
        assert.are.equal("call", entry.kind)
        assert.is_true(contains(run.requests[2].body, "RecordingSid=" .. event.recording_uuid))
        assert.is_false(contains(run.requests[2].body, "RecordingUrl"))
    end)

    it("the conference `record` attribute does not write audio anywhere", function()
        local run = H.run({ responses = { '<Response><Conference record="record-from-start">Room A</Conference></Response>' } })
        assert.is_nil(run.rec.set_map.conference_auto_record)
        assert.are.equal(0, #H.events_of(run, "recording"))
    end)
end)

-- ===========================================================================
-- Remaining instructions and the sanitizer gate
-- ===========================================================================
describe("customer text never reaches FreeSWITCH unchecked", function()
    it("<Say>: variables, separators and control characters are refused; layout is folded", function()
        local run = H.run({ responses = { table.concat({
            "<Response>",
            "<Say>Your secret is ${webhook_signing_secret}</Say>",
            "<Say>a|b</Say>",
            "<Say>{origination_caller_id_number=1}x</Say>",
            '<Say voice="x|y">Hi</Say>',
            "<Say>Line one.\n      Line two.</Say>",
            "</Response>" }) } })
        assert.are.same({ "tts_commandline|slt|Hi", "tts_commandline|slt|Line one. Line two." },
            H.executes_of(run, "speak"))
        for _, e in ipairs(run.rec.executes) do
            assert.is_false(contains(tostring(e.data), "${"))
        end
    end)

    it("<Hangup reason> is a mapped reason or a cause name", function()
        assert.are.equal("NORMAL_CLEARING",
            H.run({ responses = { '<Response><Hangup reason="USER_BUSY ${x}"/></Response>' } }).rec.hangups[1])
        assert.are.equal("USER_BUSY",
            H.run({ responses = { '<Response><Hangup reason="busy"/></Response>' } }).rec.hangups[1])
    end)

    it("numeric attributes are clamped integers", function()
        local run = H.run({ responses = { '<Response><Pause length="99999"/><Pause length="x"/></Response>' } })
        assert.are.same({ "600000", "1000" }, H.executes_of(run, "sleep"))
    end)

    it("redirects are bounded", function()
        local loop = "<Response><Redirect>https://hooks.example.com/voice</Redirect></Response>"
        local responses = {}
        for i = 1, 30 do responses[i] = loop end
        local run = H.run({ responses = responses })
        assert.are.equal(11, #run.requests)
        assert.are.equal("too_many_redirects", one(run, "refused").detail.code)
    end)

    it("an unknown instruction is skipped and reported", function()
        local run = H.run({ responses = { "<Response><Fax/><Say>Hello</Say></Response>" } })
        assert.are.equal("unknown_instruction", H.events_of(run, "verb.done")[1].detail.result)
        assert.are.equal(1, #H.executes_of(run, "speak"))
    end)
end)

describe("the engine refuses to run without its libraries", function()
    it("hangs up when the database client is missing", function()
        local fwmock = require("mocks.freeswitch_mock")
        local sessmock = require("mocks.session_mock")
        local fw = fwmock.new()
        local session, rec = sessmock.new({ vars = { uuid = H.UUID, pv_call_sid = H.CALL_SID, pv_customer_id = "7",
                                                     pv_mode = "inbound" } })
        helpers.run_script(helpers.scripts_dir .. "pv_reenter.lua", {
            env = {}, freeswitch = fw, session = session, modules = {},
        })
        assert.are.equal("NORMAL_TEMPORARY_FAILURE", rec.hangups[1])
        assert.are.equal(0, #rec.executes)
    end)
end)
