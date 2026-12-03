-- default_outbound.lua — softphone (extension) call to the PSTN
--
-- Run by the `default_outbound` extension of the `default` dialplan context:
-- a signed-in softphone dialed a North American number. This script is the
-- toll-fraud gate in front of the carrier bridge. The decision itself is pure
-- logic in lib/outbound_policy.lua (unit tested); this file gathers the facts,
-- applies the limits and bridges.
--
-- A call is bridged to the carrier ONLY when ALL of these hold:
--   1. The channel carries a numeric `customer_id` — a variable the directory
--      (mod_xml_curl -> API) sets for an authenticated extension. A channel in
--      the `default` context without it is rejected (403) and never bridged.
--   2. The customer is active.
--   3. The destination is a NANP number that is not premium rate (NPA 900,
--      NXX 976) and, unless the customer has international calling enabled, is
--      in the United States or Canada.
--   4. The extension has an assigned number to present (contract C1). There is
--      no default caller ID.
--   5. The customer is under its calls-per-minute cap (mod_hash `limit`, key
--      customer_<id>_out) and under its concurrent-call cap.
--
-- Every failure of the gate is a hangup with CALL_REJECTED and `blocked_reason`
-- set for the CDR. Database trouble fails CLOSED: no customer row -> no call.
--
-- Media: default media mode, SOA left on. FreeSWITCH terminates the softphone's
-- SRTP and sends plain RTP to the carrier. (No proxy_media, no
-- sip_enable_soa=false — see the root CLAUDE.md "FreeSWITCH Media Handling".)

package.path = "/usr/local/share/lua/5.3/?.lua;/usr/local/share/lua/5.3/?/init.lua;/usr/share/lua/5.3/?.lua;/usr/share/lua/5.3/?/init.lua;/usr/local/freeswitch/scripts/lib/?.lua;" .. (package.path or "")
package.cpath = "/usr/local/lib/lua/5.3/?.so;/usr/local/lib/lua/5.3/?/?.so;/usr/lib/lua/5.3/?.so;/usr/lib/lua/5.3/?/?.so;" .. (package.cpath or "")

local LOG = "[default_outbound]"

-- loadfile() module loader (mod_lua's package searcher breaks require() for
-- script-directory modules).
local function load_module(name)
    local path = "/usr/local/freeswitch/scripts/lib/" .. name .. ".lua"
    local func, err = loadfile(path)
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

local function get_var(name, default)
    local ok, val = pcall(function() return session:getVariable(name) end)
    if ok and val and val ~= "" then return val end
    return default
end

local function set_var(name, value)
    if value ~= nil then
        pcall(function() session:setVariable(name, tostring(value)) end)
    end
end

local function session_ready()
    local ok, r = pcall(function() return session:ready() end)
    return ok and r
end

local uuid = get_var("uuid", "unknown")
local destination = get_var("destination_number", "")

local function reject(cause, sip, reason)
    freeswitch.consoleLog("WARNING", string.format(
        "%s [%s] REJECTED dest=%s reason=%s\n", LOG, uuid, tostring(destination), tostring(reason)))
    set_var("blocked_reason", reason)
    set_var("lua_routed", "true")
    if sip then set_var("proto_specific_hangup_cause", "sip:" .. sip) end
    set_var("hangup_cause", cause)
    pcall(function() session:hangup(cause) end)
end

local policy = load_module("outbound_policy")
if not policy then
    -- The gate itself is missing: nothing may reach the carrier.
    reject("CALL_REJECTED", "403", "policy_unavailable")
    return
end

set_var("direction", "outbound")
set_var("product_type", "ucaas")

-- ---------------------------------------------------------------------------
-- 1. Identity. No customer_id -> 403, before anything else is looked up.
-- ---------------------------------------------------------------------------
local customer_id = policy.valid_customer_id(get_var("customer_id", nil))
if not customer_id then
    reject("CALL_REJECTED", "403", "no_customer_id")
    return
