-- pv_leg.lua — progress of a Programmable Voice leg, reported from the leg
--
-- Run by FreeSWITCH on the leg itself through the execute_on_ring /
-- execute_on_answer channel variables the engine sets (handlers/api_voice.lua):
--
--   lua pv_leg.lua ringing     a <Dial> leg is ringing        -> call.ringing
--   lua pv_leg.lua answered    the leg was answered           -> call.answered
--
-- The answer time is stored on the leg (pv_answered_ms) and, for a <Dial>
-- leg, on its parent (pv_dial_answered_ms, with the leg's own UUID in
-- pv_dial_answered_uuid), where the engine reads it for the leg's billed time
-- and, when several legs rang at once, as a second way to tell which leg
-- answered. Only ids set by the engine are used; nothing here comes from a
-- customer.

if not session then return end

local what = argv and argv[1]
if what ~= "ringing" and what ~= "answered" then return end

local function var(name)
    local ok, v = pcall(function() return session:getVariable(name) end)
    if ok and v and v ~= "" then return v end
    return nil
end

local call_sid = var("pv_call_sid")
local customer_id = tonumber(var("pv_customer_id") or "")
if not call_sid or not call_sid:match("^CA%x+$") or not customer_id then return end

local function load_lib(name)
    local chunk = loadfile("/usr/local/freeswitch/scripts/lib/" .. name .. ".lua")
    if not chunk then return nil end
    local ok, mod = pcall(chunk)
    return ok and mod or nil
end

local json, pv_event = load_lib("json"), load_lib("pv_event")
if not json or not pv_event then return end

local api = freeswitch.API()
local function now_ms()
    local ok, t = pcall(function() return tonumber(api:getTime()) end)
    return (ok and t) or os.time() * 1000
end

if what == "answered" then
    if var("pv_answered_ms") then return end
    local stamp = string.format("%d", now_ms())
    pcall(function() session:setVariable("pv_answered_ms", stamp) end)
    local parent = var("pv_parent_uuid")
    if parent and parent:match("^[%x%-]+$") then
        pcall(function() api:executeString("uuid_setvar " .. parent .. " pv_dial_answered_ms " .. stamp) end)
        local own = var("uuid")
        if own and own:match("^[%x%-]+$") then
            pcall(function() api:executeString("uuid_setvar " .. parent .. " pv_dial_answered_uuid " .. own) end)
        end
    end
end

local events = pv_event.new({
    new_event = function(class, subclass) return freeswitch.Event(class, subclass) end,
    json = json,
    uuid = function() return (api:executeString("create_uuid"):gsub("%s+", "")) end,
    now_ms = now_ms,
    log = function(level, msg) freeswitch.consoleLog(level, "[pv_leg] " .. msg .. "\n") end,
})
events.emit({ call_sid = call_sid, customer_id = customer_id },
    what == "ringing" and "call.ringing" or "call.answered", {})
