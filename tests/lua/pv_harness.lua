-- Drives the Programmable Voice engine end to end inside the mocked sandbox,
-- through its real entry scripts:
--
--   mode "inbound"  inbound_router.lua  -> handlers/api_voice.lua
--   mode "rest"     outbound_api.lua    -> handlers/api_voice.lua
--   mode "reenter"  pv_reenter.lua      -> handlers/api_voice.lua
--
-- Nothing touches a network or the file system: curl, getent, stat and find
-- are answered here from a script of responses, and the files the engine reads
-- and writes live in a table.
--
--   local run = H.run({ responses = { "<Response>...</Response>" } })
--   run.rec        session recorder (executes, bridges, hangups, set_map, ...)
--   run.events     pv::event events in order: { type=, call_sid=, customer_id=, detail= }
--   run.requests   one per curl call: { cmd=, config=, url=, method=, headers={}, body=, resolve= }
--   run.files      the in-memory files left behind
--   run.logs       console log lines
local M = {}

local helpers = require("helpers")
local fwmock = require("mocks.freeswitch_mock")
local sessmock = require("mocks.session_mock")
local dbmock = require("mocks.db_mock")

local json = dofile(helpers.scripts_dir .. "lib/json.lua")
M.json = json

M.UUID = "11111111-2222-4333-8444-555555555555"
M.CALL_SID = "CA11111111222243338444555555555555"
M.DID = "+16175550100"
M.CALLER = "+15558675309"
M.PUBLIC_IP = "93.184.216.34"

function M.number(over)
    local row = {
        did = M.DID, customer_id = 7, account_sid = "AC" .. string.rep("a", 32), enabled = true,
        voice_url = "https://hooks.example.com/voice", voice_method = "POST",
        fallback_url = nil, customer_active = true, international_enabled = false,
        max_concurrent_calls = 5,
    }
    for k, v in pairs(over or {}) do
        if v == false and (k == "fallback_url" or k == "voice_url") then row[k] = nil else row[k] = v end
    end
    return row
end

function M.call(over)
    local row = {
        call_uuid = M.UUID, call_sid = M.CALL_SID, customer_id = 7,
        account_sid = "AC" .. string.rep("a", 32), from_number = M.DID, to_number = "+12125550142",
        voice_url = "https://hooks.example.com/voice", voice_method = "POST",
        ring_timeout_seconds = 60, max_duration_seconds = 3600, customer_active = true,
        international_enabled = false, max_concurrent_calls = 5,
    }
    for k, v in pairs(over or {}) do row[k] = v end
    return row
end

