-- bab_test.lua — `*268<bot_id>` from a softphone: run a bot's CURRENT DRAFT
-- (contract B5 "Test code"; docs/BUILD_A_BOT_ENGINE.md).
--
-- Run by the `bab_test` extension of the `default` dialplan context, which only
-- matches a channel carrying the directory's customer_id. The draft runs only
-- when that customer_id equals the bot's; otherwise CALL_REJECTED. Routes in a
-- test are really dialled. The result is posted with test: true and
-- bot_version 0. Unlike a real call, a test is never sent past the bot by the
-- plan's opening hours.

package.path = "/usr/local/share/lua/5.3/?.lua;/usr/local/share/lua/5.3/?/init.lua;/usr/share/lua/5.3/?.lua;/usr/share/lua/5.3/?/init.lua;/usr/local/freeswitch/scripts/lib/?.lua;" .. (package.path or "")
package.cpath = "/usr/local/lib/lua/5.3/?.so;/usr/local/lib/lua/5.3/?/?.so;/usr/lib/lua/5.3/?.so;/usr/lib/lua/5.3/?/?.so;" .. (package.cpath or "")

local LOG = "[bab_test]"

local function load_module(name)
    local func, err = loadfile("/usr/local/freeswitch/scripts/lib/" .. name .. ".lua")
    if not func then
        freeswitch.consoleLog("ERR", LOG .. " failed to load " .. name .. ": " .. tostring(err) .. "\n")
        return nil
    end
    local ok, result = pcall(func)
    if not ok then
        freeswitch.consoleLog("ERR", LOG .. " failed to run " .. name .. ": " .. tostring(result) .. "\n")
        return nil
    end
    return result
end

if not session then
    freeswitch.consoleLog("ERR", LOG .. " no session object\n")
    return
end

local function get_var(name)
    local ok, val = pcall(function() return session:getVariable(name) end)
    if ok and val and val ~= "" then return val end
    return nil
end

local function set_var(name, value)
    if value ~= nil then
        pcall(function() session:setVariable(name, tostring(value)) end)
    end
end

local uuid = get_var("uuid") or "unknown"

local function reject(reason)
    freeswitch.consoleLog("WARNING", string.format("%s [%s] refused: %s\n", LOG, uuid, reason))
    set_var("blocked_reason", "bab_" .. reason)
    set_var("lua_routed", "true")
    set_var("proto_specific_hangup_cause", "sip:603")
    pcall(function() session:hangup("CALL_REJECTED") end)
end

local bab = load_module("bab")
local bab_call = load_module("bab_call")
local json = load_module("json")
local db = load_module("db_client")
local sanitize = load_module("sanitize")
local policy = load_module("outbound_policy")
if not (bab and bab_call and json and db and sanitize and policy) then
    reject("engine_scripts_missing")
    return
end

set_var("product_type", "bot")
set_var("lua_routed", "true")

local bot_id = bab.integer(get_var("bab_test_bot_id"))
local customer_id = policy.valid_customer_id(get_var("customer_id"))
if not bot_id or bot_id < 1 then
    reject("bad_bot_id")
    return
end
set_var("bab_bot_id", string.format("%d", bot_id))
set_var("bab_test", "true")

local d = bab_call.deps({
    bab = bab, json = json, db = db, sanitize = sanitize, policy = policy,
    dialstring = load_module("dialstring"), session_timer = load_module("session_timer"),
    internal_url = load_module("internal_url"),
})
local engine_ok, engine_why = bab_call.engine_on(d)
local bot = nil
if engine_ok and customer_id then
    bot = db.lookup_bab_bot(bot_id)
end
local decision = bab.decide_test(customer_id, bot, engine_ok)
if not decision.allow then
    reject((decision.reason == "engine_off" and engine_why) or decision.reason)
    return
end
set_var("bab_bot_version", "0")

-- The softphone's own identity: its directory caller ID (contract C1) when it
-- has one, for the bot's PSTN routes; else the bot's bound number.
local caller_did, _, extension = policy.caller_id_for_session(get_var, db)
if not caller_did then
    local bound = db.lookup_bab_number_for_bot(bot_id)
    if type(bound) == "table" and bab.integer(bound.customer_id) == customer_id then
        caller_did = policy.to_nanp(bound.did)
    end
end

-- A draft of an outbound (Operations Worker) bot is tried the same way: the
-- softphone user plays the person called.
local plan = json.decode(decision.plan_text)
local direction = (type(plan) == "table" and plan.direction == "outbound") and "outbound" or "inbound"

local call, why = bab_call.prepare(d, {
    session = session, uuid = uuid, plan_text = decision.plan_text, version = 0,
    bot_id = bot_id, customer_id = customer_id, direction = direction, test = true,
    caller = caller_did and ("+1" .. caller_did) or extension,
    called = "*268" .. string.format("%d", bot_id),
    caller_id = caller_did, display_number = extension,
})
if not call then
    freeswitch.consoleLog("WARNING", string.format("%s [%s] plan refused: %s\n", LOG, uuid, tostring(why)))
    set_var("blocked_reason", "bab_plan_refused")
    pcall(function() session:hangup("NORMAL_TEMPORARY_FAILURE") end)
    return
end
set_var("direction", direction)

-- A test always reaches the bot: the opening-hours short-circuit (straight to
-- the daytime destination) is not applied, so an After hours bot can be tried
-- during the day. Every route the bot chooses is really dialled.
bab_call.run(call, d)
bab_call.post_result(call, d)
