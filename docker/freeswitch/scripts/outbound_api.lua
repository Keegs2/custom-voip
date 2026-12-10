-- outbound_api.lua — the leg of a call placed through the API (contract K4)
--
-- The API inserts the call (pv_calls, `queued`) and sends
--   bgapi originate {origination_uuid=<uuid>,pv_origin=rest,pv_call_sid=<sid>,
--                    pv_customer_id=<id>,...}sofia/external/<to>@<sbc> &lua(outbound_api.lua)
-- so this script runs on the answered leg. Nothing but ids travels in the dial
-- string: the URLs, the numbers and the limits are read here from pv_fs_call
-- by the channel's own UUID, and the engine (handlers/api_voice.lua) checks
-- that the leg is the call the API recorded before it runs anything. A leg
-- with no matching row is hung up.

if not session then
    freeswitch.consoleLog("ERR", "[outbound_api] no session\n")
    return
end

local function load_file(path)
    local chunk, err = loadfile(path)
    if not chunk then return nil, err end
    local ok, mod = pcall(chunk)
    if not ok then return nil, mod end
    return mod
end

local function get_var(name)
    local ok, val = pcall(function() return session:getVariable(name) end)
    if ok and val and val ~= "" then return val end
    return nil
end

local uuid = get_var("uuid") or ""

local function reject(why)
    freeswitch.consoleLog("ERR", string.format("[outbound_api] [%s] %s; hanging up\n", uuid, why))
    pcall(function() session:hangup("CALL_REJECTED") end)
end

local db = load_file("/usr/local/freeswitch/scripts/lib/db_client.lua")
local engine = load_file("/usr/local/freeswitch/scripts/handlers/api_voice.lua")
if not db or type(engine) ~= "function" then
    reject("the engine or the database client did not load")
    return
end

local ok, call, answered = pcall(db.lookup_pv_call, uuid)
if not ok or not answered then
    reject("the call could not be read from the database")
    return
end
if type(call) ~= "table" then
    reject("no call placed by the API has this channel's UUID")
    return
end

local ran, err = pcall(engine, {
    mode = "rest",
    call = call,
    claimed_customer_id = get_var("pv_customer_id"),
    dialed = get_var("destination_number"),
    -- NOT caller_id_number: on an answered outbound leg FreeSWITCH reports the
    -- dialed number there (the caller id is flipped to the far end). The
    -- number the leg presents is the one the originate asked for; the
    -- profile's ANI holds the same value.
    presented = get_var("origination_caller_id_number") or get_var("ani"),
})
if not ran then
    reject("engine error: " .. tostring(err))
end
