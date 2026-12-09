-- pv_rec_upload.lua — uploads queued Programmable Voice recordings to the API
--
--   luarun pv_rec_upload.lua <recording id>   one recording, right after the
--                                             engine queued it (a few tries)
--   start-up script (no argument)             the sweeper: every minute,
--                                             everything still in the queue
--
-- Queue, claim and delete-after-acknowledge rules: lib/pv_rec.lua.

local function load_lib(name)
    local chunk = loadfile("/usr/local/freeswitch/scripts/lib/" .. name .. ".lua")
    if not chunk then return nil end
    local ok, mod = pcall(chunk)
    return ok and mod or nil
end

local json, pv_rec = load_lib("json"), load_lib("pv_rec")
if not json or not pv_rec then
    freeswitch.consoleLog("ERR", "[pv_rec_upload] libraries unavailable; recordings are not uploaded\n")
    return
end

local function env_int(name, default, low, high)
    local n = tonumber(os.getenv(name) or "")
    if not n then return default end
    return math.max(low, math.min(high, math.floor(n)))
end

local recorder = pv_rec.new({
    popen = io.popen, open = io.open, rename = os.rename, remove = os.remove,
    json = json, now = os.time,
    log = function(level, msg) freeswitch.consoleLog(level, "[pv_rec_upload] " .. msg .. "\n") end,
}, {
    dir = (os.getenv("PV_DIR") or "/dev/shm/pv") .. "/rec",
    api_host = os.getenv("API_HOST"),
    api_port = os.getenv("API_PORT") or "8000",
    secret = os.getenv("INGEST_SHARED_SECRET"),
    timeout = env_int("PV_REC_UPLOAD_TIMEOUT", 60, 5, 600),
    max_age = env_int("PV_REC_MAX_AGE_HOURS", 24, 1, 168) * 3600,
})

local id = argv and argv[1]
if id and id ~= "" then
    -- 0 s, 5 s, 20 s; whatever is still queued after that is the sweeper's.
    for _, wait_ms in ipairs({ 0, 5000, 20000 }) do
        if wait_ms > 0 then freeswitch.msleep(wait_ms) end
        if recorder.upload(id) ~= "retry" then break end
    end
    return
end

while true do
    local ok, err = pcall(recorder.sweep)
    if not ok then
        freeswitch.consoleLog("ERR", "[pv_rec_upload] sweep failed: " .. tostring(err) .. "\n")
    end
    freeswitch.msleep(60000)
end