end

-- ---------------------------------------------------------------------------
-- 2. Facts from the database (fail closed).
-- ---------------------------------------------------------------------------
local db = load_module("db_client")

local customer = nil
if db and db.lookup_customer then
    local ok, row = pcall(db.lookup_customer, customer_id)   -- active customers only
    if ok and type(row) == "table" then customer = row end
end

local intl_enabled = nil
local max_concurrent = 0
if db and db.get_customer_fraud_policy then
    local ok, p = pcall(db.get_customer_fraud_policy, customer_id)
    if ok and type(p) == "table" then
        intl_enabled = (p.intl_enabled == true)
        max_concurrent = tonumber(p.max_concurrent) or 0
    end
end

local caller_did, caller_source, extension = policy.caller_id_for_session(
    function(name) return get_var(name, nil) end, db)

-- ---------------------------------------------------------------------------
-- 3. Decide.
-- ---------------------------------------------------------------------------
local decision = policy.decide_default_outbound({
    customer_id      = customer_id,
    destination      = destination,
    customer_active  = (customer ~= nil),
    intl_enabled     = intl_enabled,
    caller_id        = caller_did,
    caller_id_reason = (not caller_did) and caller_source or nil,
})

if not decision.allow then
    reject(decision.cause, decision.sip, decision.reason)
    return
end

if extension then set_var("caller_extension", extension) end
set_var("outbound_did", decision.caller_id)
set_var("forward_to", decision.e164)

-- ---------------------------------------------------------------------------
-- 4. Limits (mod_hash, in-process — no Redis on a call path).
--    limit <backend> <realm> <id> <max>[/<seconds>] <!CAUSE>
-- ---------------------------------------------------------------------------
local cpm = policy.velocity_limit(customer and customer.cpm_limit, os.getenv("OUTBOUND_CPM_DEFAULT"))
pcall(function()
    session:execute("limit", string.format(
        "hash outbound %s %d/60 !CALL_REJECTED", policy.velocity_key(customer_id), cpm))
end)
if not session_ready() then
    freeswitch.consoleLog("WARNING", string.format(
        "%s [%s] customer %d over the %d calls/minute cap\n", LOG, uuid, customer_id, cpm))
    set_var("blocked_reason", "velocity_cap")
    return
end

-- Concurrent calls across the whole customer account. Same realm/key the RCF
-- path uses, so a customer's forwards and softphone calls share one cap.
if max_concurrent > 0 then
    pcall(function()
        session:execute("limit", string.format(
            "hash customer %d %d !USER_BUSY", customer_id, max_concurrent))
    end)
    if not session_ready() then
        freeswitch.consoleLog("WARNING", string.format(
            "%s [%s] customer %d at its %d concurrent-call cap\n", LOG, uuid, customer_id, max_concurrent))
        set_var("blocked_reason", "concurrency_cap")
        return
    end
end

-- ---------------------------------------------------------------------------
-- 5. TEST_MODE never reaches the carrier.
-- ---------------------------------------------------------------------------
if os.getenv("TEST_MODE") == "true" then
    freeswitch.consoleLog("INFO", string.format(
        "%s [%s] TEST MODE: would call %s as %s\n", LOG, uuid, decision.e164, decision.caller_id))
    pcall(function()
        session:answer()
        session:execute("playback", "tone_stream://%(1000,0,440)")
        session:sleep(1500)
        session:hangup("NORMAL_CLEARING")
    end)
    return
end

-- ---------------------------------------------------------------------------
-- 6. Bridge through the SBC. Primary carrier, then secondary on a ROUTE
--    failure only (a busy / unanswered / rejected far end is not re-dialed).
-- ---------------------------------------------------------------------------
local dialstring = load_module("dialstring")
local session_timer = load_module("session_timer")
local bridge_opts = (session_timer and session_timer.BRIDGE_OPTS)
    or "sip_session_timeout=1800,sip_minimum_session_expires=90,enable_timer=true"

