-- lib/pv_net.lua — every HTTP request the Programmable Voice engine makes to a
-- URL that came from a customer (contract K9 item 3)
--
-- One rule for the voice URL, the fallback URL, every action / redirect URL
-- inside a document and every <Play> media URL:
--
--   1. Parse the URL (lib/internal_url): http or https, no userinfo, no IPv6
--      literal, no whitespace or control character.
--   2. The platform API base (http://API_HOST:API_PORT, hosted call flows) is
--      "internal": fetched as it is, over http. Nothing else is.
--   3. Any other URL must be https (http only with WEBHOOK_ALLOW_HTTP=true) and
--      its host must be public: an IP literal is checked directly, a name is
--      RESOLVED here and every address it resolves to must be public. One
--      non-public address refuses the URL.
--   4. The request is PINNED to the address that was checked (curl --resolve),
--      so a second DNS answer cannot move it to a private address.
--   5. No redirect is followed. Only a 2xx answer is a document. The body is
--      capped. The whole exchange has a deadline.
--   6. Same origin for the platform API base: a URL that arrives INSIDE a
--      document (action, <Redirect>, media, wait, stream) may point at the
--      platform API base only when that document was itself fetched from the
--      platform API base. The caller says so: check(url, { internal = false })
--      refuses an internal URL like a private address ("platform_address").
--      URLs the platform stored itself (voice URL, fallback URL, a live
--      command) are checked without that restriction.
--
-- curl reads its configuration (URL, headers, body) from standard input: no
-- header value, signature or secret is ever on a command line. The body and
-- the status line are written to two files in the engine's tmpfs directory and
-- removed as soon as they are read.
--
-- IPv4 only: a host with no A record cannot be fetched.
--
-- All I/O comes in through `deps`, so the unit specs run it without a network:
--   deps.popen(cmd, mode)   io.popen
--   deps.open(path, mode)   io.open
--   deps.remove(path)       os.remove
--   deps.now_ms()           milliseconds, monotonic enough for deadlines
--   deps.sanitize           lib/sanitize
--   deps.internal_url       lib/internal_url

local M = {}

M.DOCUMENT_MAX_BYTES = 65536
local RESOLVE_SECONDS = 1
local RESOLVE_CACHE_MS = 60000

local function shq(s)
    return "'" .. tostring(s):gsub("'", "'\\''") .. "'"
end

-- A curl config-file string: double quoted, backslash escapes.
local function cfg(s)
    return '"' .. tostring(s):gsub("\\", "\\\\"):gsub('"', '\\"')
        :gsub("\n", "\\n"):gsub("\r", "\\r"):gsub("\t", "\\t") .. '"'
end

local CURL_ERRORS = {
    [1] = "protocol_not_allowed", [3] = "bad_url", [5] = "dns_failure", [6] = "dns_failure",
    [7] = "connect_failed", [22] = "http_error", [23] = "too_large", [28] = "timeout",
    [35] = "tls_failed", [47] = "redirect_not_followed", [51] = "tls_failed",
    [52] = "empty_reply", [56] = "connection_reset", [58] = "tls_failed",
    [60] = "tls_failed", [63] = "too_large",
}

-- new(deps, opts) -> net
--   opts.dir            tmpfs directory for the two transfer files
--   opts.api_host/port  the platform API base
--   opts.allow_http     WEBHOOK_ALLOW_HTTP=true (development only)
--   opts.platform_hosts this platform's own addresses (never a fetch target)
--   opts.token          a string unique to this call (file names)
function M.new(deps, opts)
    local net = {}
    local seq = 0
    local resolved = {}

    -- resolve(host) -> { ip, ... } | nil, code
    local function resolve(host)
        local hit = resolved[host]
        local now = deps.now_ms()
        if hit and now - hit.at < RESOLVE_CACHE_MS then return hit.ips end
        local cmd = string.format("timeout %d getent ahostsv4 -- %s 2>/dev/null",
            RESOLVE_SECONDS, shq(host))
        local ok, out = pcall(function()
            local p = deps.popen(cmd, "r")
            if not p then return nil end
            local text = p:read("*a")
            p:close()
            return text
        end)
        if not ok or type(out) ~= "string" then return nil, "dns_failure" end
        local ips, seen = {}, {}
        for line in out:gmatch("[^\n]+") do
            local ip = line:match("^(%S+)")
            if ip and not seen[ip] then
                seen[ip] = true
                ips[#ips + 1] = ip
            end
        end
        if #ips == 0 then return nil, "dns_failure" end
        resolved[host] = { at = now, ips = ips }
        return ips
    end

    -- is_internal(url) -> boolean    true only for the platform API base.
    function net.is_internal(url)
        return deps.internal_url.is_internal(url, opts.api_host, opts.api_port) and true or false
    end

    -- check(url [, rule]) -> target | nil, code, refused
    -- rule.internal == false: the platform API base is not allowed here (the
    -- URL came from a document that was not fetched from the platform).
    -- target = { url, scheme, host, port, kind = "internal"|"external", pin = ip|nil }
    -- `refused` is true when the URL is refused by policy (never retried, a
    -- `refused` event), false when it merely could not be resolved now.
    function net.check(url, rule)
        local u, why = deps.internal_url.parse(url)
        if not u then return nil, "bad_url:" .. tostring(why), true end
        local target = { url = url, scheme = u.scheme, host = u.host, port = u.port }
        if deps.internal_url.is_internal(url, opts.api_host, opts.api_port) then
            if type(rule) == "table" and rule.internal == false then
                return nil, "platform_address", true
            end
            target.kind = "internal"
            return target
        end
        target.kind = "external"
        if u.scheme ~= "https" and not opts.allow_http then
            return nil, "not_https", true
        end
        local host, hwhy = deps.sanitize.public_host(u.host, opts.platform_hosts)
        if not host then return nil, hwhy, true end
        if deps.sanitize.parse_ipv4(host) then
            target.pin = host
            return target
        end
        local ips, rwhy = resolve(host)
        if not ips then return nil, rwhy, false end
        for _, ip in ipairs(ips) do
            if not deps.sanitize.parse_ipv4(ip) then return nil, "dns_failure", false end
            local ok, pwhy = deps.sanitize.public_host(ip, opts.platform_hosts)
            if not ok then return nil, pwhy, true end
        end
        target.pin = ips[1]
        return target
    end

    local function read_all(path, limit)
        local f = deps.open(path, "rb")
        if not f then return nil end
        local data = f:read(limit)
        f:close()
        return data or ""
    end

    local function file_size(path)
        local f = deps.open(path, "rb")
        if not f then return nil end
        local size = f:seek("end")
        f:close()
        return size
    end

    -- request(req) -> result
    --   req.target     from check()
    --   req.method     "GET" | "POST"
    --   req.url        the URL to send (target.url, or with a query for GET)
    --   req.body       POST body
    --   req.headers    array of "Name: value"
    --   req.timeout    whole seconds for the exchange (1..60)
    --   req.max_bytes  body cap
    --   req.save_to    keep the body in this file instead of returning it
    -- result = { ok, status_code, body, bytes, latency_ms, error }
    function net.request(req)
        seq = seq + 1
        local base = string.format("%s/f_%s_%d", opts.dir, opts.token, seq)
        local meta_path = base .. ".meta"
        local body_path = req.save_to or (base .. ".body")
        local target = req.target
        local timeout = math.max(1, math.min(60, math.floor(req.timeout or 3)))
        local cap = req.max_bytes or M.DOCUMENT_MAX_BYTES

        local lines = {
            "url = " .. cfg(req.url),
            "request = " .. cfg(req.method),
            "max-time = " .. timeout,
            "connect-timeout = " .. math.min(timeout, 3),
            "max-redirs = 0",
            "max-filesize = " .. cap,
            "user-agent = " .. cfg("CragVoice/1.0"),
            -- No URL globbing ({a,b} / [1-3] in a customer URL is literal) and
            -- no proxy from the environment (it would defeat the pin).
            "globoff",
            'noproxy = "*"',
        }
        if target.kind == "internal" then
            lines[#lines + 1] = 'proto = "=http"'
        elseif opts.allow_http then
            lines[#lines + 1] = 'proto = "=http,https"'
        else
            lines[#lines + 1] = 'proto = "=https"'
        end
        if target.pin then
            lines[#lines + 1] = "resolve = " .. cfg(string.format("%s:%d:%s",
                target.host, target.port, target.pin))
        end
        for _, h in ipairs(req.headers or {}) do
            lines[#lines + 1] = "header = " .. cfg(h)
        end
        if req.method == "POST" then
            lines[#lines + 1] = "header = " .. cfg("Content-Type: application/x-www-form-urlencoded")
            lines[#lines + 1] = "data-binary = " .. cfg(req.body or "")
        end

        -- The status line goes to curl's standard error (%{stderr}); with -s
        -- nothing else is written there. head enforces the cap whatever the
        -- server claims about its length.
        local dirs = shq(opts.dir)
        if req.save_to then dirs = dirs .. " " .. shq(req.save_to:match("^(.*)/[^/]*$")) end
        local cmd = string.format(
            "umask 077; mkdir -p %s && curl -q -s -K - -o - "
            .. "-w '%%{stderr}%%{http_code} %%{time_total} %%{exitcode}' 2>%s | head -c %d >%s",
            dirs, shq(meta_path), cap + 1, shq(body_path))

        local started = deps.now_ms()
        local spawned = pcall(function()
            local p = deps.popen(cmd, "w")
            if not p then error("popen") end
            p:write(table.concat(lines, "\n") .. "\n")
            p:close()
        end)
        local meta = spawned and read_all(meta_path, 128) or nil
        deps.remove(meta_path)

        local result = { ok = false, status_code = 0, bytes = 0,
                         latency_ms = math.max(0, deps.now_ms() - started) }
        local function fail(code)
            deps.remove(body_path)
            result.error = code
            return result
        end
        if not spawned then return fail("spawn_failed") end

        local status, seconds, exit = (meta or ""):match("^(%d%d%d) ([%d%.]+) (%d+)")
        if not status then return fail("no_result") end
        result.status_code = tonumber(status)
        result.latency_ms = math.floor((tonumber(seconds) or 0) * 1000 + 0.5)
        exit = tonumber(exit)
        if exit ~= 0 and exit ~= 23 then
            return fail(CURL_ERRORS[exit] or ("curl_" .. exit))
        end
        if result.status_code >= 300 and result.status_code < 400 then
            return fail("redirect_not_followed")
        end
        if result.status_code < 200 or result.status_code >= 300 then
            return fail("http_" .. status)
        end

        if req.save_to then
            local size = file_size(body_path)
            if not size then return fail("no_result") end
            result.bytes = size
            if size > cap then return fail("too_large") end
            if size == 0 then return fail("empty_body") end
        else
            local body = read_all(body_path, cap + 1)
            if not body then return fail("no_result") end
            result.bytes = #body
            if #body > cap then return fail("too_large") end
            deps.remove(body_path)
            result.body = body
        end
        result.ok = true
        return result
    end

    return net
end

return M
