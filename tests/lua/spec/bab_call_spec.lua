-- Build-a-Bot call scripts end to end, headless (docs/BUILD_A_BOT_ENGINE.md):
-- inbound_router.lua -> handlers/bot.lua, bab_test.lua and bab_originate.lua,
-- with lib/bab_call.lua and lib/bab.lua as shipped. The conversation helper
-- and the audio module are scripted (as the reference's converse_test.py
-- does): starting the helper writes its heartbeat, starting the audio leg
-- writes the helper's result, in a real temporary BAB_DIR. Nothing reaches a
-- network: curl and `date` are stand-ins.

local helpers = require("helpers")
local fwmock = require("mocks.freeswitch_mock")
local dbmock = require("mocks.db_mock")

local SCRIPTS = helpers.scripts_dir
local CONV = "15286521-27ee-4aca-9b28-c45b049decf9"
local SECRET = "ingest-secret-for-tests-0000000000000000"
local BOT_DID = "+16175550100"

local json = assert(loadfile(SCRIPTS .. "lib/json.lua"))()
local bab = assert(loadfile(SCRIPTS .. "lib/bab.lua"))()

local function json_text(t)
    return bab.json_encode(t)
end

local function plan_doc(over)
    local p = {
        plan_version = 1, bot_id = 12, version = 3, customer_id = 1, mold = "receptionist",
        direction = "inbound", language = "en-US", voice = "Kore", instructions = "Be brief.",
        greeting = "Hi", confirm_before_routing = false, allow_interrupt = true, hand_off_phrases = {},
        routes = {
            { id = "sales", label = "Sales", kind = "extension", target = "101", ring_seconds = 25 },
            { id = "front_desk", label = "Front desk", kind = "number", target = "+16175550123", ring_seconds = 20 },
            { id = "premium", label = "Premium", kind = "number", target = "+19005550123", ring_seconds = 20 },
            { id = "oncall_a", label = "A", kind = "number", target = "+16175550124", ring_seconds = 15 },
            { id = "oncall_b", label = "B", kind = "extension", target = "102", ring_seconds = 15 },
        },
        fallback_route = "front_desk",
        collect = { { id = "message", label = "Message", fields = {
            { id = "caller_name", label = "Name", type = "text", required = true } } } },
    }
    for k, v in pairs(over or {}) do
        if v == false then p[k] = nil else p[k] = v end
    end
    return p
end

local function new_dir()
    local path = os.tmpname()
    os.remove(path)
    assert(os.execute("mkdir -p '" .. path .. "'"))
    return path
end

local function file_exists(path)
    local f = io.open(path, "r")
    if f then f:close() return true end
    return false
end

