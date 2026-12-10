-- lib/bab_call.lua — run one Build-a-Bot call (docs/BUILD_A_BOT_ENGINE.md)
--
-- Ported from the Granite IVR engine's call script (lua/granite_converse.lua):
-- this script stays in charge of the call throughout.
--   - It starts the conversation helper (scripts/bab/, Python) without waiting
--     on it (FreeSWITCH's bg_system) and connects the call's audio to it
--     (mod_bab_audio, a local socket). The helper, never this script, talks to
--     the live voice service.
--   - Every deadline is this script's: the service not ready in time, the
--     helper's heartbeat lost, the service silent or owing audio. Any of them,
--     and any helper error, is an engine failure: the plan's fallback route, else
--     a hang-up with NORMAL_TEMPORARY_FAILURE (contract B5). There is
--     deliberately no limit on how long a conversation lasts (owner decision).
--   - What comes back is a route id, details the caller gave, or the end. The
--     route id is checked again against the plan here, and the route's target
--     comes from the plan, through lib/sanitize and lib/outbound_policy: nothing
--     the caller or the model says can become a dial string.
--   - Pressing 0 at any time sends the caller to the plan's fallback route.
-- What changed from the reference: three actions instead of one (the helper
-- enforces them); routes are this platform's (an extension -> the customer's
-- softphone, a number -> the carrier bridge); a route that fails returns the
-- caller to a new conversation segment (at most two returns), then the fallback
-- route, then a goodbye; opening hours and the on-call roster; outbound calls;
-- and the result POST to the API (contract B6). No conversation cap (owner: no
-- usage limits); the caller-silence guard stays (it is not a length limit).
--
-- Logging: codes and counts only — never a token, a phone number, a detail the
-- caller gave or anything said.

local M = {}

M.HELPER = "/usr/local/freeswitch/scripts/bab/run.py"
M.MODULE = "mod_bab_audio"
M.DEFAULT_DIR = "/dev/shm/bab"
local READY_POLL_MS = 50
-- The helper wakes this script (through the audio module) the moment it has a
-- result; this is only how often the heartbeat is looked at meanwhile.
local TALK_POLL_MS = 1000
-- After a hang-up, a key or a deadline: how long the helper gets to hand over
-- the transcript.
local RESULT_WAIT_MS = 500
-- Silence written to the caller after answer and before the bot's first words.
local ANSWER_PAUSE_MS = 750
local LOG = "[bab]"

-- The keypad: the input callback (mod_lua finds it by its global name). Only
-- "0", and only when the plan has a fallback route.
local keypad = { armed = false, zero = false }
function bab_dtmf(_, kind, input)
    if kind == "dtmf" and type(input) == "table" and input.digit == "0" and keypad.armed then
        keypad.zero = true
        return "break"
    end
end
M.keypad = keypad
M.on_dtmf = bab_dtmf

-- ---------------------------------------------------------------------------
-- Environment
-- ---------------------------------------------------------------------------

local function shq(s)
    return "'" .. tostring(s or ""):gsub("'", "'\\''") .. "'"
end
M.shq = shq

local function env_int(getenv, name, default, low, high)
    local n = tonumber(getenv(name) or "")
    if not n then return default end
    n = math.floor(n)
    if n < low then return low end
    if n > high then return high end
    return n
end

-- settings(getenv) -> the call script's deadlines (milliseconds) and directory.
function M.settings(getenv)
    local dir = getenv("BAB_DIR") or ""
    if dir == "" then dir = M.DEFAULT_DIR end
    local silence = env_int(getenv, "BAB_CALLER_SILENCE_SECONDS", 120, 0, 86400)
    return {
        dir = dir,
        ready_timeout_ms = env_int(getenv, "BAB_READY_TIMEOUT_MS", 5000, 1000, 20000),
        heartbeat_timeout_ms = env_int(getenv, "BAB_HEARTBEAT_TIMEOUT_MS", 3000, 1000, 30000),
        link_timeout_ms = env_int(getenv, "BAB_LINK_TIMEOUT_MS", 6000, 2000, 60000),
        stall_timeout_ms = env_int(getenv, "BAB_STALL_TIMEOUT_MS", 8000, 2000, 60000),
        caller_silence_ms = silence * 1000,
        progress_timeout = env_int(getenv, "BRIDGE_PROGRESS_TIMEOUT", 10, 1, 60),
        model = getenv("BAB_MODEL") or "",
    }
