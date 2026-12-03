-- lookup_user_did.lua — outbound caller ID for a softphone (extension) PSTN call
--
-- Contract C1: a PSTN call from an extension presents the number assigned to
-- THAT extension of THAT customer, and nothing else. This script resolves it and
-- sets the caller-ID channel variables; when there is no such number it hangs
-- the call up with CALL_REJECTED. There is no platform default number.
--
-- Identity comes from the directory, never from the client:
--   customer_id                  directory variable (mod_xml_curl)
--   effective_caller_id_number   directory variable = the extension number
--   outbound_caller_id_number    directory variable = extensions.assigned_did
-- `caller_id_number` is whatever the softphone put in its own INVITE and is
-- deliberately not read. The number presented is the directory's
-- outbound_caller_id_number; the database lookup, keyed on customer_id +
-- extension (lib/db_client.lookup_did_for_extension), can only confirm or
-- revoke it. See lib/outbound_policy.resolve_caller_id for the rule.
--
-- default_outbound.lua applies the same rule through the same library call.
-- This script is the standalone dialplan form:
--   <action application="lua" data="lookup_user_did.lua"/>
-- On success it sets:
--   outbound_did                 the resolved number, 10 digits
--   effective_caller_id_number   same (what the B-leg From presents)
--   effective_caller_id_name     same
--   outbound_did_source          "directory+database" | "directory"
--   caller_extension             the directory extension (kept aside because
--                                effective_caller_id_number now holds the DID)
-- On refusal it sets blocked_reason and hangs up with CALL_REJECTED.

-- mod_lua's package searcher breaks require() for script-directory modules:
-- local modules are loaded with loadfile().
local function load_module(name)
    local path = "/usr/local/freeswitch/scripts/lib/" .. name .. ".lua"
    local func, err = loadfile(path)
    if not func then
        freeswitch.consoleLog("ERR", "lookup_user_did: failed to load " .. name .. ": " .. tostring(err) .. "\n")
        return nil
    end
    local ok, result = pcall(func)
    if not ok then
        freeswitch.consoleLog("ERR", "lookup_user_did: failed to run " .. name .. ": " .. tostring(result) .. "\n")
        return nil
    end
    return result
end

if not session then
    freeswitch.consoleLog("ERR", "lookup_user_did: no session object\n")
    return
end

local function get_var(name)
    local ok, val = pcall(function() return session:getVariable(name) end)
    if ok and val and val ~= "" then return val end
    return nil
end

local policy = load_module("outbound_policy")
if not policy then
    -- Without the rule we cannot decide: refuse rather than guess a number.
    pcall(function() session:setVariable("blocked_reason", "caller_id:policy_unavailable") end)
    pcall(function() session:hangup("CALL_REJECTED") end)
    return
end

local customer_id = get_var("customer_id")

-- The database is optional (the directory value stands when it cannot be
-- asked); the customer_id + extension key is not.
local db = load_module("db_client")
local did, source, extension = policy.caller_id_for_session(get_var, db)

if not did then
    freeswitch.consoleLog("WARNING", string.format(
        "lookup_user_did: no caller ID for customer=%s ext=%s (%s) — rejecting\n",
        tostring(customer_id), tostring(extension), tostring(source)))
    pcall(function() session:setVariable("blocked_reason", "caller_id:" .. tostring(source)) end)
    pcall(function() session:setVariable("outbound_did", "") end)
    pcall(function() session:hangup("CALL_REJECTED") end)
    return
end

if extension then session:setVariable("caller_extension", extension) end
session:setVariable("outbound_did", did)
session:setVariable("outbound_did_source", source)
session:setVariable("effective_caller_id_number", did)
session:setVariable("effective_caller_id_name", did)
freeswitch.consoleLog("INFO", string.format(
    "lookup_user_did: customer=%s ext=%s -> %s (%s)\n",
    tostring(customer_id), tostring(extension), did, tostring(source)))
