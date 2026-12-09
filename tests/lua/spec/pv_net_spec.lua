-- lib/pv_net.lua: the URL rule, the resolve-and-pin step and the curl request
-- (contract K9 item 3). No network: getent and curl are answered by the spec.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local LIB = helpers.scripts_dir .. "lib/"

local sanitize = dofile(LIB .. "sanitize.lua")
local internal_url = dofile(LIB .. "internal_url.lua")
local pv_net = dofile(LIB .. "pv_net.lua")

-- make(cfg) -> net, log
--   cfg.dns      host -> { ip, ... }
--   cfg.answer   { status=, body=, exit= } for the next curl
--   cfg.opts     overrides of the net options
local function make(cfg)
    cfg = cfg or {}
    local log = { popen = {}, configs = {}, removed = {}, files = {} }
    local clock = 0
    local deps = {
        sanitize = sanitize, internal_url = internal_url,
        now_ms = function() clock = clock + 5 return clock end,
        remove = function(path) log.removed[#log.removed + 1] = path log.files[path] = nil end,
        open = function(path)
            local data = log.files[path]
            if data == nil then return nil end
            return {
                read = function(_, n) return data:sub(1, n) end,
                seek = function() return #data end,
                close = function() end,
            }
        end,
        popen = function(cmd, mode)
            log.popen[#log.popen + 1] = cmd
            if cmd:find("getent", 1, true) then
                local host = cmd:match("%-%- '([^']*)'")
                local lines = {}
                for _, ip in ipairs((cfg.dns or {})[host] or {}) do lines[#lines + 1] = ip .. " STREAM" end
                return { read = function() return table.concat(lines, "\n") end, close = function() end }
            end
            assert(mode == "w", "curl must read its configuration from standard input")
            local buf = {}
            return {
                write = function(_, text) buf[#buf + 1] = text end,
                close = function()
                    log.configs[#log.configs + 1] = table.concat(buf)
                    local a = cfg.answer or { status = 200, body = "<Response/>" }
                    log.files[cmd:match("2>'([^']+)'")] =
                        string.format("%03d %.3f %d", a.status or 0, a.seconds or 0.25, a.exit or 0)
                    log.files[cmd:match(">'([^']+)'$")] = a.body or ""
                end,
            }
        end,
    }
    local opts = {
        dir = "/dev/shm/pv/f", api_host = "127.0.0.1", api_port = "8088", allow_http = false,
        platform_hosts = { "203.0.113.5", "10.0.0.1" }, token = "t",
    }
    for k, v in pairs(cfg.opts or {}) do opts[k] = v end
    return pv_net.new(deps, opts), log
end

describe("pv_net.check: which URLs may be fetched", function()
    it("resolves a public name and pins the request to that address", function()
        local net, log = make({ dns = { ["hooks.example.com"] = { "93.184.216.34", "93.184.216.35" } } })
        local t = assert(net.check("https://hooks.example.com/voice?x=1"))
        assert.are.equal("external", t.kind)
        assert.are.equal("93.184.216.34", t.pin)
        assert.are.equal(443, t.port)
        assert.is_true(helpers.contains(log.popen[1], "timeout 1 getent ahostsv4 -- 'hooks.example.com'"))
    end)

    it("refuses a name that resolves to a private, loopback or metadata address", function()
        for _, ip in ipairs({ "10.0.0.7", "127.0.0.1", "169.254.169.254", "192.168.1.9", "172.16.3.4",
                              "100.64.0.1", "0.0.0.0" }) do
            local net = make({ dns = { ["evil.example.com"] = { ip } } })
            local t, why, refused = net.check("https://evil.example.com/")
            assert.is_nil(t)
            assert.are.equal("private_address", why)
            assert.is_true(refused)
        end
    end)

    it("refuses when ANY address of the name is not public", function()
        local net = make({ dns = { ["mixed.example.com"] = { "93.184.216.34", "10.0.0.7" } } })
        local t, why, refused = net.check("https://mixed.example.com/")
        assert.is_nil(t)
        assert.are.equal("private_address", why)
        assert.is_true(refused)
    end)

    it("refuses this platform's own addresses even though they are public", function()
        local net = make({ dns = { ["self.example.com"] = { "203.0.113.5" } } })
        local _, why = net.check("https://self.example.com/")
        assert.is_not_nil(why)
        local net2 = make()
        assert.is_nil(net2.check("https://203.0.113.5/"))
    end)

    it("refuses IP literals in private ranges and odd IPv4 spellings without resolving", function()
        for _, url in ipairs({ "https://10.1.2.3/", "https://127.0.0.1/", "https://169.254.169.254/latest",
                               "https://2130706433/", "https://127.1/", "https://[::1]/",
                               "https://localhost/", "https://db.internal/", "https://api/" }) do
            local net, log = make()
            local t, _, refused = net.check(url)
            assert.is_nil(t)
            assert.is_true(refused)
            assert.are.equal(0, #log.popen)
        end
    end)

    it("a public IP literal is pinned to itself", function()
        local net, log = make()
        local t = assert(net.check("https://93.184.216.34:8443/a"))
        assert.are.equal("93.184.216.34", t.pin)
        assert.are.equal(0, #log.popen)
    end)

    it("refuses http unless the development flag is set; never file, ftp or userinfo", function()
        local net = make({ dns = { ["hooks.example.com"] = { "93.184.216.34" } } })
        local _, why, refused = net.check("http://hooks.example.com/")
        assert.are.equal("not_https", why)
        assert.is_true(refused)
        for _, url in ipairs({ "file:///etc/passwd", "ftp://hooks.example.com/", "gopher://x.example.com/",
                               "https://user:pw@hooks.example.com/", "https://hooks.example.com/a b" }) do
            local t, _, r = net.check(url)
            assert.is_nil(t)
            assert.is_true(r)
        end
        local dev = make({ dns = { ["hooks.example.com"] = { "93.184.216.34" } }, opts = { allow_http = true } })
        assert.is_not_nil(dev.check("http://hooks.example.com/"))
    end)

    it("the development flag does not open private addresses", function()
        local dev = make({ dns = { ["lan.example.com"] = { "192.168.1.20" } }, opts = { allow_http = true } })
        assert.is_nil(dev.check("http://lan.example.com/"))
    end)

    it("the platform API base is internal: http, not resolved, not pinned", function()
        local net, log = make()
        local t = assert(net.check("http://127.0.0.1:8088/ivr/webhook/42"))
        assert.are.equal("internal", t.kind)
        assert.is_nil(t.pin)
        assert.are.equal(0, #log.popen)
        assert.is_nil(net.check("http://127.0.0.1:80880/ivr/webhook/42"))
        assert.is_nil(net.check("https://127.0.0.1:8088/ivr/webhook/42"))
    end)

    it("a name that does not resolve is an error to retry, not a refusal", function()
        local net = make()
        local t, why, refused = net.check("https://nowhere.example.com/")
        assert.is_nil(t)
        assert.are.equal("dns_failure", why)
        assert.is_false(refused)
    end)
end)

describe("pv_net.request: the curl call", function()
    local DNS = { ["hooks.example.com"] = { "93.184.216.34" } }

    local function request(cfg, req)
        cfg.dns = cfg.dns or DNS
        local net, log = make(cfg)
        local target = assert(net.check(req.url))
        req.target = target
        return net.request(req), log
    end

    it("sends everything on standard input: nothing of the request is on the command line", function()
        local r, log = request({}, {
            url = "https://hooks.example.com/voice", method = "POST", body = "Digits=1%2A2",
            headers = { "X-Crag-Signature: t=1,v1=abc", "X-Ingest-Secret: never-here" }, timeout = 3,
        })
        assert.is_true(r.ok)
        local cmd = log.popen[#log.popen]
        for _, secret in ipairs({ "hooks.example.com", "v1=abc", "never-here", "Digits" }) do
            assert.is_false(helpers.contains(cmd, secret))
        end
        local config = log.configs[1]
        assert.is_true(helpers.contains(config, 'url = "https://hooks.example.com/voice"'))
        assert.is_true(helpers.contains(config, 'resolve = "hooks.example.com:443:93.184.216.34"'))
        assert.is_true(helpers.contains(config, 'proto = "=https"'))
        assert.is_true(helpers.contains(config, "max-redirs = 0"))
        assert.is_true(helpers.contains(config, "max-time = 3"))
        assert.is_true(helpers.contains(config, "globoff"))
        assert.is_true(helpers.contains(config, 'noproxy = "*"'))
        assert.is_true(helpers.contains(config, 'data-binary = "Digits=1%2A2"'))
        assert.is_false(helpers.contains(config, "location"))
    end)

    it("the internal base is fetched over http only, an external URL over https only", function()
        local _, log = request({}, { url = "http://127.0.0.1:8088/ivr/webhook/1", method = "GET", timeout = 3 })
        assert.is_true(helpers.contains(log.configs[1], 'proto = "=http"'))
        assert.is_false(helpers.contains(log.configs[1], "resolve ="))
    end)

    it("only a 2xx answer is a document", function()
        for status, err in pairs({ [301] = "redirect_not_followed", [302] = "redirect_not_followed",
                                   [404] = "http_404", [500] = "http_500", [503] = "http_503" }) do
            local r = request({ answer = { status = status, body = "<Response><Say>no</Say></Response>" } },
                { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
            assert.is_false(r.ok)
            assert.are.equal(err, r.error)
            assert.is_nil(r.body)
            assert.are.equal(status, r.status_code)
        end
        local ok = request({ answer = { status = 204, body = "" } },
            { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
        assert.is_true(ok.ok)
    end)

    it("names transport failures", function()
        for exit, err in pairs({ [6] = "dns_failure", [7] = "connect_failed", [28] = "timeout",
                                 [60] = "tls_failed", [1] = "protocol_not_allowed", [99] = "curl_99" }) do
            local r = request({ answer = { status = 0, exit = exit } },
                { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
            assert.is_false(r.ok)
            assert.are.equal(err, r.error)
        end
    end)

    it("caps the body at 64 KiB and removes its scratch files", function()
        local r, log = request({ answer = { status = 200, body = string.rep("a", 65537) } },
            { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
        assert.is_false(r.ok)
        assert.are.equal("too_large", r.error)
        assert.is_true(helpers.contains(log.popen[#log.popen], "head -c 65537"))
        assert.is_nil(next(log.files))
        local fits = request({ answer = { status = 200, body = string.rep("a", 65536) } },
            { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
        assert.is_true(fits.ok)
        assert.are.equal(65536, fits.bytes)
    end)

    it("reports latency and size", function()
        local r = request({ answer = { status = 200, body = "<Response/>", seconds = 1.234 } },
            { url = "https://hooks.example.com/voice", method = "POST", timeout = 3 })
        assert.are.equal(1234, r.latency_ms)
        assert.are.equal(11, r.bytes)
        assert.are.equal("<Response/>", r.body)
    end)

    it("a download keeps the body in the named file", function()
        local r, log = request({ answer = { status = 200, body = "RIFF....WAVEdata" } }, {
            url = "https://hooks.example.com/a.wav", method = "GET", timeout = 10,
            max_bytes = 1000, save_to = "/dev/shm/pv/media/k.part",
        })
        assert.is_true(r.ok)
        assert.is_nil(r.body)
        assert.are.equal("RIFF....WAVEdata", log.files["/dev/shm/pv/media/k.part"])
        assert.is_true(helpers.contains(log.popen[#log.popen], "mkdir -p '/dev/shm/pv/f' '/dev/shm/pv/media'"))
    end)
end)
