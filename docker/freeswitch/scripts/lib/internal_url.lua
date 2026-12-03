-- lib/internal_url.lua — "is this webhook URL our own API?" (contract C3)
--
-- FreeSWITCH reaches the API at http://<API_HOST>:<API_PORT>. The API writes
-- that same base into api_dids.voice_url for hosted call flows
-- (<FS_API_BASE_URL>/ivr/webhook/<flow_id>).
--
-- A URL is INTERNAL when its scheme + host + port equal exactly
-- http://<API_HOST>:<API_PORT>. For an internal URL:
--   * plain http is allowed whatever WEBHOOK_ALLOW_HTTP says, and
--   * it is the ONLY kind of URL that receives the X-Ingest-Secret header.
-- Every other URL is a customer URL: https only (unless WEBHOOK_ALLOW_HTTP=true)
-- and it NEVER receives the ingest secret.
--
-- The comparison is on the parsed authority, never on a prefix or substring, so
-- none of these are internal for API 127.0.0.1:8088:
--   http://127.0.0.1:8088@evil.example/     (userinfo trick)
--   http://127.0.0.1:80880/                 (port prefix)
--   http://127.0.0.1.evil.example:8088/     (host prefix)
--   https://127.0.0.1:8088/                 (scheme differs)
--
-- Pure Lua, no FreeSWITCH dependency (loadfile() pattern, unit-testable).

local M = {}

-- parse(url) -> { scheme=, host=, port=, rest= } | nil, reason
-- Only http and https. Userinfo, IPv6 literals, whitespace and control
-- characters are refused outright (none is needed for a webhook).
function M.parse(url)
    if type(url) ~= "string" or url == "" then return nil, "empty URL" end
    if url:find("[%s%c]") then return nil, "whitespace or control character in URL" end
    local scheme, authority, rest = url:match("^([%a][%w+.-]*)://([^/?#]*)(.*)$")
    if not scheme then return nil, "unsupported URL scheme" end
    scheme = scheme:lower()
    if scheme ~= "http" and scheme ~= "https" then return nil, "unsupported URL scheme" end
    if authority == "" then return nil, "missing host" end
    if authority:find("@", 1, true) then return nil, "userinfo is not allowed in a webhook URL" end
    if authority:find("[", 1, true) or authority:find("]", 1, true) then
        return nil, "IPv6 literal is not supported"
    end
    local host, port = authority:match("^([^:]+):(%d+)$")
    if not host then
        if authority:find(":", 1, true) then return nil, "bad port" end
        host = authority
        port = (scheme == "https") and "443" or "80"
    end
    local p = tonumber(port)
    if not p or p < 1 or p > 65535 then return nil, "bad port" end
    if not host:match("^[%w%.%-]+$") then return nil, "bad host" end
    return { scheme = scheme, host = host:lower(), port = p, rest = rest or "" }
end

-- is_internal(url, api_host, api_port) -> boolean
function M.is_internal(url, api_host, api_port)
    if type(api_host) ~= "string" or api_host == "" then return false end
    local want_port = tonumber(api_port)
    if not want_port then return false end
    local u = M.parse(url)
    if not u then return false end
    return u.scheme == "http" and u.host == api_host:lower() and u.port == want_port
end

-- check(url, opts) -> true, kind | false, reason
--   opts.api_host, opts.api_port : where FreeSWITCH reaches the API
--   opts.allow_http              : WEBHOOK_ALLOW_HTTP=true (dev only)
-- kind is "internal" or "external". The reason strings for a policy refusal
-- contain the word "refused" (callers do not retry a refusal).
function M.check(url, opts)
    opts = opts or {}
    local u, why = M.parse(url)
    if not u then return false, why end
    if M.is_internal(url, opts.api_host, opts.api_port) then
        return true, "internal"
    end
    if u.scheme == "https" then return true, "external" end
    if opts.allow_http then return true, "external" end
    return false, "non-HTTPS webhook URL refused (only the platform API base may use http)"
end

-- wants_ingest_secret(url, opts) -> boolean     true ONLY for the internal base.
function M.wants_ingest_secret(url, opts)
    opts = opts or {}
    return M.is_internal(url, opts.api_host, opts.api_port)
end

return M
