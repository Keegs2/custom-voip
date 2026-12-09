-- lib/pv_rec.lua — recordings of Programmable Voice calls (contract K9 item 13)
--
-- A recording is written to a TMPFS directory (memory only), queued for upload
-- to the API, and deleted when the API confirms it stored the audio. Nothing
-- is written to a disk, and no path ever leaves this module: a customer sees
-- only the recording id.
--
--   <dir>/<id>.wav     the audio (FreeSWITCH writes it)
--   <dir>/<id>.job     the queue entry (JSON), written when the file is closed
--   <dir>/<id>.claim   the same entry while one uploader works on it
--
-- Exactly one uploader works on an entry at a time (rename is the claim), and
-- the API ingest is idempotent on the recording id, so a retry after a lost
-- answer cannot store a recording twice.
--
-- The queue outlives the call: pv_rec_upload.lua uploads one entry right after
-- the call thread queued it and, as a start-up script, sweeps the directory
-- for the rest. It does not outlive the container (tmpfs).
--
--   deps.popen / deps.open / deps.rename / deps.remove   io and os
--   deps.json            lib/json
--   deps.now()           wall clock, seconds
--   deps.log(level, message)

local M = {}

local BYTES_PER_SECOND = 16000          -- 8 kHz, 16 bit, one channel
local HEADROOM_BYTES = 8 * 1024 * 1024
local STALE_CLAIM_MINUTES = 15
local ORPHAN_MINUTES = 30

local function shq(s)
    return "'" .. tostring(s):gsub("'", "'\\''") .. "'"
end

local function cfg(s)
    return '"' .. tostring(s):gsub("\\", "\\\\"):gsub('"', '\\"') .. '"'
end

-- A recording id is a UUID: the only thing ever placed in a file name.
function M.valid_id(id)
    return type(id) == "string"
        and id:match("^%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x$") ~= nil
end

