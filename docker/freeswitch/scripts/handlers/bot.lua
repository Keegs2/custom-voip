-- handlers/bot.lua — product `bot`: an inbound call to a number bound to a
-- Build-a-Bot bot (contract B5; docs/BUILD_A_BOT_ENGINE.md).
--
-- inbound_router.lua looks the dialed number up in bab_fs_number FIRST in the
-- DID cascade. A number found there is a bot number and is never handed to any
-- other product, and never to a carrier fallback:
--   paused bot, customer not active, bots_enabled false, BAB_ENABLED off, the
--   audio module not loaded, or no published plan  -> CALL_REJECTED (603)
--   a plan the engine refuses                       -> NORMAL_TEMPORARY_FAILURE
-- Otherwise: opening hours (the daytime destination without the bot), then the
-- bot answers and talks (lib/bab_call.lua), and one result is posted to the API.

local function load_lib(name)
    local func = loadfile("/usr/local/freeswitch/scripts/lib/" .. name .. ".lua")
    if not func then return nil end
    local ok, mod = pcall(func)
    if ok then return mod end
    return nil
end

return function(ctx)
    local session = ctx.session
    local set_var = ctx.set_var
    local uuid = ctx.uuid

    set_var("product_type", "bot")
    set_var("lua_routed", "true")
    set_var("direction", "inbound")

    local function reject(cause, sip, reason)
        freeswitch.consoleLog("WARNING", string.format("[bab] [%s] bot call refused: %s\n", tostring(uuid), reason))
        set_var("blocked_reason", "bab_" .. reason)
        if sip then set_var("proto_specific_hangup_cause", "sip:" .. sip) end
        ctx.hangup(cause)
    end

    local bab = load_lib("bab")
    local bab_call = load_lib("bab_call")
    local json = load_lib("json")
    if not (bab and bab_call and json) then
        reject("NORMAL_TEMPORARY_FAILURE", nil, "engine_scripts_missing")
        return
    end

    local number = ctx.routing.bab_number
    set_var("bab_bot_id", tostring(number.bot_id))

    local d = bab_call.deps({
        bab = bab, json = json, db = ctx.db, sanitize = ctx.sanitize, policy = ctx.outbound_policy,
        dialstring = load_lib("dialstring"), session_timer = load_lib("session_timer"),
        internal_url = load_lib("internal_url"),
    })
    local engine_ok, engine_why = bab_call.engine_on(d)
    local bot = nil
    if engine_ok and ctx.db and ctx.db.lookup_bab_bot then
        bot = ctx.db.lookup_bab_bot(number.bot_id)
    end
    local decision = bab.decide_inbound(number, bot, engine_ok)
    if not decision.allow then
        reject("CALL_REJECTED", "603", (decision.reason == "engine_off" and engine_why) or decision.reason)
        return
    end
    if not (ctx.sanitize and ctx.outbound_policy) then
        reject("NORMAL_TEMPORARY_FAILURE", nil, "policy_unavailable")
        return
    end
    set_var("bab_bot_version", tostring(decision.version))

    -- Caller ID for the bot's PSTN routes: the bot's own number (the customer's,
    -- bound in bab_fs_number). Softphone routes show the original caller.
    local own = ctx.outbound_policy.to_nanp(ctx.normalized_did)
    local shown = ctx.sanitize.digits(ctx.original_caller_number or "") or nil
    local caller = nil
    if shown then
        local ten = ctx.outbound_policy.to_nanp(shown)
        caller = ten and ("+1" .. ten) or ("+" .. shown)
    end

    local call, why = bab_call.prepare(d, {
        session = session, uuid = uuid, plan_text = decision.plan_text, version = decision.version,
        bot_id = number.bot_id, customer_id = number.customer_id, direction = "inbound", test = false,
        caller = caller, called = ctx.normalized_did, caller_id = own, display_number = shown,
    })
    if not call then
        -- The engine refuses the plan (contract B5): no conversation can start.
        reject("NORMAL_TEMPORARY_FAILURE", nil, "plan_refused_" .. tostring(why))
        return
    end

    if not bab_call.open_hours_route(call, d) then
        bab_call.run(call, d)
    end
    bab_call.post_result(call, d)
end