-- Parse the curl config the engine wrote to curl's standard input.
local function parse_config(text)
    local req = { headers = {}, config = text }
    for line in text:gmatch("[^\n]+") do
        local key, value = line:match('^([%w%-]+) = "(.*)"$')
        if key then
            value = value:gsub('\\"', '"'):gsub("\\\\", "\\")
            if key == "url" then req.url = value
            elseif key == "request" then req.method = value
            elseif key == "header" then req.headers[#req.headers + 1] = value
            elseif key == "data-binary" then req.body = value
            elseif key == "resolve" then req.resolve = value
            elseif key == "proto" then req.proto = value
            end
        end
    end
    return req
end

function M.header(req, name)
    for _, h in ipairs(req.headers) do
        local k, v = h:match("^([^:]+): (.*)$")
        if k and k:lower() == name:lower() then return v end
    end
    return nil
end

-- run(opts)
--   opts.mode        "inbound" (default) | "rest" | "reenter"
--   opts.responses   answers to the curl calls, in order. Each is a body
--                    (= 200) or { status=, body=, exit= }. After the list ends
--                    every further call fails to connect.
--   opts.dns         host -> { ip, ... }; a host not listed resolves to a
--                    public address. An empty list = the name does not resolve.
--   opts.number / opts.call   row overrides (false = no row)
--   opts.db          db mock config (pv_secrets, pv_call_seconds, ...)
--   opts.vars        extra channel variables
--   opts.env         extra environment
--   opts.api         function(command_line) -> reply | nil (before the defaults)
--   opts.limit_usage reply to `limit_usage` after the leg took its slot (default 1)
--   opts.over_limit  true: the limit application hangs the leg up
--   opts.bridge      list of { disposition=, cause=, answered_after_ms= } per bridge;
--                    for a bridge of several legs also winner=, causes=,
--                    no_causes=, no_peer=, answered_uuid=
--   opts.keys        list of keys "pressed" during successive prompts (false = none)
--   opts.digits      list of strings getDigits returns in turn
--   opts.record      { bytes=, ms= } what the record application leaves behind
--   opts.stat        reply of the tmpfs check (default a roomy tmpfs)
--   opts.consumer_events   events for freeswitch.EventConsumer
--   opts.answered    initial answered state (default: false inbound, true rest)
--   opts.ready       function(run) -> boolean, replaces session:ready()
--   opts.state       forced channel state name
--   opts.files       initial in-memory files
function M.run(opts)
    opts = opts or {}
    local mode = opts.mode or "inbound"
    local run = { requests = {}, events = {}, files = opts.files or {}, logs = {}, clock = 1765238400000 }
    local files = run.files

    -- ---- database -----------------------------------------------------
    local db_cfg = opts.db or {}
    if mode == "inbound" and opts.number ~= false then
        db_cfg.pv_number = db_cfg.pv_number or M.number(opts.number)
    elseif mode == "rest" and opts.call ~= false then
        db_cfg.pv_call = db_cfg.pv_call or M.call(opts.call)
    end
    run.db = db_cfg

    -- ---- channel ------------------------------------------------------
    local vars = { uuid = M.UUID, sip_call_id = "callid-pv@67.231.2.12" }
    if mode == "inbound" then
        vars.caller_id_number = M.CALLER
        vars.destination_number = M.DID
        vars.sip_from_user = M.CALLER
    elseif mode == "rest" then
        vars.pv_origin = "rest"
        vars.pv_call_sid = M.CALL_SID
        vars.pv_customer_id = "7"
        vars.destination_number = "2125550142"
        -- What FreeSWITCH reports on an answered originated leg (seen on the
        -- sandbox, 2026-12-10): caller_id_number is the DIALED number.
        vars.caller_id_number = "2125550142"
        vars.origination_caller_id_number = "6175550100"
        vars.ani = "6175550100"
    else
        vars.pv_call_sid = M.CALL_SID
        vars.pv_customer_id = "7"
        vars.pv_mode = "inbound"
        vars.pv_direction = "inbound"
        vars.pv_account_sid = "AC" .. string.rep("a", 32)
        vars.pv_from, vars.pv_to, vars.pv_number_did = M.CALLER, M.DID, M.DID
        vars.pv_started_ms = "1765238390000"
        vars.pv_answered_ms = "1765238391000"
    end
    for k, v in pairs(opts.vars or {}) do
        if v == false then vars[k] = nil else vars[k] = v end
    end

    local bridges, prompts, digit_reads = 0, 0, 0
    local limits_taken = 0
    local session, rec
    local answered = opts.answered
    if answered == nil then answered = (mode ~= "inbound") end
    session, rec = sessmock.new({
        vars = vars, answered = answered, hangup_ends = true,
        on_execute = function(app, data, s)
            if app == "limit" then
                limits_taken = limits_taken + 1
                if opts.over_limit then s:hangup("USER_BUSY") end
            elseif app == "bridge" then
                bridges = bridges + 1
                local b = (opts.bridge or {})[bridges] or { disposition = "SUCCESS" }
                vars.originate_disposition = b.disposition
                vars.bridge_hangup_cause = b.cause
                -- A bridge of several legs ("[..]a,[..]b"): what FreeSWITCH
                -- leaves on the caller's channel. b.winner = which leg (1..n)
                -- answered; b.causes = each leg's cause, in order;
                -- b.no_causes / b.no_peer = FreeSWITCH reported neither.
                local leg_uuids = {}
                for u in data:gmatch("%[origination_uuid=([%x%-]+)") do leg_uuids[#leg_uuids + 1] = u end
                vars.last_bridge_to, vars.originate_causes, vars.pv_dial_answered_uuid = nil, nil, nil
                if #leg_uuids > 0 then
                    local winner = (b.disposition == "SUCCESS") and (b.winner or 1) or nil
                    local list = {}
                    for i, u in ipairs(leg_uuids) do
                        local cause = (b.causes or {})[i]
                            or (i == winner and "NONE") or (winner and "LOSE_RACE") or b.disposition
                        list[i] = u .. ";" .. cause
                    end
                    if not b.no_causes then vars.originate_causes = "ARRAY::" .. table.concat(list, "|:") end
                    if winner and not b.no_peer then vars.last_bridge_to = leg_uuids[winner] end
                    if winner and b.answered_uuid then
                        vars.pv_dial_answered_uuid = leg_uuids[b.answered_uuid]
                    end
                end
                if b.disposition == "SUCCESS" then
                    vars.pv_dial_answered_ms = string.format("%d", run.clock + (b.answered_after_ms or 2000))
                    run.clock = run.clock + (b.talk_ms or 30000)
                    if b.answers_parent then s:answer() end
                else
                    vars.pv_dial_answered_ms = nil
                end
                if b.parent_hangs_up then s:hangup("NORMAL_CLEARING") end
            elseif app == "speak" or app == "playback" or app == "sleep" then
                prompts = prompts + 1
                local key = (opts.keys or {})[prompts]
                vars.playback_terminator_used = key or nil
            elseif app == "record" then
                local path = data:match("^(%S+)")
                local r = opts.record or { bytes = 16044, ms = 1000 }
                if r.bytes then files[path] = string.rep("x", r.bytes) end
                vars.record_ms = r.ms and tostring(r.ms) or nil
                vars.playback_terminator_used = r.key
            elseif app == "record_session" then
                local path = data:match("^(%S+)")
                local r = opts.record or { bytes = 16044 }
                if r.bytes then files[path] = string.rep("x", r.bytes) end
            end
        end,
    })
    session.getDigits = function(_, max, terminators, timeout, interdigit)
        digit_reads = digit_reads + 1
        rec.get_digits = rec.get_digits or {}
        rec.get_digits[#rec.get_digits + 1] = { max = max, terminators = terminators,
                                                timeout = timeout, interdigit = interdigit }
        return (opts.digits or {})[digit_reads] or ""
    end
    if opts.ready then
        -- Not ready means hung up, unless opts.state says the channel is
        -- somewhere else (CS_ROUTING: a transfer in progress).
        session.ready = function() return opts.ready(run) end
        session.getState = function()
            if opts.ready(run) then return "CS_EXECUTE" end
            return opts.state or "CS_HANGUP"
        end
    elseif opts.state then
        rec.state = opts.state
    end
    run.rec, run.session, run.vars = rec, session, vars

    -- ---- FreeSWITCH ---------------------------------------------------
    local uuid_seq = 0
    local fw, fwrec = fwmock.new({
        consumer_events = opts.consumer_events,
        clock = function()
            run.clock = run.clock + 10
            return run.clock
        end,
        api = function(line)
            if opts.api then
                local reply = opts.api(line)
                if reply ~= nil then return reply end
            end
            if line == "create_uuid" then
                uuid_seq = uuid_seq + 1
                return string.format("00000000-0000-4000-8000-%012d", uuid_seq)
            end
            if line:match("^limit_usage ") then
                return tostring(opts.limit_usage or limits_taken)
            end
            if line:match("^sched_hangup ") then return "+OK" end
            if line:match("^module_exists ") then return "true" end
            return nil
        end,
    })
    run.fw = fwrec

    -- ---- processes and files ------------------------------------------
    local responses = opts.responses or {}
    local function fake_file(path, mode)
        if mode and mode:find("w") then
            local buf = {}
            return {
                write = function(_, text) buf[#buf + 1] = text end,
                close = function() files[path] = table.concat(buf) end,
            }
        end
        local data = files[path]
        if data == nil then return nil end
        local pos = 1
        return {
            read = function(_, what)
                if what == "*a" or what == "a" then
                    local out = data:sub(pos)
                    pos = #data + 1
                    return out
                end
                if pos > #data then return nil end
                local out = data:sub(pos, pos + what - 1)
                pos = pos + #out
                return out
            end,
            seek = function() return #data end,
            close = function() end,
        }
    end

    local function reader(text)
        return { read = function() return text end, close = function() return true end }
    end

    local io_proxy = setmetatable({
        open = fake_file,
        popen = function(cmd, mode)
            if cmd:find("getent ahostsv4", 1, true) then
                local host = cmd:match("%-%- '([^']*)'")
                run.resolved = run.resolved or {}
                run.resolved[#run.resolved + 1] = host
                local ips = (opts.dns or {})[host] or { M.PUBLIC_IP }
                local lines = {}
                for _, ip in ipairs(ips) do lines[#lines + 1] = ip .. " STREAM " .. host end
                return reader(table.concat(lines, "\n"))
            end
            if cmd:find("stat -f", 1, true) then
                return reader(opts.stat or "tmpfs 262144 4096\n")
            end
            if cmd:find("curl ", 1, true) and mode == "w" then
                local buf = {}
                return {
                    write = function(_, text) buf[#buf + 1] = text end,
                    close = function()
                        local req = parse_config(table.concat(buf))
                        req.cmd = cmd
                        run.requests[#run.requests + 1] = req
                        local answer = responses[#run.requests]
                        if type(answer) == "string" then answer = { status = 200, body = answer } end
                        answer = answer or { status = 0, exit = 7 }
                        local meta = cmd:match("2>'([^']+%.meta)'")
                        local body = cmd:match(">'([^']+)'$")
                        files[meta] = string.format("%03d %.3f %d", answer.status or 0,
                            answer.seconds or 0.042, answer.exit or 0)
                        files[body] = answer.body or ""
                        run.clock = run.clock + 42
                        return true
                    end,
                }
            end
            return reader("")
        end,
    }, { __index = io })

    local env = {
        EXTERNAL_SIP_IP = "203.0.113.5", SBC_PROXY_IP = "10.0.0.1",
        API_HOST = "127.0.0.1", API_PORT = "8088",
        INGEST_SHARED_SECRET = "ingest-secret-for-tests-0123456789abcdef",
        FS_NODE_ID = "test-fs-1",
    }
    for k, v in pairs(opts.env or {}) do env[k] = v end

    local script = ({ inbound = "inbound_router.lua", rest = "outbound_api.lua",
                      reenter = "pv_reenter.lua" })[mode]
    helpers.run_script(helpers.scripts_dir .. script, {
        env = env, freeswitch = fw, session = session,
        modules = { db_client = dbmock.new_db(db_cfg) },
        globals = { io = io_proxy },
        os = {
            remove = function(path)
                if files[path] == nil then return nil, "no such file" end
                files[path] = nil
                return true
            end,
            rename = function(from, to)
                if files[from] == nil then return nil, "no such file" end
                files[to], files[from] = files[from], nil
                return true
            end,
        },
    })

    for _, e in ipairs(fwrec.events) do
        if e.subclass == "pv::event" then
            run.events[#run.events + 1] = {
                id = e.headers["PV-Event-Id"], type = e.headers["PV-Type"],
                call_sid = e.headers["PV-Call-Sid"], customer_id = e.headers["PV-Customer-Id"],
                at = e.headers["PV-At"], detail = json.decode(e.body), body = e.body,
            }
        end
    end
    for _, l in ipairs(fwrec.logs) do run.logs[#run.logs + 1] = tostring(l.msg) end
    return run
end

-- events_of(run, type) -> list of events of that type
function M.events_of(run, kind)
    local out = {}
    for _, e in ipairs(run.events) do
        if e.type == kind then out[#out + 1] = e end
    end
    return out
end

-- executes_of(run, app) -> list of the data strings of one application
function M.executes_of(run, app)
    local out = {}
    for _, e in ipairs(run.rec.executes) do
        if e.app == app then out[#out + 1] = e.data end
    end
    return out
end

-- Everything that could leak: logs, events, channel variables, application
-- arguments, API command lines and process command lines, as one string.
function M.everything(run)
    local parts = {}
    for _, l in ipairs(run.logs) do parts[#parts + 1] = l end
    for _, e in ipairs(run.events) do parts[#parts + 1] = e.body or "" end
    for _, w in ipairs(run.rec.set_list) do parts[#parts + 1] = w.name .. "=" .. tostring(w.value) end
    for _, x in ipairs(run.rec.executes) do parts[#parts + 1] = x.app .. " " .. tostring(x.data) end
    for _, c in ipairs(run.fw.api_calls) do parts[#parts + 1] = tostring(c.args) end
    for _, r in ipairs(run.requests) do parts[#parts + 1] = r.cmd end
    return table.concat(parts, "\n")
end

return M