-- Lua literal of a helper result (the subset the scripts read).
local function lua_value(v)
    local t = type(v)
    if t == "string" then return string.format("%q", v) end
    if t == "number" or t == "boolean" then return tostring(v) end
    if t == "table" then
        local parts = {}
        if #v > 0 then
            for _, item in ipairs(v) do parts[#parts + 1] = lua_value(item) end
        else
            for k, item in pairs(v) do parts[#parts + 1] = "[" .. string.format("%q", k) .. "] = " .. lua_value(item) end
        end
        return "{" .. table.concat(parts, ", ") .. "}"
    end
    return "nil"
end

local function helper_result(over)
    local r = { result = "end", end_reason = "done", mood = "neutral", collections = {},
                turns = { { ms = 1000500, speaker = "bot", text = "Hello" } }, model = "gemini-live-2.5-flash-native-audio" }
    for k, v in pairs(over or {}) do r[k] = v end
    return "return " .. lua_value(r) .. "\n"
end

-- A world: FreeSWITCH, the database, the helper, curl and `date`, all scripted.
local function world(opts)
    opts = opts or {}
    local w = {
        dir = new_dir(), clock = 1000000, results = opts.results or {}, bridges = {}, envelopes = {},
        dispositions = opts.dispositions or {}, posts = {}, commands = {}, ready = true, hangups = {},
        vars = {}, set = {}, answered = 0, sessions = {},
    }
    local globals = {}
    if not opts.global_off then globals.bab_enabled = "true" end
    local fw, frec = fwmock.new({ globals = globals })
    w.frec = frec
    local api = {}
    function api.getTime() return tostring(w.clock) end
    function api.execute(_, cmd, args)
        w.commands[#w.commands + 1] = { cmd = cmd, args = args }
        if cmd == "module_exists" then return opts.no_module and "false" or "true" end
        if cmd == "create_uuid" then return CONV .. "\n" end
        if cmd == "bg_system" then
            local seq = args:match("%-%-seq (%d+)")
            local base = w.dir .. "/" .. CONV .. "." .. seq
            local env_text = helpers.contains(args, "--id " .. CONV) and io.open(base .. ".plan"):read("*a")
            w.envelopes[#w.envelopes + 1] = json.decode(env_text)
            if not opts.never_ready then
                local f = io.open(base .. ".hb", "w")
                f:write("1 0 ready 0 0 0\n")
                f:close()
            end
            return ""
        end
        if cmd == "bab_audio" then
            local path = args:match(" start (%S+)%.sock ")
            if path then
                assert(path:sub(1, #w.dir + 1) == w.dir .. "/", "socket outside BAB_DIR")
                local seq = tonumber(path:match("%.(%d+)$"))
                local text = w.results[seq]
                if text and not opts.hold_result then
                    local f = io.open(path .. ".result", "w")
                    f:write(text)
                    f:close()
                end
            end
            return "+OK\n"
        end
        return ""
    end
    fw.API = function() return api end
    fw.msleep = function(ms) w.clock = w.clock + ms end

    -- The call.
    local s = {}
    local vars = {
        uuid = "a1b2c3d4-0000-4000-8000-000000000001", destination_number = BOT_DID,
        caller_id_number = "+16175550111", sip_from_user = "+16175550111",
    }
    for k, v in pairs(opts.vars or {}) do vars[k] = v end
    function s.getVariable(_, name)
        if w.set[name] ~= nil then return w.set[name] end
        return vars[name]
    end
    function s.setVariable(_, name, value) w.set[name] = value end
    function s.ready() return w.ready end
    function s.answer() w.answered = w.answered + 1 end
    function s.hangup(_, cause)
        w.hangups[#w.hangups + 1] = cause
        w.ready = false
    end
    function s.sleep(_, ms)
        w.clock = w.clock + ms
        if opts.on_sleep then opts.on_sleep(w) end
    end
    function s.setInputCallback(_, name) w.callback = name end
    function s.unsetInputCallback() w.callback = nil end
    function s.get_uuid() return vars.uuid end
    function s.execute(_, app, data)
        if app == "bridge" then
            w.bridges[#w.bridges + 1] = data
            local d = table.remove(w.dispositions, 1) or "NO_ANSWER"
            w.set.originate_disposition = d
            if d == "SUCCESS" then w.ready = false end
        elseif app == "export" then
            w.exports = (w.exports or 0) + 1
        elseif app == "playback" then
            w.playbacks = (w.playbacks or 0) + 1
        end
    end
    w.session = s

    -- Outbound legs (freeswitch.Session).
    fw.Session = function(dial)
        w.originates = (w.originates or 0) + 1
        w.dials = w.dials or {}
        w.dials[#w.dials + 1] = dial
        local outcome = table.remove(opts.originate or {}, 1) or "SUCCESS"
        local leg = {}
        for k, v in pairs(s) do leg[k] = v end
        if outcome ~= "SUCCESS" then
            function leg.ready() return false end
            function leg.hangupCause() return outcome end
        end
        return leg
    end

    -- curl (the result POST) and date (the local clock).
    local io_proxy = setmetatable({
        popen = function(cmd, mode)
            if cmd:match("^TZ=") then
                local out = opts.local_time or "2026-12-07 1 10:00\n"
                return { read = function() return out end, close = function() return true end }
            end
            local post = { cmd = cmd, config = "" }
            w.posts[#w.posts + 1] = post
            assert(mode == "w", "curl must read its config from stdin")
            local code = table.remove(opts.post_codes or {}, 1) or 0
            return {
                write = function(_, text) post.config = post.config .. text end,
                close = function()
                    if code == 0 then return true, "exit", 0 end
                    return nil, "exit", code
                end,
            }
        end,
    }, { __index = io })

    w.db = dbmock.new_db(opts.db or {})
    w.db.lookup_bab_number = function(did)
        w.looked_up = did
        if opts.number == false then return nil, true end
        local row = { did = BOT_DID, bot_id = "12", customer_id = "1", status = "live",
                      customer_active = "t", bots_enabled = "t" }
        for k, v in pairs(opts.number or {}) do row[k] = v end
        return row, true
    end
    w.db.lookup_bab_bot = function(id)
        local row = { bot_id = tostring(id), customer_id = "1", customer_active = "t", bots_enabled = "t",
                      status = "live", published_version = "3", published_plan = json_text(plan_doc(opts.plan)),
                      draft_plan = json_text(plan_doc(opts.plan)), draft_ok = "t" }
        for k, v in pairs(opts.bot or {}) do
            if v == false then row[k] = nil else row[k] = v end
        end
        return row, true
    end
    w.db.lookup_bab_number_for_bot = function() return { did = BOT_DID, customer_id = "1" }, true end
    w.db.lookup_bab_outbound_call = function(id)
        if opts.outbound == false then return nil, true end
        local row = { id = tostring(id), bot_id = "12", customer_id = "1", job_id = "7",
                      destination = "+16175550199", caller_id = BOT_DID, status = "calling",
                      contact = '{"name":"Dana Lee","notes":"Parcel 4","purpose":"Confirm the delivery","leave_voicemail":false}' }
        for k, v in pairs(opts.outbound or {}) do row[k] = v end
        return row, true
    end
    w.db.customer_may_present = function(cid, did)
        return opts.not_owned ~= true, true
    end
    w.db.get_customer_fraud_policy = function() return { intl_enabled = false, max_concurrent = 0 } end

    local env = {
        BAB_DIR = w.dir, API_HOST = "127.0.0.1", API_PORT = "8088",
        INGEST_SHARED_SECRET = SECRET, SBC_PROXY_IP = "10.0.0.2", SBC_PROXY_IP_FAILOVER = "10.0.0.3",
        BAB_READY_TIMEOUT_MS = "2000",
    }
    if not opts.bab_off then env.BAB_ENABLED = "true" end
    for k, v in pairs(opts.env or {}) do env[k] = v end
    w.run_opts = {
        env = env, session = s, freeswitch = fw, modules = { db_client = w.db },
        globals = { io = io_proxy, argv = opts.argv },
    }
    return w
end

local function run(w, script)
    helpers.run_script(SCRIPTS .. script, w.run_opts)
    w.sandbox = w.run_opts.sandbox
    return w
end

local function posted(w, i)
    local post = w.posts[i or #w.posts]
    if not post then return nil end
    local quoted = post.config:match('data%-binary = "(.*)"\n')
    local body = quoted:gsub("\\(.)", "%1")
    return assert(json.decode(body)), post
end

local function cleanup(w)
    os.execute("rm -rf '" .. w.dir .. "'")
end

describe("Build-a-Bot inbound (handlers/bot.lua)", function()
    it("looks the number up first and runs the bot; a chosen route is bridged and posted", function()
        local w = run(world({ results = { helper_result({ result = "route", route = "sales", mood = "positive",
            collections = { { collect_id = "message", fields = { caller_name = "Dana" } } } }) },
            dispositions = { "SUCCESS" } }), "inbound_router.lua")
        assert.are.equal(BOT_DID, w.looked_up)
        assert.are.equal("bot", w.set.product_type)
        assert.are.equal("1", w.set.customer_id)
        assert.are.equal("12", w.set.bab_bot_id)
        assert.are.equal(1, w.answered)
        -- Without this the caller never hears the bot (its voice replaces the
        -- frames session:sleep writes, and sleep writes none unless it is set).
        assert.are.equal("-1", w.set.send_silence_when_idle)
        assert.are.equal(1, #w.bridges)
        assert.matches("verto%.rtc/101@customer_1%.voiceplatform%.local$", w.bridges[1])
        assert.matches("^{ignore_early_media=false,call_timeout=25}%[leg_timeout=25,", w.bridges[1])
        local body, post = posted(w)
        assert.are.equal("routed", body.outcome)
        assert.are.equal("sales", body.routed_to)
        assert.are.equal("answered", body.route_result)
        assert.are.equal("positive", body.caller_mood)
        assert.are.equal("Dana", body.collections[1].fields.caller_name)
        assert.are.equal("inbound", body.direction)
        assert.is_false(body.test)
        assert.are.equal(3, body.bot_version)
        assert.are.equal(BOT_DID, body.called)
        assert.are.equal("+16175550111", body.caller)
        assert.are.equal(1, body.segments)
        -- The secret and the body travel on curl's stdin, never on its command line.
        assert.is_true(helpers.contains(post.config, 'header = "X-Ingest-Secret: ' .. SECRET .. '"'))
        assert.is_false(helpers.contains(post.cmd, SECRET))
        assert.is_false(helpers.contains(post.cmd, "Dana"))
        assert.is_true(helpers.contains(post.cmd, "'http://127.0.0.1:8088/v1/bots/fs/conversations'"))
        assert.are.equal("routed", w.set.bab_outcome)
        -- The helper was started with identifiers only, and every file is gone.
        assert.are.equal("python3 -B -P /usr/local/freeswitch/scripts/bab/run.py converse --id " .. CONV
            .. " --seq 1 >/dev/null 2>&1", w.commands[3].args)
        local env1 = w.envelopes[1]
        assert.are.equal(1, env1.segment)
        assert.are.equal(12, env1.plan.bot_id)
        for _, suffix in ipairs({ ".plan", ".hb", ".result", ".sock", ".cancel" }) do
            assert.is_false(file_exists(w.dir .. "/" .. CONV .. ".1" .. suffix), suffix)
        end
        cleanup(w)
    end)

    it("a bot number is rejected 603 for every gate, never handed to another product", function()
        for _, o in ipairs({ { bab_off = true }, { global_off = true }, { no_module = true },
                             { number = { status = "paused" } }, { number = { bots_enabled = "f" } },
                             { number = { customer_active = "f" } }, { bot = { published_plan = false } } }) do
            local w = run(world(o), "inbound_router.lua")
            assert.are.same({ "CALL_REJECTED" }, w.hangups)
            assert.are.equal("sip:603", w.set.proto_specific_hangup_cause)
            assert.are.equal(0, #w.bridges)
            assert.are.equal(0, w.answered)
            assert.is_nil(w.db._cfg.last_rcf_did)
            for _, c in ipairs(w.commands) do assert.is_true(c.cmd ~= "bg_system") end
            assert.are.equal(0, #w.posts)
            cleanup(w)
        end
    end)

    it("a number that is not a bot's continues down the cascade unchanged", function()
        local w = run(world({ number = false }), "inbound_router.lua")
        assert.are.equal(BOT_DID, w.db._cfg.last_rcf_did)
        assert.are.same({ "UNALLOCATED_NUMBER" }, w.hangups)
        cleanup(w)
    end)

    it("a plan the engine does not understand is refused before anything starts", function()
        local routes = plan_doc().routes
        routes[#routes + 1] = { id = "x", label = "X", kind = "sip_uri", target = "sip:a@example.com" }
        for _, p in ipairs({ { routes = routes }, { plan_version = 2 } }) do
            local w = run(world({ plan = p }), "inbound_router.lua")
            assert.are.same({ "NORMAL_TEMPORARY_FAILURE" }, w.hangups)
            assert.are.equal(0, w.answered)
            assert.are.equal(0, #w.bridges)
            cleanup(w)
        end
    end)

    it("an engine failure goes to the fallback route with the bot's own number as caller ID", function()
        local w = run(world({ results = { helper_result({ result = "error", reason = "provider_closed_1006" }) },
            dispositions = { "SUCCESS" } }), "inbound_router.lua")
        assert.are.equal(1, #w.bridges)
        assert.matches("sofia/external/6175550123@10%.0%.0%.2:5060$", w.bridges[1])
        assert.is_true(helpers.contains(w.bridges[1], "origination_caller_id_number=6175550100"))
        assert.is_true(helpers.contains(w.bridges[1], "sip_h_X-Carrier=primary"))
        assert.are.equal("+16175550100", w.set["sip_h_X-Original-CID"])
        local body = posted(w)
        assert.are.equal("fallback", body.outcome)
        assert.are.equal("provider_closed_1006", body.error)
        cleanup(w)
    end)

    it("an engine failure at the start without a fallback: a tone, then NORMAL_TEMPORARY_FAILURE", function()
        local w = run(world({ plan = { fallback_route = false },
            results = { helper_result({ result = "error", reason = "token_failed" }) } }), "inbound_router.lua")
        assert.are.same({ "NORMAL_TEMPORARY_FAILURE" }, w.hangups)
        assert.are.equal(0, #w.bridges)
        assert.are.equal(1, w.playbacks)
        assert.are.equal(1, #w.envelopes)        -- no goodbye from an engine that never started
        assert.are.equal("failed", posted(w).outcome)
        cleanup(w)
    end)

    it("an engine failure mid-conversation without a fallback: a goodbye segment, then NORMAL_TEMPORARY_FAILURE", function()
        local w = run(world({ plan = { fallback_route = false },
            results = { helper_result({ result = "error", reason = "provider_closed_1006" }),
                        helper_result({ result = "end", end_reason = "cannot_help" }) } }), "inbound_router.lua")
        assert.are.equal("goodbye", w.envelopes[2].mode)
        assert.is_nil(w.playbacks)
        assert.are.same({ "NORMAL_TEMPORARY_FAILURE" }, w.hangups)
        local body = posted(w)
        assert.are.equal("failed", body.outcome)
        assert.are.equal("provider_closed_1006", body.error)
        cleanup(w)
    end)

    it("the result POST: 2xx once, 401 never retried, 5xx and no answer retried three times", function()
        local w = run(world({ results = { helper_result() }, post_codes = { 41 } }), "inbound_router.lua")
        assert.are.equal(1, #w.posts)
        cleanup(w)
        w = run(world({ results = { helper_result() }, post_codes = { 40 } }), "inbound_router.lua")
        assert.are.equal(1, #w.posts)
        cleanup(w)
        w = run(world({ results = { helper_result() }, post_codes = { 50, 50, 50 } }), "inbound_router.lua")
        assert.are.equal(3, #w.posts)
        cleanup(w)
        w = run(world({ results = { helper_result() }, post_codes = { 50, 0 } }), "inbound_router.lua")
        assert.are.equal(2, #w.posts)
        assert.is_true(helpers.contains(w.posts[1].cmd, "2??) exit 0;; 401) exit 41;;"))
        cleanup(w)
    end)

    it("the service not ready in time is an engine failure, and the helper is told to stop", function()
        local w = run(world({ never_ready = true, plan = { fallback_route = false } }), "inbound_router.lua")
        assert.are.same({ "NORMAL_TEMPORARY_FAILURE" }, w.hangups)
        assert.are.equal("not_ready", posted(w).error)
        assert.is_true(file_exists(w.dir .. "/" .. CONV .. ".1.cancel"))  -- for the helper to act on
        for _, c in ipairs(w.commands) do assert.is_true(c.cmd ~= "bab_audio") end
        cleanup(w)
    end)

    it("a route the model names that is not in the plan is never dialled", function()
        local w = run(world({ results = { helper_result({ result = "route", route = "+16175550123" }) },
            dispositions = { "SUCCESS" } }), "inbound_router.lua")
        assert.are.equal(1, #w.bridges)       -- the fallback route, from the plan
        assert.are.equal("invalid_route", posted(w).error)
        cleanup(w)
    end)

    it("a failed route returns the caller to the bot twice, then a goodbye", function()
        local w = run(world({
            plan = { fallback_route = false },
            results = {
                helper_result({ result = "route", route = "sales" }),
                helper_result({ result = "route", route = "sales" }),
                helper_result({ result = "route", route = "oncall_a",
                    collections = { { collect_id = "message", fields = { caller_name = "Dana" } } } }),
                helper_result({ result = "end", end_reason = "cannot_help" }),
            },
            dispositions = { "NO_ANSWER", "USER_BUSY", "NO_ANSWER" },
        }), "inbound_router.lua")
        assert.are.equal(3, #w.bridges)
        assert.are.equal(4, #w.envelopes)
        assert.are.same({ id = "sales", result = "no_answer" }, w.envelopes[2].failed_route)
        assert.are.same({ id = "sales", result = "busy" }, w.envelopes[3].failed_route)
        assert.are.equal("goodbye", w.envelopes[4].mode)
        assert.are.equal(1, #w.envelopes[2].recap)
        assert.are.same({ "NORMAL_CLEARING" }, w.hangups)
        local body = posted(w)
        assert.are.equal("collected", body.outcome)
        assert.are.equal(4, body.segments)
        assert.are.equal("no_answer", body.route_result)
        cleanup(w)
    end)

    it("out of returns, the fallback route is tried before the goodbye", function()
        local w = run(world({
            results = {
                helper_result({ result = "route", route = "sales" }),
                helper_result({ result = "route", route = "sales" }),
                helper_result({ result = "route", route = "sales" }),
            },
            dispositions = { "NO_ANSWER", "NO_ANSWER", "NO_ANSWER", "SUCCESS" },
        }), "inbound_router.lua")
        assert.are.equal(4, #w.bridges)
        assert.matches("sofia/external/6175550123@", w.bridges[4])
        assert.are.equal("fallback", posted(w).outcome)
        cleanup(w)
    end)

    it("a refused destination is never bridged: the caller is back with the bot", function()
        local w = run(world({
            results = { helper_result({ result = "route", route = "premium" }), helper_result({ result = "end", end_reason = "done" }) },
        }), "inbound_router.lua")
        assert.are.equal(0, #w.bridges)
        assert.are.same({ id = "premium", result = "failed" }, w.envelopes[2].failed_route)
        assert.are.equal("completed", posted(w).outcome)
        cleanup(w)
    end)

    it("pressing 0 goes to the fallback route", function()
        local w = world({ results = {}, hold_result = true, dispositions = { "SUCCESS" },
            on_sleep = function(w)
                if w.callback and w.sandbox_ref and w.sandbox_ref.bab_dtmf then
                    w.sandbox_ref.bab_dtmf(w.session, "dtmf", { digit = "5" })
                    w.pressed = w.sandbox_ref.bab_dtmf(w.session, "dtmf", { digit = "0" })
                end
            end })
        local opts = w.run_opts
        w.sandbox_ref = setmetatable({}, { __index = function(_, k) return opts.sandbox and opts.sandbox[k] end })
        run(w, "inbound_router.lua")
        assert.are.equal("break", w.pressed)
        assert.are.equal(1, #w.bridges)
        assert.matches("sofia/external/6175550123@", w.bridges[1])
        local body = posted(w)
        assert.are.equal("fallback", body.outcome)
        assert.are.equal("front_desk", body.routed_to)
        cleanup(w)
    end)

    it("inside opening hours the call goes straight to the daytime route, no bot", function()
        local hours = { time_zone = "America/New_York", weekly = { { day = 1, open = "09:00", close = "17:00" } }, holidays = {} }
        local w = world({ plan = { hours = hours, open_route = "sales" }, local_time = "2026-12-07 1 10:00\n",
            dispositions = { "SUCCESS" } })
        local exists = io.open("/usr/share/zoneinfo/America/New_York", "r")
        if exists then exists:close() end
        run(w, "inbound_router.lua")
        if exists then
            assert.are.equal(0, w.answered)
            assert.are.equal(1, #w.bridges)
            assert.are.equal(0, #w.envelopes)
            local body = posted(w)
            assert.are.equal("routed", body.outcome)
            assert.are.equal(0, body.segments)
        end
        cleanup(w)
        -- Outside the hours the bot answers.
        w = run(world({ plan = { hours = hours, open_route = "sales" }, local_time = "2026-12-07 1 18:00\n",
            results = { helper_result() } }), "inbound_router.lua")
        assert.are.equal(1, w.answered)
        assert.are.equal(1, #w.envelopes)
        cleanup(w)
    end)

    it("on call rings the roster tier by tier", function()
        local oc = { tiers = { { label = "Primary", route_ids = { "oncall_a", "oncall_b" }, ring_seconds = 15 },
                               { label = "Backup", route_ids = { "sales" }, ring_seconds = 30 } }, shifts = {} }
        local w = run(world({ plan = { on_call = oc }, results = { helper_result({ result = "route", route = "on_call" }) },
            dispositions = { "NO_ANSWER", "SUCCESS" } }), "inbound_router.lua")
        assert.are.equal(2, #w.bridges)
        assert.matches("^{ignore_early_media=false,call_timeout=15}%[leg_timeout=15,.-%]sofia/external/6175550124@.-,%[leg_timeout=15.-%]verto%.rtc/102@", w.bridges[1])
        assert.matches("verto%.rtc/101@customer_1", w.bridges[2])
        local body = posted(w)
        assert.are.equal("routed", body.outcome)
        assert.are.equal("on_call", body.routed_to)
        cleanup(w)
    end)
end)

describe("Build-a-Bot test code (bab_test.lua)", function()
    it("runs the draft for the bot's own customer and posts test=true", function()
        local w = run(world({ bot = { status = "draft", published_plan = false },
            vars = { customer_id = "1", bab_test_bot_id = "12", destination_number = "*26812",
                     outbound_caller_id_number = "+16175550177", effective_caller_id_number = "1001" },
            db = { ext_dids = { ["1:1001"] = "+16175550177" } },
            results = { helper_result({ result = "end", end_reason = "done" }) } }), "bab_test.lua")
        assert.are.equal(1, w.answered)
        local body = posted(w)
        assert.is_true(body.test)
        assert.are.equal(0, body.bot_version)
        assert.are.equal("*26812", body.called)
        assert.are.equal("+16175550177", body.caller)
        assert.are.equal("bot", w.set.product_type)
        cleanup(w)
    end)

    it("refuses another customer's bot and a bad draft", function()
        for _, o in ipairs({
            { vars = { customer_id = "2", bab_test_bot_id = "12" } },
            { vars = { customer_id = "1", bab_test_bot_id = "12" }, bot = { draft_ok = "f" } },
            { vars = { customer_id = "1", bab_test_bot_id = "12" }, bab_off = true },
            { vars = { bab_test_bot_id = "12" } },
        }) do
            local w = run(world(o), "bab_test.lua")
            assert.are.same({ "CALL_REJECTED" }, w.hangups)
            assert.are.equal(0, w.answered)
            assert.are.equal(0, #w.posts)
            cleanup(w)
        end
    end)
end)

describe("Build-a-Bot outbound (bab_originate.lua)", function()
    it("validates, dials, runs the bot on answer and posts", function()
        local w = run(world({ argv = { "5" }, results = { helper_result({ result = "end", end_reason = "do_not_call" }) } }),
            "bab_originate.lua")
        assert.are.equal(1, w.originates)
        local dial = w.dials[1]
        assert.matches("sofia/external/6175550199@10%.0%.0%.2:5060$", dial)
        assert.is_true(helpers.contains(dial, "ignore_early_media=true"))
        assert.is_true(helpers.contains(dial, "origination_caller_id_number=6175550100"))
        assert.is_true(helpers.contains(dial, "product_type=bot,customer_id=1,bab_bot_id=12"))
        assert.is_false(helpers.contains(dial, "Dana"))
        assert.are.equal("-1", w.set.send_silence_when_idle)
        assert.are.equal("outbound", w.envelopes[1].direction)
        assert.are.equal("Dana Lee", w.envelopes[1].contact.name)
        assert.are.equal("Confirm the delivery", w.envelopes[1].contact.purpose)
        assert.is_false(w.envelopes[1].contact.leave_voicemail)
        local body = posted(w)
        assert.are.equal("do_not_call", body.outcome)
        assert.are.equal(5, body.outbound_call_id)
        assert.are.equal("+16175550199", body.called)
        cleanup(w)
    end)

    it("posts busy and no_answer without dialling the person twice", function()
        for _, case in ipairs({ { "USER_BUSY", "busy" }, { "NO_ANSWER", "no_answer" } }) do
            local w = run(world({ argv = { "5" }, originate = { case[1] } }), "bab_originate.lua")
            assert.are.equal(1, w.originates)
            assert.are.equal(case[2], posted(w).outcome)
            cleanup(w)
        end
        local w = run(world({ argv = { "5" }, originate = { "NORMAL_TEMPORARY_FAILURE", "NORMAL_TEMPORARY_FAILURE" } }), "bab_originate.lua")
        assert.are.equal(2, w.originates)
        assert.matches("@10%.0%.0%.3:5060$", w.dials[2])
        assert.are.equal("failed", posted(w).outcome)
        cleanup(w)
    end)

    it("refuses a bad destination, a caller ID the customer may not present, a stopped bot", function()
        for _, case in ipairs({
            { { outbound = { destination = "+19005550100" } }, "destination_refused" },
            { { outbound = { destination = "+12425550100" } }, "destination_refused" },
            { { outbound = { destination = "6175550199,sofia/external/x" } }, "destination_refused" },
            { { not_owned = true }, "caller_id_not_owned" },
            { { bot = { status = "paused" } }, "bot_not_live" },
            { { outbound = { status = "done" } }, "not_calling" },
            { { outbound = { status = "queued" } }, "not_calling" },
            { { bab_off = true }, "bab_disabled" },
        }) do
            local o = case[1]
            o.argv = { "5" }
            local w = run(world(o), "bab_originate.lua")
            assert.is_nil(w.originates)
            local body = posted(w)
            assert.are.equal("failed", body.outcome)
            assert.are.equal(case[2], body.error)
            cleanup(w)
        end
        local w = run(world({ argv = { "5; rm -rf /" } }), "bab_originate.lua")
        assert.is_nil(w.originates)
        assert.are.equal(0, #w.posts)
        cleanup(w)
    end)
end)
