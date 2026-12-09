-- lib/sanitize.lua — the ONE sanitizer for customer-controlled text (contract C4)
--
-- Every TwiML text node / attribute and every ring-plan value that reaches
-- session:execute(), a dial string or a channel variable goes through this
-- module first. FreeSWITCH expands ${var} and ${func()} inside application
-- arguments and dial strings, "|" and "," separate bridge targets, "{}" and "[]"
-- carry channel-variable blocks, and CR/LF/NUL break out of API commands — so a
-- value containing any of them is REJECTED (never rewritten): the caller's verb
-- fails and the call continues to the next verb / error path.
--
-- Rejected everywhere:        $  {  }  `  |  [  ]  CR  LF  NUL
-- Rejected in dial positions: ,  (and any whitespace)
--
-- Every function returns the safe value, or nil + a short reason. No function
-- repairs a bad value by deleting the dangerous characters: that would let
-- "18005551212,sofia/external/x@evil" through as a different number.
--
-- Pure Lua, no FreeSWITCH dependency: loads under mod_lua (Lua 5.3) through the
-- loadfile() pattern and under the plain `lua` unit harness.

local M = {}

-- Characters that are never allowed in a value handed to FreeSWITCH.
-- (%z is not portable across Lua versions; NUL is tested with string.find plain.)
local FORBIDDEN_CLASS = "[%$%{%}`|%[%]\r\n]"

local function has_nul(s)
    return s:find("\0", 1, true) ~= nil
end

-- is_safe(value [, dial_position]) -> boolean
-- dial_position=true additionally rejects "," and whitespace.
function M.is_safe(value, dial_position)
    if type(value) ~= "string" then return false end
    if has_nul(value) then return false end
    if value:find(FORBIDDEN_CLASS) then return false end
    if dial_position then
        if value:find(",", 1, true) then return false end
        if value:find("%s") then return false end
    end
    return true
end