end

-- deps(session) -> the I/O this module uses. Tests build their own.
function M.deps(libs)
    local api = freeswitch.API()
    local d = {
        api = api,
        getenv = os.getenv,
        popen = io.popen,
        log = function(level, msg) freeswitch.consoleLog(level, LOG .. " " .. msg .. "\n") end,
        msleep = function(ms) if freeswitch.msleep then freeswitch.msleep(ms) end end,
        now_ms = function()
            local ok, t = pcall(function() return tonumber(api:getTime()) end)
            if ok and t then return t end
            return os.time() * 1000
        end,
        global = function(name)
            local ok, v = pcall(freeswitch.getGlobalVariable, name)
            if ok then return v end
            return nil
        end,
    }
    for k, v in pairs(libs or {}) do d[k] = v end
    return d
end

local function read_file(path)
    local f = io.open(path, "r")
    if not f then return nil end
    local text = f:read("*a")
    f:close()
    return text
end
M.read_file = read_file

local function write_atomic(path, text)
    local tmp = path .. ".tmp"
    local f = io.open(tmp, "w")
    if not f then return false end
    f:write(text)
    f:close()
    return os.rename(tmp, path) and true or false
end

-- engine_on(d) -> true | false, reason   (BAB_ENABLED, the global, the module)
function M.engine_on(d)
    local loaded = false
    local ok, reply = pcall(function() return d.api:execute("module_exists", M.MODULE) end)
    if ok and type(reply) == "string" and reply:match("^%s*true") then loaded = true end
    return d.bab.engine_on(d.getenv("BAB_ENABLED"), d.global("bab_enabled"), loaded)
end

