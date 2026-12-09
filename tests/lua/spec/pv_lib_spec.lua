-- lib/pv_event.lua (contract K3), lib/json.lua's encoder, and the queue of
-- lib/pv_rec.lua (contract K9 item 13). No file system: files live in a table.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local LIB = helpers.scripts_dir .. "lib/"

local json = dofile(LIB .. "json.lua")
local pv_event = dofile(LIB .. "pv_event.lua")
local pv_rec = dofile(LIB .. "pv_rec.lua")

describe("json.encode", function()
    it("writes objects with sorted keys, arrays, and escapes control characters", function()
        assert.are.equal('{"a":"x\\"y\\n\\u0001","b":[1,2,{"c":true}],"e":{},"f":1.5,"n":3}',
            json.encode({ a = 'x"y\n\1', b = { 1, 2, { c = true } }, n = 3, f = 1.5, e = {} }))
    end)

    it("round-trips through the decoder", function()
        local value = { type = "fetch", url = "https://a.example/?q=é&x=1", n = 1765238400123, ok = false }
        assert.are.same(value, json.decode(json.encode(value)))
    end)

    it("raises on what JSON cannot carry", function()
        assert.is_false(pcall(json.encode, { f = function() end }))
        assert.is_false(pcall(json.encode, { n = 0 / 0 }))
        assert.is_false(pcall(json.encode, { [{}] = 1 }))
    end)
end)

