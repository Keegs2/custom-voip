-- lib/pv_event.lua — the facts the Programmable Voice engine reports (contract K3)
--
-- One FreeSWITCH event per fact: CUSTOM, subclass pv::event, headers
-- PV-Event-Id / PV-Call-Sid / PV-Customer-Id / PV-At / PV-Type, body = one JSON
-- object of at most 8 KiB. The API's event consumer stores each event once,
-- keyed by PV-Event-Id.
--
-- Nothing secret is ever put in an event: no signing secret, no signature
-- value, no ingest secret, no SIP credential. URLs go through safe_url().
--
--   deps.new_event(class, subclass) -> event with addHeader / addBody / fire
--   deps.json                          lib/json (encode)
--   deps.uuid()                        a new UUIDv4 string
--   deps.now_ms()                      wall clock, milliseconds since the epoch
--   deps.log(level, message)

local M = {}

M.SUBCLASS = "pv::event"
M.MAX_BODY = 8192
local MAX_QUERY = 256
local MAX_URL = 2048

-- safe_url(url) -> string | nil
-- The URL with its query string cut after 256 characters (and the whole value
-- after 2048), for an event or a log line.
function M.safe_url(url)
    if type(url) ~= "string" or url == "" then return nil end
    local head, query = url:match("^([^?]*)%?(.*)$")
    if head and #query > MAX_QUERY then
        url = head .. "?" .. query:sub(1, MAX_QUERY)
    end
    if #url > MAX_URL then url = url:sub(1, MAX_URL) end
    return url
end

-- iso_utc(ms) -> "2026-12-09T14:03:07.123Z"
function M.iso_utc(ms)
    local seconds = math.floor(ms / 1000)
    return os.date("!%Y-%m-%dT%H:%M:%S", seconds)
        .. string.format(".%03dZ", math.floor(ms - seconds * 1000))
end

-- call_sid(uuid) -> "CA" .. 32 hex | nil      (contract K1)
function M.call_sid(uuid)
    if type(uuid) ~= "string" then return nil end
    local hex = uuid:lower():gsub("-", "")
    if #hex ~= 32 or not hex:match("^%x+$") then return nil end
    return "CA" .. hex
end

function M.new(deps)
    local ev = {}

    -- emit(ids, kind, detail) -> event id | nil
    --   ids.call_sid, ids.customer_id
    -- Never raises: a call is not disturbed because an event could not be sent.
    function ev.emit(ids, kind, detail)
        local ok, result = pcall(function()
            local body = deps.json.encode(detail or {})
            if #body > M.MAX_BODY then
                body = deps.json.encode({ truncated = true })
            end
            local id = deps.uuid()
            local e = deps.new_event("CUSTOM", M.SUBCLASS)
            e:addHeader("PV-Event-Id", id)
            e:addHeader("PV-Call-Sid", tostring(ids.call_sid))
            e:addHeader("PV-Customer-Id", string.format("%d", ids.customer_id))
            e:addHeader("PV-At", M.iso_utc(deps.now_ms()))
            e:addHeader("PV-Type", kind)
            e:addBody(body)
            e:fire()
            return id
        end)
        if ok then return result end
        deps.log("ERR", "event " .. tostring(kind) .. " not sent: " .. tostring(result))
        return nil
    end

    return ev
end

return M
