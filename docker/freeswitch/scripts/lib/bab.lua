-- lib/bab.lua — Build-a-Bot decisions, as pure functions (docs/BUILD_A_BOT_ENGINE.md)
--
-- Everything the call script decides that does not need a live call: the gates
-- (contracts B1/B5), the plan check (the engine refuses a plan it does not fully
-- understand), opening hours, the on-call roster at a given local time, the
-- route result of a bridge, the outcome of a call, the envelope handed to the
-- helper, reading the helper's result, and the result body posted to the API
-- (contract B6) with its JSON encoder. lib/bab_call.lua does the I/O.
--
-- No FreeSWITCH dependency: loads under mod_lua (Lua 5.3) through the
-- loadfile() pattern and under the plain `lua` test runner (5.3 .. 5.5).

local M = {}

M.PLAN_VERSION = 1
M.ROUTE_KINDS = { extension = true, number = true }
M.MOODS = { positive = true, neutral = true, negative = true, frustrated = true }
M.END_REASONS = {
    done = true, caller_asked = true, do_not_call = true, voicemail_reached = true, cannot_help = true,
}
M.ON_CALL = "on_call"
M.MAX_RETURNS = 2
M.DEFAULT_RING_SECONDS = 25
M.TRANSCRIPT_MAX_TURNS = 4000
M.TRANSCRIPT_MAX_CHARS = 3000000

-- ---------------------------------------------------------------------------
-- Small helpers
-- ---------------------------------------------------------------------------

-- A database boolean as luasql hands it back ("t"/"f") or a Lua boolean.
function M.bool(value)
    return value == true or value == "t" or value == "true"
end

function M.integer(value)
    local n = tonumber(value)
    if not n or n ~= math.floor(n) then return nil end
    return math.floor(n)
end

local function is_route_id(value)
    return type(value) == "string" and #value >= 1 and #value <= 24 and value:match("^[a-z0-9_]+$") ~= nil
end
M.is_route_id = is_route_id

-- A conversation id is a FreeSWITCH-generated UUID (lower case).
function M.valid_conversation_id(value)
    return type(value) == "string" and #value == 36
        and value:match("^%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x$") ~= nil
        and value:lower() == value
end

-- A channel uuid placed in an API command line: one token, no space or control
-- character. (The internal profile uses the SIP Call-ID as the uuid.)
function M.valid_channel_uuid(value)
    return type(value) == "string" and #value >= 1 and #value <= 255 and value:match("^[^%s%c]+$") ~= nil
end

-- An IANA time zone name (no "..", no absolute path).
function M.valid_zone(value)
    if type(value) ~= "string" or #value < 1 or #value > 64 then return false end
    if value:find("..", 1, true) then return false end
    return value:match("^[A-Za-z][A-Za-z0-9_+%-]*$") ~= nil
        or value:match("^[A-Za-z][A-Za-z0-9_+%-]*/[A-Za-z0-9_+%-]+$") ~= nil
        or value:match("^[A-Za-z][A-Za-z0-9_+%-]*/[A-Za-z0-9_+%-]+/[A-Za-z0-9_+%-]+$") ~= nil
end

-- ---------------------------------------------------------------------------
-- Gates (contracts B1 / B5)
-- ---------------------------------------------------------------------------

-- engine_on(env_value, global_value, module_loaded) -> true | false, reason
-- BAB_ENABLED exactly "true", the bab_enabled global the audio module sets when
-- it loads, and the module itself.
function M.engine_on(env_value, global_value, module_loaded)
    if env_value ~= "true" then return false, "bab_disabled" end
    if global_value ~= "true" then return false, "engine_not_loaded" end
    if module_loaded ~= true then return false, "audio_module_missing" end
    return true
end

