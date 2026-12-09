-- lib/pv_sign.lua — webhook signatures for Programmable Voice (contract K5)
--
-- Every request the engine sends to a customer URL carries both headers:
--
--   X-Revup-Signature   the legacy scheme (docs/WEBHOOK_SIGNING.md), computed
--                       with the newest secret:
--                         base64(HMAC-SHA256(secret, signing_string))
--                         POST: url .. (key .. value for each form field,
--                               keys sorted bytewise, decoded values)
--                         GET:  the URL exactly as sent
--   X-Crag-Signature    t=<unix seconds>,v1=<hex>[,v1=<hex>]
--                         v1 = lower-case hex HMAC-SHA256(secret, "<t>." .. payload)
--                         one v1 per unretired secret, newest first
--                         payload = the exact body bytes (POST) or the exact
--                         URL as sent (GET)
--
-- The signer never re-encodes anything: it signs the bytes the caller sends.
-- Checked against tests/fixtures/pv_signature_vectors.json (the same file the
-- API tests use). Pure Lua; `hmac` is lib/hmac_sha256.

local M = {}

-- Bytewise string order. The `<` operator on strings follows the process
-- locale; the signature must not.
local function bytewise(a, b)
    local n = math.min(#a, #b)
    for i = 1, n do
        local x, y = a:byte(i), b:byte(i)
        if x ~= y then return x < y end
    end
    return #a < #b
end
M.bytewise = bytewise

-- headers(hmac, args) -> { ["X-Revup-Signature"] = , ["X-Crag-Signature"] = } | nil
--   args.secrets : array of secrets, newest first (empty or nil -> nil: unsigned)
--   args.t       : unix seconds
--   args.method  : "POST" | "GET"
--   args.url     : the URL exactly as sent (for GET it includes the query)
--   args.body    : the exact request body (POST)
--   args.params  : the decoded form fields (POST), for the legacy header
function M.headers(hmac, args)
    local secrets = args.secrets
    if type(secrets) ~= "table" or #secrets == 0 then return nil end
    local t = string.format("%d", args.t)
    local is_get = args.method == "GET"

    local legacy = args.url
    if not is_get then
        local keys = {}
        for k in pairs(args.params or {}) do keys[#keys + 1] = k end
        table.sort(keys, bytewise)
        local parts = { args.url }
        for _, k in ipairs(keys) do
            parts[#parts + 1] = k .. tostring(args.params[k])
        end
        legacy = table.concat(parts)
    end

    local payload = t .. "." .. (is_get and args.url or (args.body or ""))
    local crag = { "t=" .. t }
    for _, secret in ipairs(secrets) do
        crag[#crag + 1] = "v1=" .. hmac.hex(hmac.hmac_sha256(secret, payload))
    end

    return {
        ["X-Revup-Signature"] = hmac.sign(secrets[1], legacy),
        ["X-Crag-Signature"] = table.concat(crag, ","),
    }
end

return M