local sbc_proxy_ip = os.getenv("SBC_PROXY_IP") or "127.0.0.1"
local sbc_proxy_ip_failover = os.getenv("SBC_PROXY_IP_FAILOVER") or sbc_proxy_ip
local progress_timeout = tonumber(os.getenv("BRIDGE_PROGRESS_TIMEOUT") or "") or 10
if progress_timeout < 1 then progress_timeout = 10 end
progress_timeout = math.floor(progress_timeout)

-- Homer A/B-leg correlation: a softphone leg has no SIP Call-ID, use the uuid.
local corr_id = get_var("sip_call_id", uuid)
if not corr_id:match("^[%w%-%.@_]+$") then corr_id = uuid end

set_var("effective_caller_id_number", decision.caller_id)
set_var("effective_caller_id_name", decision.caller_id)
set_var("outbound_caller_id_number", decision.caller_id)
set_var("outbound_caller_id_name", decision.caller_id)
-- Kamailio builds P-Asserted-Identity from X-Original-CID.
set_var("sip_h_X-Original-CID", "+1" .. decision.caller_id)
set_var("hangup_after_bridge", "true")
set_var("continue_on_fail", "true")
set_var("lua_routed", "true")
set_var("ringback", "%(2000,4000,440,480)")

if session_timer and session_timer.export then
    session_timer.export(session)
end

local function build(carrier, sbc_ip)
    local inner = string.format(
        "origination_caller_id_number=%s,origination_caller_id_name=%s,ignore_early_media=false,"
        .. "progress_timeout=%d,call_timeout=60,sip_h_X-Carrier=%s,sip_h_X-CID=%s,%s",
        decision.caller_id, decision.caller_id, progress_timeout, carrier, corr_id, bridge_opts)
    if dialstring and dialstring.bridge then
        return dialstring.bridge(inner, decision.dial, sbc_ip)
    end
    return string.format("{%s}sofia/external/%s@%s:5060", inner, decision.dial, sbc_ip)
end

local attempts = {
    { carrier = "primary",   sbc = sbc_proxy_ip },
    { carrier = "secondary", sbc = sbc_proxy_ip_failover },
}

freeswitch.consoleLog("INFO", string.format(
    "%s [%s] customer=%d ext=%s -> %s as %s (%s)\n",
    LOG, uuid, customer_id, tostring(extension), decision.e164, decision.caller_id, tostring(caller_source)))

local disposition = ""
for i, a in ipairs(attempts) do
    if not session_ready() then break end
    set_var("carrier_used", "carrier_" .. a.carrier)
    pcall(function() session:execute("bridge", build(a.carrier, a.sbc)) end)
    disposition = get_var("originate_disposition", "")
    if disposition == "SUCCESS" then
        freeswitch.consoleLog("INFO", string.format("%s [%s] connected via %s\n", LOG, uuid, a.carrier))
        return
    end
    freeswitch.consoleLog("WARNING", string.format(
        "%s [%s] attempt %d/%d (%s) failed: %s\n", LOG, uuid, i, #attempts, a.carrier,
        (disposition ~= "") and disposition or "unknown"))
    if not policy.should_try_next_carrier(disposition) then break end
end

-- Not connected. Give the caller the far end's own result when there is one,
-- otherwise a temporary failure. A cause name is A-Z and "_" only.
if session_ready() then
    local cause = "NORMAL_TEMPORARY_FAILURE"
    if disposition ~= "" and disposition:match("^[A-Z_]+$")
        and not policy.should_try_next_carrier(disposition) then
        cause = disposition
    end
    pcall(function()
        session:execute("playback", "tone_stream://%(250,250,480,620);loops=4")
    end)
    set_var("hangup_cause", cause)
    pcall(function() session:hangup(cause) end)
end