-- decide_inbound(number_row, bot_row, engine_ok) -> { allow=true, plan_text= } | { allow=false, reason= }
-- Contract B5: paused bot, customer not active, bots_enabled false, BAB_ENABLED
-- off or no published plan -> CALL_REJECTED (603), never a carrier fallback.
function M.decide_inbound(number_row, bot_row, engine_ok)
    local function deny(reason) return { allow = false, reason = reason } end
    if type(number_row) ~= "table" then return deny("no_number") end
    if not engine_ok then return deny("engine_off") end
    if not M.bool(number_row.customer_active) then return deny("customer_not_active") end
    if not M.bool(number_row.bots_enabled) then return deny("bots_not_enabled") end
    if number_row.status ~= "live" then return deny("bot_not_live") end
    if type(bot_row) ~= "table" then return deny("no_bot") end
    if M.integer(bot_row.bot_id) ~= M.integer(number_row.bot_id)
        or M.integer(bot_row.customer_id) ~= M.integer(number_row.customer_id) then
        return deny("bot_mismatch")
    end
    if not M.bool(bot_row.customer_active) then return deny("customer_not_active") end
    if not M.bool(bot_row.bots_enabled) then return deny("bots_not_enabled") end
    if bot_row.status ~= "live" then return deny("bot_not_live") end
    if type(bot_row.published_plan) ~= "string" or bot_row.published_plan == ""
        or not M.integer(bot_row.published_version) then
        return deny("no_published_plan")
    end
    return { allow = true, plan_text = bot_row.published_plan, version = M.integer(bot_row.published_version) }
end

-- decide_test(softphone_customer_id, bot_row, engine_ok) -> decision (contract B5 test code)
-- The draft runs only for a softphone of the bot's own customer.
function M.decide_test(softphone_customer_id, bot_row, engine_ok)
    local function deny(reason) return { allow = false, reason = reason } end
    local cid = M.integer(softphone_customer_id)
    if not cid or cid < 1 then return deny("no_customer_id") end
    if not engine_ok then return deny("engine_off") end
    if type(bot_row) ~= "table" then return deny("no_bot") end
    if M.integer(bot_row.customer_id) ~= cid then return deny("other_customer") end
    if not M.bool(bot_row.customer_active) then return deny("customer_not_active") end
    if not M.bool(bot_row.bots_enabled) then return deny("bots_not_enabled") end
    if not M.bool(bot_row.draft_ok) or type(bot_row.draft_plan) ~= "string" or bot_row.draft_plan == "" then
        return deny("draft_not_valid")
    end
    return { allow = true, plan_text = bot_row.draft_plan, version = 0 }
end

-- decide_outbound(call_row, bot_row, engine_ok) -> decision (contract B5 outbound)
function M.decide_outbound(call_row, bot_row, engine_ok)
    local function deny(reason) return { allow = false, reason = reason } end
    if type(call_row) ~= "table" then return deny("no_outbound_call") end
    if not engine_ok then return deny("engine_off") end
    -- The API claims a row (status `calling`) before it asks for it; any other
    -- status is never dialled (a cancelled, finished or unclaimed row).
    if call_row.status ~= "calling" then return deny("not_calling") end
    if type(bot_row) ~= "table" then return deny("no_bot") end
    if M.integer(bot_row.bot_id) ~= M.integer(call_row.bot_id)
        or M.integer(bot_row.customer_id) ~= M.integer(call_row.customer_id) then
        return deny("bot_mismatch")
    end
    if not M.bool(bot_row.customer_active) then return deny("customer_not_active") end
    if not M.bool(bot_row.bots_enabled) then return deny("bots_not_enabled") end
    if bot_row.status ~= "live" then return deny("bot_not_live") end
    if type(bot_row.published_plan) ~= "string" or bot_row.published_plan == ""
        or not M.integer(bot_row.published_version) then
        return deny("no_published_plan")
    end
    return { allow = true, plan_text = bot_row.published_plan, version = M.integer(bot_row.published_version) }
end

-- ---------------------------------------------------------------------------
-- The plan (contract B5). The helper checks it again for what it uses.
-- ---------------------------------------------------------------------------

local function parse_hm(value)
    if type(value) ~= "string" then return nil end
    local h, m = value:match("^(%d%d?):(%d%d)$")
    if not h then return nil end
    h, m = tonumber(h), tonumber(m)
    if m > 59 or h > 24 or (h == 24 and m ~= 0) then return nil end
    return h * 60 + m
end
M.parse_hm = parse_hm

