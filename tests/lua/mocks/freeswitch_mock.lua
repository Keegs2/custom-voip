-- Mock of the FreeSWITCH `freeswitch` global for headless Lua testing.
--
-- mod_lua injects a `freeswitch` global into every script. Our routing
-- scripts (inbound_router.lua, trunk_outbound.lua, ...) call a small,
-- well-defined subset of it. This mock reproduces that subset so the real
-- production scripts can be loaded and executed outside FreeSWITCH.
--
-- Captured surface:
--   consoleLog(level, msg)          -- appended to recorder.logs
--   getGlobalVariable(key)          -- process-wide globals (SBC health cache)
--   setGlobalVariable(key, value)   -- "
--   API():execute(cmd, args)        -- stubbed, returns ""
--   API():executeString(line)       -- "" unless opts.api answers
--   Event(class, subclass)          -- fired events land in recorder.events
--   EventConsumer()                 -- pops opts.consumer_events
--
-- Usage:
--   local fwmock = require("mocks.freeswitch_mock")
--   local fw, rec = fwmock.new()
--   -- rec.logs       : list of {level=, msg=}
--   -- rec.globals    : table of global variables
local M = {}

function M.new(opts)
    opts = opts or {}
    local rec = {
        logs = {},
        globals = opts.globals or {},
        api_calls = {},
    }

    rec.events = {}

    -- opts.api(command_line) -> reply | nil : a spec's answers to API commands
    -- sent with executeString (nil = the default empty reply).
    -- opts.clock() -> milliseconds for API():getTime() (default: real time).
    local api = {}
    function api.execute(_, cmd, args)
        rec.api_calls[#rec.api_calls + 1] = { cmd = cmd, args = args }
        return ""
    end
    function api.executeString(_, s)
        rec.api_calls[#rec.api_calls + 1] = { cmd = "executeString", args = s }
        if opts.api then
            local reply = opts.api(s)
            if reply ~= nil then return reply end
        end
        return ""
    end
    function api.getTime(_)
        if opts.clock then return tostring(opts.clock()) end
        return tostring(os.time() * 1000)
    end

    local fw = {}

    function fw.consoleLog(level, msg)
        rec.logs[#rec.logs + 1] = { level = level, msg = msg }
    end

    function fw.getGlobalVariable(key)
        return rec.globals[key]
    end

    function fw.setGlobalVariable(key, value)
        rec.globals[key] = value
    end

    -- freeswitch.API() returns an API object with :execute / :executeString.
    function fw.API()
        return api
    end

    -- freeswitch.Event(class, subclass): fired events are appended to
    -- rec.events as { class=, subclass=, headers = {name = value}, body = }.
    function fw.Event(class, subclass)
        local e = { class = class, subclass = subclass, headers = {} }
        function e.addHeader(self, name, value) self.headers[name] = value end
        function e.addBody(self, body) self.body = body end
        function e.getHeader(self, name) return self.headers[name] end
        function e.fire(self) rec.events[#rec.events + 1] = self end
        return e
    end

    -- freeswitch.EventConsumer(...): pop() hands out opts.consumer_events in
    -- order ({ headers = {...} } tables), then nil.
    function fw.EventConsumer()
        local queue = opts.consumer_events or {}
        local c = {}
        function c.bind(_) return true end
        function c.pop(_)
            local item = table.remove(queue, 1)
            if not item then return nil end
            return { getHeader = function(_, name) return item.headers[name] end }
        end
        return c
    end

    function fw.msleep(_) end

    return fw, rec
end

return M
