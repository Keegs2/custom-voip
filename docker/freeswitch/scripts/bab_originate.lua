-- bab_originate.lua — place one Build-a-Bot outbound call (contract B5 "Outbound")
--
--   bgapi luarun bab_originate.lua <outbound_call_id>
--
-- The API's outbound worker asks for ONE call by id, over ESL. This script reads
-- the row from bab_fs_outbound_call (it must be `calling`: claimed by the API),
-- re-validates it — the bot and customer gates, the destination with the existing outbound policy
-- (lib/outbound_policy.check_destination: NANP, premium and non-US/CA area codes,
-- international only with the customer's flag) and the caller ID with the
-- ownership rule — and builds the dial string itself. The API never builds a dial
-- string. On answer the bot runs (lib/bab_call.lua); every attempt posts one
-- result (contract B6), including no_answer, busy and failed.
--
-- Answer detection is what FreeSWITCH offers without extra modules: the call
-- counts as answered on the far end's 200 OK (ignore_early_media=true, so ringing
-- or a 183 announcement is not an answer). There is no answering-machine
-- detection module: the model recognises a voicemail greeting itself and ends the
-- conversation with voicemail_reached (after leaving a message when the job's
-- leave_voicemail, carried in the row's contact, is true).

package.path = "/usr/local/share/lua/5.3/?.lua;/usr/local/share/lua/5.3/?/init.lua;/usr/share/lua/5.3/?.lua;/usr/share/lua/5.3/?/init.lua;/usr/local/freeswitch/scripts/lib/?.lua;" .. (package.path or "")
package.cpath = "/usr/local/lib/lua/5.3/?.so;/usr/local/lib/lua/5.3/?/?.so;/usr/lib/lua/5.3/?.so;/usr/lib/lua/5.3/?/?.so;" .. (package.cpath or "")

local LOG = "[bab_originate]"
local RING_SECONDS = 45

local function log(level, msg)
    freeswitch.consoleLog(level, LOG .. " " .. msg .. "\n")
end

local function load_module(name)
    local func, err = loadfile("/usr/local/freeswitch/scripts/lib/" .. name .. ".lua")
    if not func then
        log("ERR", "failed to load " .. name .. ": " .. tostring(err))
        return nil
    end
    local ok, result = pcall(func)
    if not ok then
        log("ERR", "failed to run " .. name .. ": " .. tostring(result))
        return nil
    end
    return result
end

local raw_id = type(argv) == "table" and argv[1] or nil
if type(raw_id) ~= "string" or not raw_id:match("^%d+$") or #raw_id > 18 then
    log("WARNING", "refused: the argument is not an outbound call id")
    return
end
local call_id = tonumber(raw_id)

local bab = load_module("bab")
local bab_call = load_module("bab_call")
local json = load_module("json")
local db = load_module("db_client")
local sanitize = load_module("sanitize")
local policy = load_module("outbound_policy")
local session_timer = load_module("session_timer")
if not (bab and bab_call and json and db and sanitize and policy) then
    log("ERR", "refused: engine scripts missing")
    return
end

local d = bab_call.deps({
    bab = bab, json = json, db = db, sanitize = sanitize, policy = policy,
    dialstring = load_module("dialstring"), session_timer = session_timer,
    internal_url = load_module("internal_url"),
})

local engine_ok, engine_why = bab_call.engine_on(d)
local row = db.lookup_bab_outbound_call(call_id)
if type(row) ~= "table" then
    log("WARNING", string.format("refused: outbound call %d not found", call_id))
    return
end
local bot = engine_ok and db.lookup_bab_bot(row.bot_id) or nil
local decision = bab.decide_outbound(row, bot, engine_ok)

-- A result for an attempt that never became a conversation.
local function post_failure(outcome, reason)
    local now = d.now_ms()
    local call = {
        call_uuid = "outbound-" .. string.format("%d", call_id) .. "-" .. string.format("%d", now),
        bot_id = bab.integer(row.bot_id), bot_version = decision.version or 0,
        customer_id = bab.integer(row.customer_id), direction = "outbound", test = false,
        outbound_call_id = call_id, caller = row.caller_id, called = row.destination,
        started_ms = now, ended_ms = now, segments = 0, talk_ms = 0,
        outbound_failure = outcome, error = reason,
        transcript = bab.array({}), collections = {}, collection_order = {},
    }
    log("WARNING", string.format("outbound call %d not connected: %s (%s)", call_id, outcome, tostring(reason)))
    bab_call.post_result(call, d)
end

if not decision.allow then
    post_failure("failed", (decision.reason == "engine_off" and engine_why) or decision.reason)
    return
end

-- The destination, again, with the existing outbound policy.
local intl = false
local ok_policy, fraud = pcall(db.get_customer_fraud_policy, row.customer_id)
if ok_policy and type(fraud) == "table" then intl = (fraud.intl_enabled == true) end
local target = sanitize.pstn_target(row.destination, intl)
local dest = target and policy.check_destination(target, { intl_enabled = intl, allow_non_nanp = intl }) or nil
if not (dest and dest.ok) then
    post_failure("failed", "destination_refused")
    return
end

-- The caller ID: a number this customer may present (ownership rule).
local caller_id = policy.to_nanp(row.caller_id or "")
local owned = false
if caller_id and db.customer_may_present then
    owned = db.customer_may_present(row.customer_id, caller_id)
end
if not owned then
    post_failure("failed", "caller_id_not_owned")
    return
end

if os.getenv("TEST_MODE") == "true" then
    post_failure("failed", "test_mode")
    return
end

local contact = nil
if type(row.contact) == "string" and row.contact ~= "" then
    local decoded = json.decode(row.contact)
    if type(decoded) == "table" then
        -- Call context for the model only (who, why, the notes, whether a
        -- voicemail may be left). Nothing from it reaches a dial string.
        contact = {
            name = type(decoded.name) == "string" and decoded.name or nil,
            notes = type(decoded.notes) == "string" and decoded.notes or nil,
            purpose = type(decoded.purpose) == "string" and decoded.purpose or nil,
        }
        if type(decoded.leave_voicemail) == "boolean" then
            contact.leave_voicemail = decoded.leave_voicemail
        end
    end
end

local call, why = bab_call.prepare(d, {
    session = nil, uuid = nil, plan_text = decision.plan_text, version = decision.version,
    bot_id = row.bot_id, customer_id = row.customer_id, direction = "outbound", test = false,
    outbound_call_id = call_id, caller = "+1" .. caller_id, called = dest.e164,
    caller_id = caller_id, contact = contact,
})
if not call then
    post_failure("failed", "plan_refused_" .. tostring(why))
    return
end

-- Dial: the primary carrier, then the secondary on a ROUTE failure only (a busy
-- or unanswered person is not dialled twice).
local timers = (session_timer and session_timer.BRIDGE_OPTS)
    or "sip_session_timeout=1800,sip_minimum_session_expires=90,enable_timer=true"
local function dial_string(carrier, sbc)
    return string.format(
        "{origination_caller_id_number=%s,origination_caller_id_name=%s,ignore_early_media=true,"
        .. "originate_timeout=%d,progress_timeout=%d,sip_h_X-Carrier=%s,sip_h_X-CID=%s,"
        .. "sip_h_X-Original-CID=+1%s,product_type=bot,customer_id=%d,bab_bot_id=%d,bab_bot_version=%d,"
        .. "bab_outbound_call_id=%d,lua_routed=true,%s}sofia/external/%s@%s:5060",
        caller_id, caller_id, RING_SECONDS, call.cfg.progress_timeout, carrier, call.conversation_id,
        caller_id, call.customer_id, call.bot_id, call.bot_version, call_id, timers, dest.dial, sbc)
end

local attempts = {
    { carrier = "primary", sbc = call.sbc_primary },
    { carrier = "secondary", sbc = call.sbc_failover },
}
local leg, cause = nil, ""
for _, a in ipairs(attempts) do
    local ok, s = pcall(freeswitch.Session, dial_string(a.carrier, a.sbc))
    if ok and s and s:ready() then
        leg = s
        break
    end
    cause = ""
    if ok and s then
        local okc, c = pcall(function() return s:hangupCause() end)
        if okc and type(c) == "string" then cause = c end
    end
    if not policy.should_try_next_carrier(cause) then break end
end

if not leg then
    local result = bab.route_result(cause)
    local outcome = (result == "busy" or result == "no_answer") and result or "failed"
    call.outbound_failure = outcome
    call.error = (outcome == "failed") and ((cause ~= "" and cause:match("^[A-Z_]+$")) and cause:lower() or "not_connected") or nil
    call.ended_ms = d.now_ms()
    log("INFO", string.format("outbound call %d %s", call_id, outcome))
    bab_call.post_result(call, d)
    return
end

call.session = leg
local ok_uuid, leg_uuid = pcall(function() return leg:get_uuid() end)
if ok_uuid and type(leg_uuid) == "string" and leg_uuid ~= "" then
    call.uuid, call.call_uuid = leg_uuid, leg_uuid
end
call.started_ms = d.now_ms()
log("INFO", string.format("outbound call %d answered; bot %d talking", call_id, call.bot_id))
bab_call.run(call, d)
pcall(function()
    if leg:ready() then leg:hangup("NORMAL_CLEARING") end
end)
bab_call.post_result(call, d)