describe("pv_event", function()
    local function make()
        local fired = {}
        local n = 0
        local ev = pv_event.new({
            json = json,
            uuid = function() n = n + 1 return string.format("00000000-0000-4000-8000-%012d", n) end,
            now_ms = function() return 1765238400123 end,
            log = function() end,
            new_event = function(class, subclass)
                local e = { class = class, subclass = subclass, headers = {} }
                function e.addHeader(self, k, v) self.headers[k] = v end
                function e.addBody(self, b) self.body = b end
                function e.fire(self) fired[#fired + 1] = self end
                return e
            end,
        })
        return ev, fired
    end

    it("fires one CUSTOM pv::event with the K3 headers and a JSON body", function()
        local ev, fired = make()
        local id = ev.emit({ call_sid = "CA" .. string.rep("1", 32), customer_id = 7 }, "fetch",
            { purpose = "voice", status_code = 200 })
        assert.are.equal("00000000-0000-4000-8000-000000000001", id)
        local e = fired[1]
        assert.are.equal("CUSTOM", e.class)
        assert.are.equal("pv::event", e.subclass)
        assert.are.equal(id, e.headers["PV-Event-Id"])
        assert.are.equal("CA" .. string.rep("1", 32), e.headers["PV-Call-Sid"])
        assert.are.equal("7", e.headers["PV-Customer-Id"])
        assert.are.equal("2025-12-09T00:00:00.123Z", e.headers["PV-At"])
        assert.are.equal("fetch", e.headers["PV-Type"])
        assert.are.equal('{"purpose":"voice","status_code":200}', e.body)
    end)

    it("each event has its own id", function()
        local ev, fired = make()
        ev.emit({ call_sid = "CAx", customer_id = 1 }, "call.ringing", {})
        ev.emit({ call_sid = "CAx", customer_id = 1 }, "call.answered", {})
        assert.is_true(fired[1].headers["PV-Event-Id"] ~= fired[2].headers["PV-Event-Id"])
        assert.are.equal("{}", fired[1].body)
    end)

    it("keeps the body within 8 KiB", function()
        local ev, fired = make()
        ev.emit({ call_sid = "CAx", customer_id = 1 }, "verb", { attrs = { action = string.rep("a", 9000) } })
        assert.are.equal('{"truncated":true}', fired[1].body)
    end)

    it("never raises into the call", function()
        local ev = pv_event.new({
            json = json, uuid = function() error("no uuid") end, now_ms = function() return 0 end,
            log = function() end, new_event = function() error("no events") end,
        })
        assert.is_nil(ev.emit({ call_sid = "CAx", customer_id = 1 }, "verb", {}))
    end)

    it("cuts a long query string and a long URL", function()
        local long = "https://a.example/p?" .. string.rep("k=v&", 200)
        local safe = pv_event.safe_url(long)
        assert.are.equal(#"https://a.example/p?" + 256, #safe)
        assert.are.equal("https://a.example/p?x=1", pv_event.safe_url("https://a.example/p?x=1"))
        assert.is_nil(pv_event.safe_url(""))
        assert.is_nil(pv_event.safe_url(nil))
    end)

    it("derives the call SID from the channel UUID", function()
        assert.are.equal("CA11111111222243338444555555555555",
            pv_event.call_sid("11111111-2222-4333-8444-555555555555"))
        assert.are.equal("CAabcdef00222243338444555555555555",
            pv_event.call_sid("ABCDEF00-2222-4333-8444-555555555555"))
        assert.is_nil(pv_event.call_sid("not-a-uuid"))
        assert.is_nil(pv_event.call_sid(nil))
    end)
end)

describe("pv_rec: the recording queue", function()
    local ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    local DIR = "/dev/shm/pv/rec"

    -- make(cfg) -> rec, state
    --   cfg.answer   { status=, body= } of the API for the next upload
    --   cfg.stat     reply of the tmpfs check
    --   cfg.find     pattern -> list of file names `find` reports
    local function make(cfg)
        cfg = cfg or {}
        local st = { files = {}, configs = {}, cmds = {}, logs = {}, now = 1000000 }
        local deps = {
            json = json,
            now = function() return st.now end,
            log = function(level, msg) st.logs[#st.logs + 1] = level .. " " .. msg end,
            open = function(path, mode)
                if mode == "w" then
                    local buf = {}
                    return { write = function(_, t) buf[#buf + 1] = t end,
                             close = function() st.files[path] = table.concat(buf) end }
                end
                local data = st.files[path]
                if data == nil then return nil end
                return { read = function() return data end, seek = function() return #data end,
                         close = function() end }
            end,
            rename = function(from, to)
                if st.files[from] == nil then return nil end
                st.files[to], st.files[from] = st.files[from], nil
                return true
            end,
            remove = function(path) st.files[path] = nil end,
            popen = function(cmd, mode)
                st.cmds[#st.cmds + 1] = cmd
                if cmd:find("stat -f", 1, true) then
                    return { read = function() return cfg.stat or "tmpfs 262144 4096\n" end, close = function() end }
                end
                if cmd:find("^find ") then
                    local out = ""
                    for pattern, names in pairs(cfg.find or {}) do
                        if cmd:find(pattern, 1, true) then out = table.concat(names, "\n") end
                    end
                    return { read = function() return out end, close = function() end }
                end
                assert(mode == "w", "curl must read its configuration from standard input")
                local buf = {}
                return {
                    write = function(_, t) buf[#buf + 1] = t end,
                    close = function()
                        st.configs[#st.configs + 1] = table.concat(buf)
                        local a = cfg.answer or { status = 200, body = '{"status":"ok","object_key":"k/1.wav"}' }
                        st.files[cmd:match("2>'([^']+)'")] = string.format("%03d", a.status)
                        st.files[cmd:match("%-o '([^']+)'")] = a.body or ""
                    end,
                }
            end,
        }
        local rec = pv_rec.new(deps, {
            dir = DIR, api_host = "10.0.0.9", api_port = "8000",
            secret = "ingest-secret-for-tests-0123456789abcdef", timeout = 60, max_age = 86400,
        })
        return rec, st, cfg
    end

    local function queued(rec, st)
        st.files[rec.wav_path(ID)] = string.rep("x", 16044)
        assert.is_true(rec.enqueue({
            recording_uuid = ID, customer_id = 7, call_uuid = "u-1", call_sid = "CAx",
            duration_ms = 1000, channels = 1, source = "record", kind = "programmable",
        }))
    end

    it("records only into a tmpfs with room for the longest file", function()
        assert.is_true((make()).room_for(3600, 1))
        local on_disk = make({ stat = "ext2/ext3 9999999 4096\n" })
        local ok, why = on_disk.room_for(60, 1)
        assert.is_false(ok)
        assert.are.equal("spool_not_tmpfs", why)
        local full = make({ stat = "tmpfs 1000 4096\n" })
        ok, why = full.room_for(3600, 2)
        assert.is_false(ok)
        assert.are.equal("spool_full", why)
        local missing = make({ stat = "" })
        ok, why = missing.room_for(60, 1)
        assert.is_false(ok)
        assert.are.equal("spool_unavailable", why)
    end)

    it("uploads with the secret on standard input and deletes after the API stored the audio", function()
        local rec, st = make()
        queued(rec, st)
        assert.are.equal("done", rec.upload(ID))
        assert.is_nil(next(st.files))
        local config = st.configs[1]
        assert.is_true(helpers.contains(config, 'url = "http://10.0.0.9:8000/v1/recordings/ingest"'))
        assert.is_true(helpers.contains(config, "X-Ingest-Secret: ingest-secret-for-tests-0123456789abcdef"))
        assert.is_true(helpers.contains(config, 'form = "file=@' .. DIR .. "/" .. ID .. '.wav;type=audio/wav"'))
        assert.is_true(helpers.contains(config, 'form-string = "recording_uuid=' .. ID .. '"'))
        assert.is_true(helpers.contains(config, 'form-string = "customer_id=7"'))
        assert.is_true(helpers.contains(config, 'form-string = "source=record"'))
        for _, cmd in ipairs(st.cmds) do
            assert.is_false(helpers.contains(cmd, "ingest-secret"))
        end
    end)

    it("keeps the audio and the entry when the API did not store it", function()
        for _, answer in ipairs({
            { status = 503, body = "" },
            { status = 401, body = "" },
            { status = 200, body = '{"status":"error","detail":"internal processing error"}' },
            { status = 200, body = '{"status":"ok","recording_id":4,"object_key":null}' },
            { status = 200, body = "not json" },
        }) do
            local rec, st = make({ answer = answer })
            queued(rec, st)
            assert.are.equal("retry", rec.upload(ID))
            assert.is_not_nil(st.files[rec.wav_path(ID)])
            assert.is_not_nil(st.files[DIR .. "/" .. ID .. ".job"])
            assert.is_nil(st.files[DIR .. "/" .. ID .. ".claim"])
        end
    end)

    it("one uploader at a time: a claimed entry is left alone", function()
        local rec, st = make()
        queued(rec, st)
        st.files[DIR .. "/" .. ID .. ".claim"] = st.files[DIR .. "/" .. ID .. ".job"]
        st.files[DIR .. "/" .. ID .. ".job"] = nil
        assert.are.equal("gone", rec.upload(ID))
        assert.are.equal(0, #st.configs)
        assert.is_not_nil(st.files[rec.wav_path(ID)])
    end)

    it("gives up after the maximum age and deletes the audio", function()
        local rec, st = make({ answer = { status = 503 } })
        queued(rec, st)
        st.now = st.now + 86401
        assert.are.equal("gone", rec.upload(ID))
        assert.is_nil(next(st.files))
        assert.are.equal(0, #st.configs)
        assert.is_true(helpers.contains(st.logs[#st.logs], "audio deleted"))
    end)

    it("refuses ids that are not UUIDs (a file name is never built from anything else)", function()
        local rec, st = make()
        assert.are.equal("gone", rec.upload("../../etc/passwd"))
        assert.is_false(rec.enqueue({ recording_uuid = "x; rm -rf /", customer_id = 7 }))
        assert.are.equal(0, #st.cmds)
    end)

    it("the sweep requeues stale claims, uploads the queue and deletes orphaned audio", function()
        local ORPHAN = "99999999-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        local rec, st = make({ find = {
            ["*.claim"] = { DIR .. "/" .. ID .. ".claim" },
            ["*.job"] = { DIR .. "/" .. ID .. ".job" },
            ["*.wav"] = { DIR .. "/" .. ORPHAN .. ".wav" },
        } })
        queued(rec, st)
        st.files[DIR .. "/" .. ID .. ".claim"] = st.files[DIR .. "/" .. ID .. ".job"]
        st.files[DIR .. "/" .. ID .. ".job"] = nil
        st.files[rec.wav_path(ORPHAN)] = "x"
        assert.are.equal(1, rec.sweep())
        assert.is_nil(next(st.files))
    end)
end)
