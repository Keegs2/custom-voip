-- lib/internal_url.lua — the internal-URL rule (contract C3).
--
-- A webhook URL whose scheme + host + port equals http://<API_HOST>:<API_PORT>
-- is internal: plain http is allowed for it whatever WEBHOOK_ALLOW_HTTP says,
-- and it is the only kind of URL that receives X-Ingest-Secret.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local U = assert(loadfile(helpers.scripts_dir .. "lib/internal_url.lua"))()

local API = { api_host = "127.0.0.1", api_port = "8088", allow_http = false }

describe("internal_url.is_internal", function()
    it("matches the API base exactly, any path", function()
        assert.is_true(U.is_internal("http://127.0.0.1:8088/ivr/webhook/42", "127.0.0.1", "8088"))
        assert.is_true(U.is_internal("http://127.0.0.1:8088/status", "127.0.0.1", 8088))
        assert.is_true(U.is_internal("http://127.0.0.1:8088", "127.0.0.1", "8088"))
        assert.is_true(U.is_internal("HTTP://API.Internal.Example:8000/x", "api.internal.example", "8000"))
    end)

    it("treats a default port as that port", function()
        assert.is_true(U.is_internal("http://10.0.0.5/ivr/webhook/1", "10.0.0.5", "80"))
        assert.is_false(U.is_internal("http://10.0.0.5/ivr/webhook/1", "10.0.0.5", "8088"))
    end)

    local not_internal = {
        ["different port"]        = "http://127.0.0.1:8000/ivr/webhook/42",
        ["port prefix"]           = "http://127.0.0.1:80880/ivr/webhook/42",
        ["https to the API"]      = "https://127.0.0.1:8088/ivr/webhook/42",
        ["host prefix"]           = "http://127.0.0.1.evil.example:8088/ivr/webhook/42",
        ["userinfo trick"]        = "http://127.0.0.1:8088@evil.example/ivr/webhook/42",
        ["userinfo trick 2"]      = "http://evil.example@127.0.0.1:8088/ivr/webhook/42",
        ["path looks internal"]   = "https://evil.example/ivr/webhook/42",
        ["old compose hostname"]  = "http://api:8000/ivr/webhook/42",
        ["customer https"]        = "https://hooks.example.com/voice",
        ["whitespace"]            = "http://127.0.0.1:8088/ivr/webhook/42 x",
        ["not a url"]             = "127.0.0.1:8088/ivr/webhook/42",
        ["other scheme"]          = "ws://127.0.0.1:8088/ws/ai-agent",
    }
    for label, url in pairs(not_internal) do
        it("is false for: " .. label, function()
            assert.is_false(U.is_internal(url, "127.0.0.1", "8088"))
            assert.is_false(U.wants_ingest_secret(url, API))
        end)
    end

    it("is false when the API address is not configured", function()
        assert.is_false(U.is_internal("http://127.0.0.1:8088/x", nil, "8088"))
        assert.is_false(U.is_internal("http://127.0.0.1:8088/x", "", "8088"))
        assert.is_false(U.is_internal("http://127.0.0.1:8088/x", "127.0.0.1", nil))
    end)
end)

describe("internal_url.check (fetch policy)", function()
    it("allows the internal base over plain http with WEBHOOK_ALLOW_HTTP=false", function()
        local ok, kind = U.check("http://127.0.0.1:8088/ivr/webhook/42", API)
        assert.is_true(ok)
        assert.are.equal("internal", kind)
    end)

    it("allows a customer https URL and marks it external", function()
        local ok, kind = U.check("https://hooks.example.com/voice", API)
        assert.is_true(ok)
        assert.are.equal("external", kind)
    end)

    it("refuses a customer http URL unless WEBHOOK_ALLOW_HTTP=true", function()
        local ok, why = U.check("http://hooks.example.com/voice", API)
        assert.is_false(ok)
        assert.matches("refused", why)
        local ok2, kind2 = U.check("http://hooks.example.com/voice",
            { api_host = "127.0.0.1", api_port = "8088", allow_http = true })
        assert.is_true(ok2)
        assert.are.equal("external", kind2)
    end)

    it("WEBHOOK_ALLOW_HTTP=true never makes an external URL internal", function()
        local opts = { api_host = "127.0.0.1", api_port = "8088", allow_http = true }
        assert.is_false(U.wants_ingest_secret("http://hooks.example.com/voice", opts))
        assert.is_false(U.wants_ingest_secret("http://127.0.0.1:9999/x", opts))
    end)

    it("refuses userinfo, other schemes and malformed URLs", function()
        assert.is_false((U.check("http://127.0.0.1:8088@evil.example/", API)))
        assert.is_false((U.check("ftp://hooks.example.com/voice", API)))
        assert.is_false((U.check("https://[::1]/voice", API)))
        assert.is_false((U.check("https://hooks.example.com:0/voice", API)))
        assert.is_false((U.check("", API)))
        assert.is_false((U.check(nil, API)))
    end)
end)