-- new_conversation_id(d) -> uuid | nil   (FreeSWITCH's own generator)
function M.new_conversation_id(d)
    local ok, id = pcall(function() return d.api:execute("create_uuid", "") end)
    if ok and type(id) == "string" then
        id = id:gsub("%s+", ""):lower()
        if d.bab.valid_conversation_id(id) then return id end
    end
    return nil
end

-- local_time(d, zone) -> lt | nil   (`TZ=<zone> date`, tzdata in the image)
function M.local_time(d, zone)
    if not d.bab.valid_zone(zone) then return nil end
    local exists = d.file_exists or function(p)
        local f = io.open(p, "r")
        if f then f:close() return true end
        return false
    end
    if not exists("/usr/share/zoneinfo/" .. zone) then return nil end
    local ok, out = pcall(function()
        local p = d.popen("TZ=" .. shq(":" .. zone) .. " date '+%Y-%m-%d %u %H:%M' 2>/dev/null")
        if not p then return nil end
        local text = p:read("*a")
        p:close()
        return text
    end)
    if not ok then return nil end
    return d.bab.parse_local_time(out)
end

-- prepare(d, args) -> call | nil, reason
-- Reads and checks the plan (the engine refuses what it does not understand)
-- and gathers everything the call needs. args: session, uuid, plan_text,
-- version, bot_id, customer_id, direction, test, outbound_call_id, caller,
-- called, caller_id (10 digits the customer may present, or nil),
-- display_number, contact (table or nil).
function M.prepare(d, args)
    if not d.json then return nil, "json_unavailable" end
    local plan = d.json.decode(args.plan_text or "")
    if type(plan) ~= "table" then return nil, "plan_not_json" end
    local info, why = d.bab.check_plan(plan, { bot_id = args.bot_id, customer_id = args.customer_id })
    if not info then return nil, why end
    local conversation_id = M.new_conversation_id(d)
    if not conversation_id then return nil, "no_conversation_id" end
    local cfg = M.settings(d.getenv)
    -- International destinations only with the customer's flag; unknown = off.
    local intl = false
    if d.db and d.db.get_customer_fraud_policy then
        local ok, p = pcall(d.db.get_customer_fraud_policy, args.customer_id)
        if ok and type(p) == "table" then intl = (p.intl_enabled == true) end
    end
    local primary = d.getenv("SBC_PROXY_IP") or ""
    if primary == "" then primary = "127.0.0.1" end
    local failover = d.getenv("SBC_PROXY_IP_FAILOVER") or ""
    if failover == "" then failover = primary end
    local uuid = args.uuid
    local correlation = (type(uuid) == "string" and uuid:match("^[%w%-%.@_]+$")) and uuid or conversation_id
    return {
        session = args.session,
        uuid = uuid,
        call_uuid = uuid or conversation_id,
        conversation_id = conversation_id,
        correlation_id = correlation,
        plan_text = args.plan_text,
        plan = plan,
        info = info,
        cfg = cfg,
        bot_id = d.bab.integer(args.bot_id),
        bot_version = args.version or 0,
        customer_id = d.bab.integer(args.customer_id),
        direction = args.direction or info.direction,
        test = args.test == true,
        outbound_call_id = args.outbound_call_id,
        caller = args.caller,
        called = args.called,
        caller_id = args.caller_id,
        display_number = args.display_number,
        contact = args.contact,
        domain = string.format("customer_%d.voiceplatform.local", d.bab.integer(args.customer_id) or 0),
        intl_enabled = intl,
        sbc_primary = primary,
        sbc_failover = failover,
        started_ms = d.now_ms(),
        talk_ms = 0,
        segments = 0,
        returns = 0,
        transcript = d.bab.array({}),
        collections = {},
        collection_order = {},
        model = (cfg.model ~= "" and cfg.model) or "gemini-live-2.5-flash-native-audio",
    }
end

-- ---------------------------------------------------------------------------
-- One conversation segment (the port of granite_converse.lua's converse)
-- ---------------------------------------------------------------------------

local function ready(session)
    local ok, r = pcall(function() return session:ready() end)
    return ok and r == true
end

local function pause(d, session, ms)
    if ready(session) then
        session:sleep(ms)
    else
        d.msleep(ms)
    end
end

local function converse(call, d, seg)
    local session, cfg = call.session, call.cfg
    local base = cfg.dir .. "/" .. call.conversation_id .. "." .. seg.n
    local started_ms = d.now_ms()
    local why, silent, result = nil, false, nil
    local leg_started = false

    if not d.bab.valid_channel_uuid(call.uuid) then
        why = "bad_channel_uuid"
    else
        os.remove(base .. ".result")
        os.remove(base .. ".hb")
        os.remove(base .. ".cancel")
        local envelope = d.bab.envelope_json({
            conversation_id = call.conversation_id, segment = seg.n, mode = seg.mode,
            direction = call.direction, test = call.test, failed_route = seg.failed,
            transcript = call.transcript, contact = call.contact, plan_text = call.plan_text,
        })
        if not write_atomic(base .. ".plan", envelope) then why = "plan_not_written" end
    end

    if not why then
        keypad.zero = false
        keypad.armed = call.info.fallback ~= nil
        pcall(function() session:setInputCallback("bab_dtmf") end)
        d.api:execute("bg_system", "python3 -B -P " .. M.HELPER .. " converse --id " .. call.conversation_id
            .. " --seq " .. string.format("%d", seg.n) .. " >/dev/null 2>&1")

        local last_n, last_change_ms = -1, started_ms
        while ready(session) and not keypad.zero do
            if read_file(base .. ".result") then break end
            local beat = d.bab.parse_heartbeat(read_file(base .. ".hb"))
            local now_ms = d.now_ms()
            if not leg_started then
                if beat and beat.state ~= "starting" then
                    local reply = d.api:execute("bab_audio", call.uuid .. " start " .. base .. ".sock 16000 24000")
                    if not tostring(reply or ""):match("^%+OK") then
                        why = "audio_leg_failed"
                        break
                    end
                    leg_started = true
                    last_n, last_change_ms = beat.n, now_ms
                    -- Drop caller audio queued while the call was set up, so the
                    -- model hears the caller now, not late for the whole call.
                    session:sleep(20, 1)
                elseif now_ms - started_ms >= cfg.ready_timeout_ms then
                    why = "not_ready"
                    break
                else
                    session:sleep(READY_POLL_MS)
                end
            else
                if beat and beat.n ~= last_n then
                    last_n, last_change_ms = beat.n, now_ms
                end
                if now_ms - last_change_ms > cfg.heartbeat_timeout_ms then
                    why = "heartbeat_lost"
                    break
                elseif beat and beat.link_ms > cfg.link_timeout_ms then
                    why = "provider_silent"
                    break
                elseif beat and beat.stall_ms > cfg.stall_timeout_ms then
                    why = "provider_stalled"
                    break
                elseif beat and cfg.caller_silence_ms > 0 and beat.silent_ms > cfg.caller_silence_ms then
                    -- Not a limit on length: only a caller who makes no sound.
                    silent = true
                    break
                end
                session:sleep(TALK_POLL_MS)
            end
        end

        -- Stop: the audio leg first (the caller hears nothing more from the
        -- model), then the helper.
        if leg_started then
            pcall(function() d.api:execute("bab_audio", call.uuid .. " stop") end)
        end
        local cancelled = false
        if not read_file(base .. ".result") then
            cancelled = true
            write_atomic(base .. ".cancel", "1\n")
            local waited = 0
            while not read_file(base .. ".result") and waited < RESULT_WAIT_MS do
                pause(d, session, 20)
                waited = waited + 20
            end
        end
        keypad.armed = false
        pcall(function() session:unsetInputCallback() end)
        result = d.bab.read_result(read_file(base .. ".result"))
        os.remove(base .. ".result")
        os.remove(base .. ".hb")
        os.remove(base .. ".sock")
        os.remove(base .. ".plan")
        if result or not cancelled or why == "heartbeat_lost" then
            -- The helper has finished, or is dead: the cancel file has no reader.
            os.remove(base .. ".cancel")
        end
    end

    call.segments = (call.segments or 0) + 1
    if leg_started then
        call.talk_ms = (call.talk_ms or 0) + (d.now_ms() - started_ms)
    end
    d.bab.merge_result(call, result, call.info)
    local decision = d.bab.segment_decision({
        ready = ready(session), dtmf_zero = keypad.zero, why = why, silent = silent,
        result = result, info = call.info,
    })
    keypad.zero = false
    local r = type(result) == "table" and result or {}
    -- One line per segment: codes, counts and timings, never what was said.
    d.log(decision.kind == "failed" and "WARNING" or "INFO", string.format(
        "conversation bot=%s seg=%d decision=%s reason=%s turns=%d ready_ms=%s first_audio_ms=%s "
        .. "barge_ins=%s renewals=%s holds=%s tokens=%s",
        tostring(call.bot_id), seg.n, decision.kind, tostring(decision.reason or "-"),
        type(r.turns) == "table" and #r.turns or 0, tostring(d.bab.integer(r.ready_ms) or "-"),
        tostring(d.bab.integer(r.first_audio_ms) or "-"), tostring(d.bab.integer(r.barge_ins) or "-"),
        tostring(d.bab.integer(r.renewals) or "-"), tostring(d.bab.integer(r.route_holds) or "-"),
        tostring(d.bab.integer(r.total_tokens) or "-")))
    return decision
end
M.converse = converse

-- ---------------------------------------------------------------------------
-- Routes
-- ---------------------------------------------------------------------------

local function set_var(session, name, value)
    pcall(function() session:setVariable(name, tostring(value)) end)
end

local function get_var(session, name)
    local ok, v = pcall(function() return session:getVariable(name) end)
    if ok and v ~= nil and v ~= "" then return v end
    return nil
end

-- leg(call, d, route, ring) -> "[...]endpoint" | nil, reason
-- The one place a route's target becomes part of a dial string: an extension
-- of the customer's own softphone domain, or a policy-checked PSTN number with
-- the customer's own caller ID. Anything else is refused.
local function leg(call, d, route, ring)
    if route.kind == "extension" then
        local ext = d.sanitize.extension(route.target)
        if not ext then return nil, "bad_extension" end
        local shown = call.display_number or call.caller_id
        local vars = string.format("leg_timeout=%d", ring)
        if shown then
            vars = vars .. string.format(",origination_caller_id_number=%s,origination_caller_id_name=%s", shown, shown)
        end
        return string.format("[%s]verto.rtc/%s@%s", vars, ext, call.domain)
    end
    if route.kind == "number" then
        local target = d.sanitize.pstn_target(route.target, call.intl_enabled == true)
        if not target then return nil, "bad_number" end
        local dest = d.policy.check_destination(target, {
            intl_enabled = call.intl_enabled, allow_non_nanp = call.intl_enabled == true,
        })
        if not dest.ok then return nil, "destination_refused" end
        local cid = call.caller_id
        if not cid then return nil, "no_caller_id" end
        local timers = (d.session_timer and d.session_timer.BRIDGE_OPTS)
            or "sip_session_timeout=1800,sip_minimum_session_expires=90,enable_timer=true"
        local vars = string.format(
            "leg_timeout=%d,origination_caller_id_number=%s,origination_caller_id_name=%s,"
            .. "progress_timeout=%d,sip_h_X-Carrier=%s,sip_h_X-CID=%s,%s",
            ring, cid, cid, call.cfg.progress_timeout, call.carrier or "primary", call.correlation_id, timers)
        return string.format("[%s]sofia/external/%s@%s:5060", vars, dest.dial, call.sbc or "127.0.0.1")
    end
    return nil, "unknown_route_kind"
end

-- bridge(call, d, legs, ring) -> result
local function bridge(call, d, legs, ring)
    local session = call.session
    set_var(session, "hangup_after_bridge", "true")
    set_var(session, "continue_on_fail", "true")
    set_var(session, "ringback", "%(2000,4000,440,480)")
    set_var(session, "transfer_ringback", "%(2000,4000,440,480)")
    set_var(session, "originate_disposition", "")
    local dial = string.format("{ignore_early_media=false,call_timeout=%d}", ring) .. table.concat(legs, ",")
    pcall(function() session:execute("bridge", dial) end)
    return d.bab.route_result(get_var(session, "originate_disposition"))
end

-- one_route(call, d, route) -> result: a single extension, or a number with
-- the primary then the secondary carrier on a ROUTE failure only.
local function one_route(call, d, route)
    if route.kind == "number" and call.caller_id and d.session_timer and d.session_timer.export then
        d.session_timer.export(call.session)
        set_var(call.session, "sip_h_X-Original-CID", "+1" .. call.caller_id)
    end
    local attempts = { { carrier = "primary", sbc = call.sbc_primary } }
    if route.kind == "number" then
        attempts[2] = { carrier = "secondary", sbc = call.sbc_failover }
    end
    local result = "failed"
    for _, a in ipairs(attempts) do
        if not ready(call.session) then break end
        call.carrier, call.sbc = a.carrier, a.sbc
        local dial, why = leg(call, d, route, route.ring_seconds)
        if not dial then
            d.log("WARNING", string.format("bot=%s route=%s refused: %s", tostring(call.bot_id), route.id, why))
            return "failed"
        end
        set_var(call.session, "carrier_used", "carrier_" .. a.carrier)
        result = bridge(call, d, { dial }, route.ring_seconds)
        if result == "answered" then return result end
        local disposition = get_var(call.session, "originate_disposition") or ""
        if not d.policy.should_try_next_carrier(disposition) then break end
    end
    return result
end

-- execute_route(call, d, route_id) -> "answered" | "no_answer" | "busy" | "failed"
function M.execute_route(call, d, route_id)
    call.carrier, call.sbc = "primary", call.sbc_primary
    if route_id == d.bab.ON_CALL then
        local lt = nil
        if call.info.on_call and call.info.on_call.time_zone then
            lt = M.local_time(d, call.info.on_call.time_zone)
        end
        local results = {}
        for _, tier in ipairs(d.bab.on_call_tiers(call.info.on_call, lt)) do
            if not ready(call.session) then break end
            local legs = {}
            local has_number = false
            for _, id in ipairs(tier.route_ids) do
                local route = call.info.routes[id]
                local dial = route and leg(call, d, route, tier.ring_seconds) or nil
                if dial then
                    legs[#legs + 1] = dial
                    if route.kind == "number" then has_number = true end
                end
            end
            if #legs > 0 then
                if has_number and d.session_timer and d.session_timer.export then
                    d.session_timer.export(call.session)
                end
                local r = bridge(call, d, legs, tier.ring_seconds)
                if r == "answered" then return r end
                results[#results + 1] = r
            end
        end
        return d.bab.combine_results(results)
    end
    local route = call.info.routes[route_id]
    if not route then return "failed" end
    return one_route(call, d, route)
end

-- ---------------------------------------------------------------------------
-- The call
-- ---------------------------------------------------------------------------

local function hangup(call, cause)
    if ready(call.session) then
        pcall(function() call.session:hangup(cause) end)
    end
end

local function route_and_note(call, d, route_id, fallback)
    local result = M.execute_route(call, d, route_id)
    call.routed_to, call.route_result = route_id, result
    if fallback then call.fallback_used = true end
    d.log("INFO", string.format("bot=%s route=%s result=%s", tostring(call.bot_id), route_id, result))
    return result
end

-- after_hours(call, d) -> true when the call was sent straight to the plan's
-- daytime destination and answered there (contract B5 "hours + open_route").
function M.open_hours_route(call, d)
    local info = call.info
    if not (info.hours and info.open_route) then return false end
    local lt = M.local_time(d, info.hours.time_zone)
    if d.bab.in_hours(info.hours, lt) ~= true then return false end
    local result = route_and_note(call, d, info.open_route, false)
    if result == "answered" then return true end
    -- Nobody took it: the bot answers and says so (a failed-route return).
    call.returns = (call.returns or 0) + 1
    call.pending_failed = { id = info.open_route, result = result }
    return false
end

-- Engine failures that happen before a conversation could start: the engine
-- cannot say goodbye either, so the caller hears a short tone instead.
local STARTUP_FAILURES = {
    token_failed = true, connect_failed = true, setup_rejected = true, not_ready = true,
    audio_leg_failed = true, bad_channel_uuid = true, plan_not_written = true, no_result = true,
}

-- courteous_failure(call, d, n, reason): the end of a call the engine could not
-- carry on. After a failure in the middle of a conversation (the helper or the
-- service stopped, or the model kept breaking the rules) one goodbye segment
-- is tried (end_conversation is its only action); otherwise, or when that did
-- not run, a short tone. Then NORMAL_TEMPORARY_FAILURE.
function M.courteous_failure(call, d, n, reason)
    local session = call.session
    if not ready(session) then return end
    local said = false
    local startup = STARTUP_FAILURES[reason] or tostring(reason):match("^plan_refused")
        or tostring(reason):match("^helper_")
    if not startup then
        local decision = converse(call, d, { n = n + 1, mode = "goodbye" })
        said = decision.kind == "end"
    end
    if not said and ready(session) then
        pcall(function() session:execute("playback", "tone_stream://%(250,250,480,620);loops=2") end)
    end
    hangup(call, "NORMAL_TEMPORARY_FAILURE")
end

-- run(call, d): answer, then conversation segments until the call is decided.
function M.run(call, d)
    local session = call.session
    if not ready(session) then return end
    pcall(function() session:answer() end)
    call.answered = true
    -- The bot's voice replaces the frames this script writes to the caller
    -- (mod_bab_audio is a write-replace bug). session:sleep writes real frames
    -- only with send_silence_when_idle set; without it nothing is written and
    -- the caller hears nothing while the model talks (first live outbound
    -- call, 2026-12-10). Set before the first sleep, as the Granite IVR
    -- engine does; the short pause lets the network's audio path open so the
    -- greeting's first words are not lost.
    pcall(function() session:setVariable("send_silence_when_idle", "-1") end)
    if ready(session) then session:sleep(ANSWER_PAUSE_MS) end
    local seg = { n = (call.segments or 0) + 1, mode = "talk", failed = call.pending_failed }
    call.returns = call.returns or 0
    while ready(session) do
        local decision = converse(call, d, seg)
        if decision.kind == "hangup" then
            break
        elseif decision.kind == "route" then
            local result = route_and_note(call, d, decision.route, decision.fallback)
            if result == "answered" or not ready(session) then break end
            call.returns = call.returns + 1
            if call.returns <= d.bab.MAX_RETURNS then
                seg = { n = seg.n + 1, mode = "talk", failed = { id = decision.route, result = result } }
            else
                -- Out of returns: the fallback route, then a courteous goodbye.
                local fb = call.info.fallback
                if fb and fb ~= decision.route then
                    result = route_and_note(call, d, fb, true)
                    if result == "answered" or not ready(session) then break end
                end
                converse(call, d, { n = seg.n + 1, mode = "goodbye" })
                hangup(call, "NORMAL_CLEARING")
                break
            end
        elseif decision.kind == "end" then
            call.end_reason = decision.reason
            hangup(call, "NORMAL_CLEARING")
            break
        elseif decision.kind == "silent" then
            call.error = "caller_silent"
            hangup(call, "NORMAL_CLEARING")
            break
        else
            -- An engine failure: the fallback route, else a courteous hang-up with
            -- NORMAL_TEMPORARY_FAILURE (contract B5).
            call.error = decision.reason
            local fb = call.info.fallback
            if fb and ready(session) then
                local result = route_and_note(call, d, fb, true)
                if result ~= "answered" then M.courteous_failure(call, d, seg.n, decision.reason) end
            else
                M.courteous_failure(call, d, seg.n, decision.reason)
            end
            break
        end
    end
end

-- ---------------------------------------------------------------------------
-- The result (contract B6)
-- ---------------------------------------------------------------------------

local function curl_config_string(s)
    return '"' .. tostring(s):gsub("\\", "\\\\"):gsub('"', '\\"') .. '"'
end

-- post_result(call, d) -> true when the API answered 2xx
-- POST http://<API_HOST>:<API_PORT>/v1/bots/fs/conversations with X-Ingest-Secret,
-- once per call, after hang-up, 3 attempts. The body and the secret go to curl
-- on its STANDARD INPUT as a config (-K -): neither is on a command line, in a
-- file or in a log. Only the internal API base receives the secret (C3).
function M.post_result(call, d)
    call.ended_ms = call.ended_ms or d.now_ms()
    local body_table = d.bab.result_body(call)
    pcall(function()
        set_var(call.session, "bab_outcome", body_table.outcome)
    end)
    local host, port = d.getenv("API_HOST"), d.getenv("API_PORT") or "8000"
    local secret = d.getenv("INGEST_SHARED_SECRET")
    if not host or host == "" or not secret or secret == "" then
        d.log("WARNING", "result not posted: API_HOST or INGEST_SHARED_SECRET unset")
        return false
    end
    local url = string.format("http://%s:%s/v1/bots/fs/conversations", host, port)
    if not (d.internal_url and d.internal_url.is_internal(url, host, port)) then
        d.log("WARNING", "result not posted: the API address is not a plain internal base")
        return false
    end
    local ok_body, body = pcall(d.bab.json_encode, body_table)
    if not ok_body then
        d.log("ERR", "result not posted: could not encode it")
        return false
    end
    local timeout = env_int(d.getenv, "BAB_RESULT_TIMEOUT", 5, 1, 30)
    local config = "header = " .. curl_config_string("X-Ingest-Secret: " .. secret) .. "\n"
        .. "header = " .. curl_config_string("Content-Type: application/json") .. "\n"
        .. "data-binary = " .. curl_config_string(body) .. "\n"
    -- The shell maps the HTTP status to the exit code: 0 = 2xx (the API answers
    -- 200 with status stored / duplicate / ignored / queued: all success),
    -- 41 = 401 (wrong secret: not retried), 40 = any other 4xx (not retried),
    -- 50 = 5xx or no answer (retried). curl reads the config from the shell's
    -- standard input.
    local cmd = "c=$(curl -s -o /dev/null -w '%{http_code}' --max-time " .. string.format("%d", timeout)
        .. " -X POST -K - " .. shq(url) .. " 2>/dev/null); case \"$c\" in 2??) exit 0;; 401) exit 41;;"
        .. " 4??) exit 40;; *) exit 50;; esac"
    for attempt = 1, 3 do
        local ok, code = pcall(function()
            local p = d.popen(cmd, "w")
            if not p then return 50 end
            p:write(config)
            local closed, _, status = p:close()
            if closed == true then return 0 end
            return tonumber(status) or 50
        end)
        if not ok then code = 50 end
        if code == 0 then
            d.log("INFO", string.format("result posted bot=%s outcome=%s segments=%d attempt=%d",
                tostring(call.bot_id), tostring(body_table.outcome), body_table.segments, attempt))
            return true
        end
        if code == 41 then
            d.log("ERR", "result refused 401: INGEST_SHARED_SECRET differs from the API's; not retried")
            return false
        end
        if code == 40 then
            d.log("WARNING", string.format("result refused 4xx by the API bot=%s; not retried", tostring(call.bot_id)))
            return false
        end
        if attempt < 3 then d.msleep(500 * attempt) end
    end
    d.log("WARNING", string.format("result not posted after 3 attempts bot=%s", tostring(call.bot_id)))
    return false
end

return M