-- text(value) -> value | nil, reason
-- For free text that becomes an application argument or a channel variable
-- (TTS text, labels). Commas and spaces are allowed; the forbidden set is not.
function M.text(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if not M.is_safe(value, false) then return nil, "forbidden_character" end
    return value
end

-- spoken_text(value) -> value | nil, reason
-- <Say> text: line breaks, tabs and indentation inside a TwiML text node are
-- layout, not content, so every run of whitespace is folded to one space FIRST;
-- the value that reaches FreeSWITCH therefore never contains CR/LF. Everything
-- else follows text().
function M.spoken_text(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if has_nul(value) then return nil, "forbidden_character" end
    local folded = value:gsub("%s+", " "):gsub("^ +", ""):gsub(" +$", "")
    if folded == "" then return nil, "empty" end
    return M.text(folded)
end

-- token(value) -> value | nil, reason
-- A value used in a dial-string position (a {var=value} entry, an endpoint).
function M.token(value)
    if type(value) ~= "string" or value == "" then return nil, "empty" end
    if not M.is_safe(value, true) then return nil, "forbidden_character" end
    return value
end

-- digits(value) -> digits | nil, reason
-- Strictly a digit string with an optional leading "+" (which is dropped).
-- Spaces, dashes, dots and parentheses are tolerated as formatting ONLY when
-- nothing else is present, so "(617) 555-0100" is fine and
-- "6175550100,sofia/..." is not.
function M.digits(value)
    if type(value) == "number" then value = string.format("%d", value) end
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" then return nil, "empty" end
    if not s:match("^%+?[%d%s%-%.%(%)]+$") then return nil, "not_a_number" end
    local d = s:gsub("[^%d]", "")
    if d == "" then return nil, "not_a_number" end
    if #d > 15 then return nil, "too_long" end
    return d
end

-- extension(value) -> ext | nil, reason         (1-6 digits, nothing else)
function M.extension(value)
    if type(value) == "number" then value = string.format("%d", value) end
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if not s:match("^%d+$") or #s > 6 then return nil, "not_an_extension" end
    return s
end

-- nanp(value) -> ten_digits | nil, reason
-- A North American number in 10-digit, 1+10 or +1+10 form, with a valid
-- NPA ([2-9]XX) and NXX ([2-9]XX).
function M.nanp(value)
    local d, why = M.digits(value)
    if not d then return nil, why end
    if #d == 11 and d:sub(1, 1) == "1" then d = d:sub(2) end
    if #d ~= 10 then return nil, "not_nanp" end
    if not d:match("^[2-9]%d%d[2-9]%d%d%d%d%d%d$") then return nil, "not_nanp" end
    return d
end

-- pstn_target(value, international_enabled) -> dial_digits | nil, reason
-- A PSTN leg target. NANP numbers are returned as 10 digits. Anything else is
-- accepted (as E.164 digits without "+", 8-15 digits) ONLY when the customer
-- has international calling enabled. Premium / high-cost NANP screening is a
-- policy decision and lives in lib/outbound_policy.lua.
function M.pstn_target(value, international_enabled)
    local ten = M.nanp(value)
    if ten then return ten end
    if not international_enabled then return nil, "not_nanp" end
    local d, why = M.digits(value)
    if not d then return nil, why end
    if #d < 8 then return nil, "too_short" end
    if d:sub(1, 1) == "0" then return nil, "not_e164" end
    if d:sub(1, 1) == "1" then return nil, "not_nanp" end   -- +1 must be valid NANP
    return d
end

-- client_identity(value) -> identity | nil, reason      [A-Za-z0-9_.-]{1,64}
function M.client_identity(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if #s < 1 or #s > 64 then return nil, "bad_length" end
    if not s:match("^[%w_%.%-]+$") then return nil, "forbidden_character" end
    return s
end

-- voice_name(value) -> voice | nil     A TTS voice / language token.
function M.voice_name(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if #value < 1 or #value > 64 then return nil, "bad_length" end
    if not value:match("^[%w_%.%-]+$") then return nil, "forbidden_character" end
    return value
end

-- dtmf_key(value) -> key | nil      One DTMF key (0-9, *, #).
function M.dtmf_key(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if not value:match("^[%d%*#]$") then return nil, "not_a_dtmf_key" end
    return value
end

-- dtmf_string(value) -> keys | nil     Collected DTMF: 0-128 keys (0-9, *, #).
function M.dtmf_string(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if #value > 128 or not value:match("^[%d%*#]*$") then return nil, "not_dtmf" end
    return value
end

-- hangup_cause(value) -> cause | nil    A FreeSWITCH cause name (A-Z and _).
function M.hangup_cause(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    if #value < 1 or #value > 48 then return nil, "bad_length" end
    if not value:match("^[A-Z_]+$") then return nil, "not_a_cause" end
    return value
end

-- bounded_int(value, min, max, default) -> integer
-- Numeric attributes (timeouts, loops, lengths) are never passed through as
-- text: they are parsed, floored and clamped, and the default is used when the
-- value is not a number.
function M.bounded_int(value, min, max, default)
    local n = tonumber(value)
    if not n or n ~= n then return default end
    n = math.floor(n)
    if n < min then return min end
    if n > max then return max end
    return n
end

-- ---------------------------------------------------------------------------
-- Hosts
-- ---------------------------------------------------------------------------

-- Parse a dotted-quad IPv4 literal into four numbers, or nil.
local function parse_ipv4(host)
    local a, b, c, d = host:match("^(%d+)%.(%d+)%.(%d+)%.(%d+)$")
    if not a then return nil end
    a, b, c, d = tonumber(a), tonumber(b), tonumber(c), tonumber(d)
    if a > 255 or b > 255 or c > 255 or d > 255 then return nil end
    return a, b, c, d
end
M.parse_ipv4 = parse_ipv4

-- Is this IPv4 address one that must never be dialed or fetched on behalf of a
-- customer: this-network, RFC1918, CGNAT, loopback, link-local (the cloud
-- metadata address lives there), protocol/documentation/benchmark ranges,
-- multicast and reserved space.
local function ipv4_is_private(a, b, c, _d)
    if a == 0 or a == 10 or a == 127 then return true end
    if a == 100 and b >= 64 and b <= 127 then return true end
    if a == 169 and b == 254 then return true end
    if a == 172 and b >= 16 and b <= 31 then return true end
    if a == 192 and b == 168 then return true end
    if a == 192 and b == 0 and (c == 0 or c == 2) then return true end
    if a == 198 and (b == 18 or b == 19) then return true end
    if a == 198 and b == 51 and c == 100 then return true end
    if a == 203 and b == 0 and c == 113 then return true end
    if a >= 224 then return true end
    return false
end

-- public_host(host, platform_hosts) -> host_lower | nil, reason
-- `platform_hosts` is a list of this platform's own addresses / names (public
-- IPs, SBC and API hosts); a customer may not point a call or a fetch at them.
-- NOTE: a DNS name is checked syntactically only. This module cannot resolve
-- it, so a public-looking name that resolves to a private address is not
-- caught here; the API validates the same value at write time.
function M.public_host(host, platform_hosts)
    if type(host) ~= "string" or host == "" then return nil, "empty_host" end
    if #host > 253 then return nil, "host_too_long" end
    local h = host:lower()
    if not h:match("^[%w%.%-]+$") then return nil, "bad_host" end
    for _, own in ipairs(platform_hosts or {}) do
        if type(own) == "string" and own ~= "" and h == own:lower() then
            return nil, "platform_host"
        end
    end
    local a, b, c, d = parse_ipv4(h)
    if a then
        if ipv4_is_private(a, b, c, d) then return nil, "private_address" end
        return h
    end
    -- Anything made only of digits and dots that is not a valid dotted quad
    -- (e.g. "127.1", "2130706433") is an alternative IPv4 spelling: refuse it.
    if h:match("^[%d%.]+$") then return nil, "bad_host" end
    if h:sub(1, 1) == "." or h:sub(-1) == "." or h:find("..", 1, true) then
        return nil, "bad_host"
    end
    if not h:find(".", 1, true) then return nil, "unqualified_host" end   -- "localhost", "api"
    local tld = h:match("%.([%w%-]+)$") or ""
    if not tld:match("^%a[%w%-]*$") then return nil, "bad_host" end
    if tld == "local" or tld == "localhost" or tld == "internal" or tld == "lan"
        or tld == "home" or tld == "corp" or tld == "intranet" or tld == "invalid"
        or tld == "test" or tld == "example" then
        return nil, "internal_name"
    end
    return h
end

-- sip_uri(value, platform_hosts) -> "sip:user@host[:port]" | nil, reason
-- Exactly  sip:user@host[:port]  (the "sip:" prefix may be omitted). No "sips:",
-- no URI parameters or headers, no display name, no IPv6 literal, and the host
-- must pass public_host().
function M.sip_uri(value, platform_hosts)
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" then return nil, "empty" end
    if not M.is_safe(s, true) then return nil, "forbidden_character" end
    local rest = s:match("^[sS][iI][pP]:(.+)$")
    if not rest then
        if s:find(":", 1, true) and not s:match("^[^:@]+@[^:@]+:%d+$") then
            return nil, "unsupported_scheme"
        end
        rest = s
    end
    local user, hostport = rest:match("^([^@]+)@([^@]+)$")
    if not user then return nil, "bad_uri" end
    if #user > 64 or not user:match("^[%w_%.%+%-]+$") then return nil, "bad_user" end
    local host, port = hostport:match("^([^:]+):(%d+)$")
    if not host then
        if hostport:find(":", 1, true) then return nil, "bad_port" end
        host = hostport
    end
    if port then
        local p = tonumber(port)
        if not p or p < 1 or p > 65535 then return nil, "bad_port" end
    end
    local h, why = M.public_host(host, platform_hosts)
    if not h then return nil, why end
    if port then
        return string.format("sip:%s@%s:%d", user, h, tonumber(port))
    end
    return string.format("sip:%s@%s", user, h)
end

-- https_url(value) -> url | nil, reason
-- A media URL handed to a FreeSWITCH playback/MOH position: https only, no
-- whitespace, no forbidden characters, no userinfo.
function M.https_url(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" then return nil, "empty" end
    if not M.is_safe(s, true) then return nil, "forbidden_character" end
    local authority = s:match("^https://([^/?#]+)")
    if not authority then return nil, "not_https" end
    if authority:find("@", 1, true) then return nil, "userinfo_not_allowed" end
    return s
end

-- ws_url(value) -> url | nil, reason
-- A media-stream URL placed inside an API command line (uuid_audio_stream):
-- ws:// or wss://, one token, no forbidden characters, no userinfo.
function M.ws_url(value)
    if type(value) ~= "string" then return nil, "not_a_string" end
    local s = value:gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" then return nil, "empty" end
    if not M.is_safe(s, true) then return nil, "forbidden_character" end
    local authority = s:match("^wss?://([^/?#]+)")
    if not authority then return nil, "not_ws" end
    if authority:find("@", 1, true) then return nil, "userinfo_not_allowed" end
    return s
end

return M
