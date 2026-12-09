-- pv_reenter.lua — a live command for a Programmable Voice call (contract K4)
--
-- The API queues a command for a call (pv_call_commands) and transfers the
-- channel to `pv_reenter` in the `pv_control` dialplan context, which runs this
-- script. The engine takes the command for THIS channel (pv_take_command by
-- its own UUID) and runs it. A channel that is not a Programmable Voice call,
-- or has no command waiting, is hung up by the engine.

if not session then return end

local chunk, err = loadfile("/usr/local/freeswitch/scripts/handlers/api_voice.lua")
local ok, engine = false, nil
if chunk then ok, engine = pcall(chunk) end
if not ok or type(engine) ~= "function" then
    freeswitch.consoleLog("ERR", "[pv_reenter] engine unavailable: " .. tostring(err or engine) .. "\n")
    pcall(function() session:hangup("NORMAL_TEMPORARY_FAILURE") end)
    return
end

local ran, why = pcall(engine, { mode = "reenter" })
if not ran then
    freeswitch.consoleLog("ERR", "[pv_reenter] engine error: " .. tostring(why) .. "\n")
    pcall(function() session:hangup("NORMAL_TEMPORARY_FAILURE") end)
end