-- new(deps, opts) -> rec
--   opts.dir          the tmpfs directory
--   opts.api_host / opts.api_port / opts.secret   the ingest endpoint
--   opts.timeout      seconds for one upload
--   opts.max_age      seconds a recording may wait before it is given up
function M.new(deps, opts)
    local rec = {}
    local dir = opts.dir

    local function run(cmd)
        local ok, out = pcall(function()
            local p = deps.popen(cmd, "r")
            if not p then return nil end
            local text = p:read("*a")
            p:close()
            return text
        end)
        if ok then return out end
        return nil
    end

    local function read(path)
        local f = deps.open(path, "rb")
        if not f then return nil end
        local text = f:read("*a")
        f:close()
        return text
    end

    local function exists(path)
        local f = deps.open(path, "rb")
        if not f then return false end
        f:close()
        return true
    end

    function rec.wav_path(id) return dir .. "/" .. id .. ".wav" end
    local function job_path(id) return dir .. "/" .. id .. ".job" end
    local function claim_path(id) return dir .. "/" .. id .. ".claim" end

    -- room_for(seconds, channels) -> true | false, reason
    -- The directory must exist, be a tmpfs and have room for the longest file
    -- this recording can become. Anything else refuses the recording.
    function rec.room_for(seconds, channels)
        local out = run(string.format(
            "umask 077; mkdir -p %s && stat -f -c '%%T %%a %%S' %s 2>/dev/null", shq(dir), shq(dir)))
        local kind, blocks, block_size = (out or ""):match("^(%S+) (%d+) (%d+)")
        if not kind then return false, "spool_unavailable" end
        if kind ~= "tmpfs" then return false, "spool_not_tmpfs" end
        local need = seconds * BYTES_PER_SECOND * channels + HEADROOM_BYTES
        if tonumber(blocks) * tonumber(block_size) < need then return false, "spool_full" end
        return true
    end

    -- size(id) -> bytes of the audio file, or nil when there is none
    function rec.size(id)
        local f = deps.open(rec.wav_path(id), "rb")
        if not f then return nil end
        local n = f:seek("end")
        f:close()
        return n
    end

    function rec.discard(id)
        deps.remove(rec.wav_path(id))
        deps.remove(job_path(id))
        deps.remove(claim_path(id))
    end

    -- enqueue(meta) -> boolean
    -- meta: recording_uuid, customer_id, call_uuid, call_sid, duration_ms,
    --       channels, source ('record'|'dial'), kind ('programmable'|'call')
    function rec.enqueue(meta)
        local id = meta.recording_uuid
        if not M.valid_id(id) then return false end
        meta.queued_at = deps.now()
        local ok, text = pcall(deps.json.encode, meta)
        if not ok then return false end
        local tmp = job_path(id) .. ".tmp"
        local f = deps.open(tmp, "w")
        if not f then return false end
        f:write(text)
        f:close()
        return deps.rename(tmp, job_path(id)) and true or false
    end

    -- post(meta) -> true when the API stored the audio
    local function post(meta)
        local id = meta.recording_uuid
        local resp, code = dir .. "/" .. id .. ".resp", dir .. "/" .. id .. ".code"
        local lines = {
            "url = " .. cfg(string.format("http://%s:%s/v1/recordings/ingest",
                opts.api_host, opts.api_port)),
            'proto = "=http"',
            'noproxy = "*"',
            "max-redirs = 0",
            "max-time = " .. opts.timeout,
            "header = " .. cfg("X-Ingest-Secret: " .. opts.secret),
            "form = " .. cfg("file=@" .. rec.wav_path(id) .. ";type=audio/wav"),
            "form-string = " .. cfg("recording_uuid=" .. id),
            "form-string = " .. cfg(string.format("customer_id=%d", meta.customer_id)),
            "form-string = " .. cfg("call_uuid=" .. tostring(meta.call_uuid)),
            "form-string = " .. cfg("call_sid=" .. tostring(meta.call_sid)),
            "form-string = " .. cfg(string.format("duration_ms=%d", meta.duration_ms or 0)),
            "form-string = " .. cfg(string.format("channels=%d", meta.channels or 1)),
            "form-string = " .. cfg("source=" .. tostring(meta.source)),
            "form-string = " .. cfg("kind=" .. tostring(meta.kind)),
        }
        local cmd = string.format(
            "umask 077; curl -q -s -K - -o %s -w '%%{stderr}%%{http_code}' 2>%s", shq(resp), shq(code))
        local spawned = pcall(function()
            local p = deps.popen(cmd, "w")
            if not p then error("popen") end
            p:write(table.concat(lines, "\n") .. "\n")
            p:close()
        end)
        local status = spawned and (read(code) or ""):match("^(%d%d%d)") or nil
        local body = spawned and read(resp) or nil
        deps.remove(code)
        deps.remove(resp)
        if not status or status:sub(1, 1) ~= "2" then
            return false, "http_" .. tostring(status or "none")
        end
        -- The ingest answers 200 for everything it received; only "ok" with an
        -- object key means the audio is stored.
        local answer = deps.json.decode(body or "")
        if type(answer) ~= "table" or answer.status ~= "ok" then return false, "not_accepted" end
        if type(answer.object_key) ~= "string" or answer.object_key == "" then
            return false, "audio_not_stored"
        end
        return true
    end

    -- upload(id) -> "done" | "retry" | "gone"
    --   done   stored by the API; audio and entry deleted
    --   retry  not stored; the entry is back in the queue
    --   gone   nothing to do (another uploader has it, or it was given up)
    function rec.upload(id)
        if not M.valid_id(id) then return "gone" end
        if not (opts.api_host and opts.api_host ~= "" and opts.secret and opts.secret ~= "") then
            deps.log("ERR", "recording upload is not configured (API_HOST / INGEST_SHARED_SECRET)")
            return "retry"
        end
        if not deps.rename(job_path(id), claim_path(id)) then return "gone" end
        local meta = deps.json.decode(read(claim_path(id)) or "")
        if type(meta) ~= "table" or meta.recording_uuid ~= id or not tonumber(meta.customer_id) then
            deps.log("ERR", "recording " .. id .. ": unreadable queue entry; audio deleted")
            rec.discard(id)
            return "gone"
        end
        if deps.now() - (tonumber(meta.queued_at) or 0) > opts.max_age then
            deps.log("ERR", string.format(
                "recording %s of customer %d was not accepted by the API within %d s; audio deleted",
                id, meta.customer_id, opts.max_age))
            rec.discard(id)
            return "gone"
        end
        local ok, stored, why = pcall(post, meta)
        if ok and stored then
            rec.discard(id)
            deps.log("INFO", "recording " .. id .. " stored by the API; local audio deleted")
            return "done"
        end
        deps.log("WARNING", string.format("recording %s not stored yet (%s); will retry",
            id, tostring(ok and why or stored)))
        deps.rename(claim_path(id), job_path(id))
        return "retry"
    end

    local function ids(pattern_cmd)
        local out, list = run(pattern_cmd), {}
        for line in (out or ""):gmatch("[^\n]+") do
            local id = line:match("([%x%-]+)%.%a+$")
            if M.valid_id(id) then list[#list + 1] = id end
        end
        return list
    end

    -- sweep() -> number of entries uploaded
    -- Returns claims whose uploader died to the queue, uploads every queued
    -- entry, and deletes audio that no entry refers to (a recording whose call
    -- thread died before it could queue it).
    function rec.sweep()
        local d = shq(dir)
        for _, id in ipairs(ids(string.format(
            "find %s -maxdepth 1 -name '*.claim' -cmin +%d 2>/dev/null", d, STALE_CLAIM_MINUTES))) do
            deps.rename(claim_path(id), job_path(id))
        end
        local done = 0
        for _, id in ipairs(ids(string.format("find %s -maxdepth 1 -name '*.job' 2>/dev/null", d))) do
            if rec.upload(id) == "done" then done = done + 1 end
        end
        for _, id in ipairs(ids(string.format(
            "find %s -maxdepth 1 -name '*.wav' -mmin +%d 2>/dev/null", d, ORPHAN_MINUTES))) do
            if not exists(job_path(id)) and not exists(claim_path(id)) then
                deps.log("ERR", "recording " .. id .. ": audio without a queue entry; deleted")
                deps.remove(rec.wav_path(id))
            end
        end
        return done
    end

    return rec
end

return M