local function day_number(value)
    local d = M.integer(value)
    if d and d >= 1 and d <= 7 then return d end
    return nil
end

-- check_plan(plan, expect) -> info | nil, reason
--   expect.bot_id, expect.customer_id : the row the plan was read from
-- info = { routes = {id -> {id,label,kind,target,ring_seconds}}, order = {ids},
--          fallback, open_route, hours, on_call, collect = {cid -> {field set}},
--          direction }
-- A plan_version, route kind or structure this engine does not know is REFUSED
-- (never guessed). Route targets are checked when a route is used (they are
-- customer data and pass lib/sanitize + lib/outbound_policy there).
function M.check_plan(plan, expect)
    expect = expect or {}
    if type(plan) ~= "table" then return nil, "no_plan" end
    if plan.plan_version ~= M.PLAN_VERSION then return nil, "unknown_plan_version" end
    if expect.bot_id and M.integer(plan.bot_id) ~= M.integer(expect.bot_id) then return nil, "bot_mismatch" end
    if expect.customer_id and M.integer(plan.customer_id) ~= M.integer(expect.customer_id) then
        return nil, "customer_mismatch"
    end
    local direction = plan.direction or "inbound"
    if direction ~= "inbound" and direction ~= "outbound" then return nil, "bad_direction" end

    local info = { routes = {}, order = {}, collect = {}, direction = direction }
    local routes = plan.routes or {}
    if type(routes) ~= "table" or #routes > 20 then return nil, "bad_routes" end
    for _, r in ipairs(routes) do
        if type(r) ~= "table" then return nil, "bad_routes" end
        if not is_route_id(r.id) or r.id == M.ON_CALL or info.routes[r.id] then return nil, "bad_route_id" end
        if not M.ROUTE_KINDS[r.kind] then return nil, "unknown_route_kind" end
        local ring = M.integer(r.ring_seconds) or M.DEFAULT_RING_SECONDS
        if ring < 5 then ring = 5 end
        if ring > 120 then ring = 120 end
        info.routes[r.id] = { id = r.id, label = r.label, kind = r.kind, target = r.target, ring_seconds = ring }
        info.order[#info.order + 1] = r.id
    end
    if plan.fallback_route ~= nil then
        if not info.routes[plan.fallback_route] then return nil, "bad_fallback_route" end
        info.fallback = plan.fallback_route
    end
    if plan.open_route ~= nil then
        if not info.routes[plan.open_route] then return nil, "bad_open_route" end
        info.open_route = plan.open_route
    end
    if plan.hours ~= nil then
        local h = plan.hours
        if type(h) ~= "table" or not M.valid_zone(h.time_zone) or type(h.weekly or {}) ~= "table" then
            return nil, "bad_hours"
        end
        info.hours = h
    end
    if plan.on_call ~= nil then
        local oc = plan.on_call
        if type(oc) ~= "table" or type(oc.tiers) ~= "table" or #oc.tiers == 0 then return nil, "bad_on_call" end
        for _, tier in ipairs(oc.tiers) do
            if type(tier) ~= "table" or type(tier.route_ids) ~= "table" or #tier.route_ids == 0 then
                return nil, "bad_on_call"
            end
            for _, id in ipairs(tier.route_ids) do
                if not info.routes[id] then return nil, "bad_on_call" end
            end
        end
        for _, shift in ipairs(oc.shifts or {}) do
            if type(shift) ~= "table" or type(shift.tier_route_ids) ~= "table" then return nil, "bad_on_call" end
            for _, ids in ipairs(shift.tier_route_ids) do
                if type(ids) ~= "table" then return nil, "bad_on_call" end
                for _, id in ipairs(ids) do
                    if not info.routes[id] then return nil, "bad_on_call" end
                end
            end
        end
        if oc.time_zone ~= nil and not M.valid_zone(oc.time_zone) then return nil, "bad_on_call" end
        info.on_call = oc
    end
    local collect = plan.collect or {}
    if type(collect) ~= "table" then return nil, "bad_collect" end
    for _, group in ipairs(collect) do
        if type(group) ~= "table" or not is_route_id(group.id) or type(group.fields) ~= "table" then
            return nil, "bad_collect"
        end
        local set = {}
        for _, f in ipairs(group.fields) do
            if type(f) ~= "table" or type(f.id) ~= "string" or not f.id:match("^[a-z0-9_]+$") then
                return nil, "bad_collect"
            end
            set[f.id] = true
        end
        info.collect[group.id] = set
    end
    return info
end

-- ---------------------------------------------------------------------------
-- Time: opening hours and the on-call roster at one local time
--   lt = { date = "YYYY-MM-DD", day = 1..7 (1 = Monday), minute = 0..1439 }
-- ---------------------------------------------------------------------------

-- parse_local_time("2026-12-03 4 15:04") -> lt | nil   (`date '+%Y-%m-%d %u %H:%M'`)
function M.parse_local_time(text)
    if type(text) ~= "string" then return nil end
    local date, day, h, m = text:match("^%s*(%d%d%d%d%-%d%d%-%d%d) ([1-7]) (%d%d):(%d%d)%s*$")
    if not date then return nil end
    return { date = date, day = tonumber(day), minute = tonumber(h) * 60 + tonumber(m) }
end

local function prev_day(day)
    if day == 1 then return 7 end
    return day - 1
end

-- in_window(days_match, start, finish, lt) -> boolean
-- A weekly window [start, finish) in minutes on the day(s) `days_match(day)`
-- accepts. finish <= start wraps past midnight: the part after midnight belongs
-- to the day before. start == finish is the whole day.
local function in_window(days_match, start, finish, lt)
    if start == finish then return days_match(lt.day) end
    if finish > start then
        return days_match(lt.day) and lt.minute >= start and lt.minute < finish
    end
    if lt.minute >= start and days_match(lt.day) then return true end
    return lt.minute < finish and days_match(prev_day(lt.day))
end

-- in_hours(hours, lt) -> true | false | nil
-- nil = cannot tell (no local time): the caller treats it as "outside hours",
-- so the bot answers (it can still route and take a message).
function M.in_hours(hours, lt)
    if type(hours) ~= "table" or type(lt) ~= "table" then return nil end
    for _, holiday in ipairs(hours.holidays or {}) do
        if holiday == lt.date then return false end
    end
    for _, row in ipairs(hours.weekly or {}) do
        local day = type(row) == "table" and day_number(row.day) or nil
        local open, close = type(row) == "table" and parse_hm(row.open) or nil, type(row) == "table" and parse_hm(row.close) or nil
        if day and open and close then
            if close == 1440 and open == 0 then close = open end
            local match = function(d) return d == day end
            if in_window(match, open, close % 1440, lt) then return true end
        end
    end
    return false
end

-- on_call_tiers(on_call, info, lt) -> { {route_ids=, ring_seconds=, label=}, ... }
-- The shift that covers `lt` decides who is on call, tier by tier; with no
-- matching shift (or no local time) the roster's own tier order applies
-- (contract B3). Every id was checked against the plan's routes (check_plan).
function M.on_call_tiers(on_call, lt)
    local tiers = {}
    if type(on_call) ~= "table" then return tiers end
    local base = on_call.tiers or {}
    local function ring_of(i)
        local t = base[i]
        local n = type(t) == "table" and M.integer(t.ring_seconds) or nil
        if not n then return M.DEFAULT_RING_SECONDS end
        if n < 5 then return 5 end
        if n > 120 then return 120 end
        return n
    end
    if type(lt) == "table" then
        for _, shift in ipairs(on_call.shifts or {}) do
            local days = {}
            for _, d in ipairs(shift.days or {}) do
                local n = day_number(d)
                if n then days[n] = true end
            end
            local start, finish = parse_hm(shift.start), parse_hm(shift["end"])
            if start and finish and in_window(function(d) return days[d] == true end, start, finish % 1440, lt) then
                for i, ids in ipairs(shift.tier_route_ids or {}) do
                    if #ids > 0 then
                        tiers[#tiers + 1] = { route_ids = ids, ring_seconds = ring_of(i),
                                              label = type(base[i]) == "table" and base[i].label or nil }
                    end
                end
                if #tiers > 0 then return tiers end
            end
        end
    end
    for i, t in ipairs(base) do
        tiers[#tiers + 1] = { route_ids = t.route_ids, ring_seconds = ring_of(i), label = t.label }
    end
    return tiers
end

-- ---------------------------------------------------------------------------
-- Route results and the call's outcome (contract B6)
-- ---------------------------------------------------------------------------

local NO_ANSWER = {
    NO_ANSWER = true, NO_USER_RESPONSE = true, ALLOTTED_TIMEOUT = true, ORIGINATOR_CANCEL = true,
}

-- route_result(disposition) -> "answered" | "no_answer" | "busy" | "failed"
function M.route_result(disposition)
    disposition = tostring(disposition or "")
    if disposition == "SUCCESS" then return "answered" end
    if disposition == "USER_BUSY" then return "busy" end
    if NO_ANSWER[disposition] then return "no_answer" end
    return "failed"
end

-- worst(results) -> the result to report for several legs that did not answer:
-- no_answer when anyone rang out, else busy, else failed.
function M.combine_results(results)
    local seen = {}
    for _, r in ipairs(results) do seen[r] = true end
    if seen.answered then return "answered" end
    if seen.no_answer then return "no_answer" end
    if seen.busy then return "busy" end
    return "failed"
end

-- outcome(call) -> one of B6's outcomes.
function M.outcome(call)
    if call.outbound_failure then return call.outbound_failure end
    if call.end_reason == "do_not_call" then return "do_not_call" end
    if call.end_reason == "voicemail_reached" then return "voicemail" end
    if call.fallback_used then return "fallback" end
    if call.route_result == "answered" then return "routed" end
    if call.error and call.error ~= "caller_silent" then return "failed" end
    if #(call.collection_order or {}) > 0 then return "collected" end
    if call.end_reason then return "completed" end
    if call.route_result == "no_answer" or call.route_result == "busy" then return call.route_result end
    if call.route_result == "failed" then return "failed" end
    if call.error == "caller_silent" then return "completed" end
    return "caller_hangup"
end

-- ---------------------------------------------------------------------------
-- The helper's files
-- ---------------------------------------------------------------------------

-- parse_heartbeat(text) -> { n=, state=, link_ms=, stall_ms=, silent_ms= } | nil
function M.parse_heartbeat(text)
    if type(text) ~= "string" then return nil end
    local n, _, state, link_ms, stall_ms, silent_ms = text:match("^(%d+) (%d+) (%a+) (%d+) (%d+) ?(%d*)")
    if not n then return nil end
    return { n = tonumber(n), state = state, link_ms = tonumber(link_ms), stall_ms = tonumber(stall_ms),
             silent_ms = tonumber(silent_ms) or 0 }
end

-- read_result(text) -> table | nil
-- The result file is a Lua table of plain values written by the helper's own
-- serializer. It is loaded as TEXT with an EMPTY environment, so it can name no
-- function and call nothing.
function M.read_result(text)
    if type(text) ~= "string" or #text > 16 * 1024 * 1024 then return nil end
    local chunk = load(text, "bab_result", "t", {})
    if not chunk then return nil end
    local ok, value = pcall(chunk)
    if ok and type(value) == "table" then return value end
    return nil
end

-- merge_result(call, result, info)
-- Adds one segment's transcript, details and mood to the call. Every value is
-- checked: only a plan's collect ids and their declared fields, only strings.
function M.merge_result(call, result, info)
    if type(result) ~= "table" then return end
    call.transcript = call.transcript or M.array({})
    call.collections = call.collections or {}
    call.collection_order = call.collection_order or {}
    if type(result.turns) == "table" then
        for _, turn in ipairs(result.turns) do
            if type(turn) == "table" and type(turn.text) == "string" and M.integer(turn.ms)
                and (turn.speaker == "caller" or turn.speaker == "bot")
                and #call.transcript < M.TRANSCRIPT_MAX_TURNS then
                local at = M.integer(turn.ms) - (call.started_ms or 0)
                if at < 0 then at = 0 end
                call.transcript[#call.transcript + 1] = { at_ms = at, speaker = turn.speaker, text = turn.text }
            end
        end
    end
    if type(result.collections) == "table" then
        for _, item in ipairs(result.collections) do
            local declared = type(item) == "table" and info and info.collect[item.collect_id] or nil
            if declared and type(item.fields) == "table" then
                local fields = {}
                for k, v in pairs(item.fields) do
                    if declared[k] and type(v) == "string" then fields[k] = v end
                end
                if not call.collections[item.collect_id] then
                    call.collection_order[#call.collection_order + 1] = item.collect_id
                end
                call.collections[item.collect_id] = fields
            end
        end
    end
    if type(result.mood) == "string" and M.MOODS[result.mood] then call.mood = result.mood end
    if type(result.model) == "string" and result.model:match("^[a-z0-9][a-z0-9.%-]*$") and #result.model <= 64 then
        call.model = result.model
    end
end

-- segment_decision(args) -> { kind=, route=, reason= }
--   args.ready     : session still up
--   args.dtmf_zero : the caller pressed 0 (fallback route exists)
--   args.why       : a deadline / start failure code of the call script
--   args.silent    : the caller-silence guard fired
--   args.result    : the helper's result table (or nil)
--   args.info      : check_plan() info
-- kind: hangup | route | end | silent | failed
function M.segment_decision(args)
    local info = args.info or { routes = {} }
    if not args.ready then return { kind = "hangup" } end
    if args.dtmf_zero and info.fallback then
        return { kind = "route", route = info.fallback, reason = "keypad_0", fallback = true }
    end
    if args.why then return { kind = "failed", reason = args.why } end
    if args.silent then return { kind = "silent", reason = "caller_silent" } end
    local r = args.result
    if type(r) ~= "table" then return { kind = "failed", reason = "no_result" } end
    if r.result == "route" then
        local ok = info.routes[r.route] ~= nil or (r.route == M.ON_CALL and info.on_call ~= nil)
        if not ok then return { kind = "failed", reason = "invalid_route" } end
        local handoff = r.reason == "handoff_phrase"
        return { kind = "route", route = r.route, reason = handoff and "handoff_phrase" or nil,
                 fallback = handoff and r.route == info.fallback or nil }
    end
    if r.result == "end" then
        if not M.END_REASONS[r.end_reason] then return { kind = "failed", reason = "invalid_end_reason" } end
        return { kind = "end", reason = r.end_reason }
    end
    local reason = type(r.reason) == "string" and r.reason or "helper_error"
    reason = reason:gsub("[^%w_]", "_"):sub(1, 48)
    return { kind = "failed", reason = reason }
end

-- ---------------------------------------------------------------------------
-- JSON (encoder; lib/json.lua decodes)
-- ---------------------------------------------------------------------------

local ARRAY = {}
local RAW = {}

-- array(t) marks t as a JSON array (so an empty one encodes as []).
function M.array(t)
    return setmetatable(t or {}, ARRAY)
end

-- raw(text) embeds already-encoded JSON text (the plan, exactly as the API
-- compiler stored it and PostgreSQL printed it).
function M.raw(text)
    return setmetatable({ text = text }, RAW)
end

local function encode_string(s)
    local out = s:gsub('[%c"\\]', function(c)
        if c == '"' then return '\\"' end
        if c == "\\" then return "\\\\" end
        if c == "\n" then return "\\n" end
        if c == "\r" then return "\\r" end
        if c == "\t" then return "\\t" end
        return string.format("\\u%04x", c:byte())
    end)
    return '"' .. out .. '"'
end

local function encode(value, depth)
    if depth > 32 then error("json: too deep") end
    local t = type(value)
    if value == nil then return "null" end
    if t == "boolean" then return value and "true" or "false" end
    if t == "number" then
        if value ~= value or value == math.huge or value == -math.huge then return "null" end
        if math.type(value) == "integer" or value == math.floor(value) and math.abs(value) < 2^53 then
            return string.format("%d", math.floor(value))
        end
        return string.format("%.14g", value)
    end
    if t == "string" then return encode_string(value) end
    if t == "table" then
        local mt = getmetatable(value)
        if mt == RAW then return value.text end
        if mt == ARRAY or #value > 0 then
            local parts = {}
            for i = 1, #value do parts[i] = encode(value[i], depth + 1) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        local keys = {}
        for k in pairs(value) do
            if type(k) == "string" then keys[#keys + 1] = k end
        end
        table.sort(keys)
        local parts = {}
        for _, k in ipairs(keys) do
            parts[#parts + 1] = encode_string(k) .. ":" .. encode(value[k], depth + 1)
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    error("json: cannot encode " .. t)
end

-- A JSON null that survives in a Lua table (nil would drop the key).
M.NULL = setmetatable({}, RAW)
M.NULL.text = "null"

function M.json_encode(value)
    return encode(value, 0)
end

local function or_null(v)
    if v == nil then return M.NULL end
    return v
end
M.or_null = or_null

-- envelope_json(args) -> the file the helper reads (docs/BUILD_A_BOT_ENGINE.md)
function M.envelope_json(args)
    local recap = M.array({})
    local turns = args.transcript or {}
    local first = #turns - 19
    if first < 1 then first = 1 end
    for i = first, #turns do
        recap[#recap + 1] = { speaker = turns[i].speaker, text = turns[i].text }
    end
    local failed = M.NULL
    if args.failed_route then
        failed = { id = args.failed_route.id, result = args.failed_route.result }
    end
    return M.json_encode({
        envelope_version = 1,
        conversation_id = args.conversation_id,
        segment = args.segment,
        mode = args.mode or "talk",
        direction = args.direction,
        test = args.test == true,
        failed_route = failed,
        recap = recap,
        contact = or_null(args.contact),
        plan = M.raw(args.plan_text),
    })
end

-- iso_utc(epoch_seconds) -> "2026-12-03T15:04:05Z"
function M.iso_utc(seconds)
    return os.date("!%Y-%m-%dT%H:%M:%SZ", math.floor(seconds))
end

-- result_body(call) -> table for json_encode (contract B6)
function M.result_body(call)
    local collections = M.array({})
    for _, cid in ipairs(call.collection_order or {}) do
        collections[#collections + 1] = { collect_id = cid, fields = call.collections[cid] }
    end
    -- The transcript is bounded (the API stores it): the first 100 turns and as
    -- many of the last as fit.
    local transcript = M.array({})
    local turns = call.transcript or {}
    local total = 0
    for _, t in ipairs(turns) do total = total + #t.text end
    if total <= M.TRANSCRIPT_MAX_CHARS then
        for i, t in ipairs(turns) do transcript[i] = t end
    else
        local head, budget = {}, M.TRANSCRIPT_MAX_CHARS
        for i = 1, math.min(100, #turns) do
            head[#head + 1] = turns[i]
            budget = budget - #turns[i].text
        end
        local tail = {}
        local i = #turns
        while i > #head and budget - #turns[i].text >= 0 do
            budget = budget - #turns[i].text
            table.insert(tail, 1, turns[i])
            i = i - 1
        end
        for _, t in ipairs(head) do transcript[#transcript + 1] = t end
        for _, t in ipairs(tail) do transcript[#transcript + 1] = t end
    end
    local started = math.floor((call.started_ms or 0) / 1000)
    local ended = math.floor((call.ended_ms or call.started_ms or 0) / 1000)
    return {
        call_uuid = call.call_uuid,
        bot_id = call.bot_id,
        bot_version = call.bot_version,
        customer_id = call.customer_id,
        direction = call.direction,
        test = call.test == true,
        outbound_call_id = or_null(call.outbound_call_id),
        caller = or_null(call.caller),
        called = or_null(call.called),
        started_at = M.iso_utc(started),
        ended_at = M.iso_utc(ended),
        talk_seconds = math.floor((call.talk_ms or 0) / 1000 + 0.5),
        segments = call.segments or 0,
        outcome = M.outcome(call),
        routed_to = or_null(call.routed_to),
        route_result = or_null(call.route_result),
        caller_mood = or_null(call.mood),
        collections = collections,
        transcript = transcript,
        model = or_null(call.model),
        error = or_null(call.error),
    }
end

return M
