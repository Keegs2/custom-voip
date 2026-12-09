-- lib/pv_sign.lua against the shared signature vectors (contract K5):
-- tests/fixtures/pv_signature_vectors.json, the same file the API tests use.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local LIB = helpers.scripts_dir .. "lib/"

local json = dofile(LIB .. "json.lua")
local hmac = dofile(LIB .. "hmac_sha256.lua")
local sign = dofile(LIB .. "pv_sign.lua")

local function vectors()
    local f = assert(io.open(helpers.repo_root .. "tests/fixtures/pv_signature_vectors.json", "rb"))
    local doc = assert(json.decode(f:read("a")))
    f:close()
    return doc.vectors
end

describe("pv_sign: the K5 signature vectors", function()
    local all = vectors()

    it("has the vectors the contract asks for", function()
        assert.is_true(#all >= 8)
    end)

    for _, v in ipairs(all) do
        it("matches " .. v.name, function()
            local headers = sign.headers(hmac, {
                secrets = v.secrets, t = v.t, method = v.method, url = v.url,
                body = v.body, params = v.params,
            })
            assert.are.equal(v.expected["X-Crag-Signature"], headers["X-Crag-Signature"])
            assert.are.equal(v.expected["X-Revup-Signature"], headers["X-Revup-Signature"])
        end)
    end

    it("signs nothing without a secret", function()
        assert.is_nil(sign.headers(hmac, { secrets = {}, t = 1, method = "POST", url = "https://a.example/", body = "" }))
        assert.is_nil(sign.headers(hmac, { t = 1, method = "GET", url = "https://a.example/" }))
    end)

    it("orders keys by byte, whatever the locale", function()
        local keys = { "to", "To", "CallSid", "Callsid", "a", "B" }
        table.sort(keys, sign.bytewise)
        assert.are.same({ "B", "CallSid", "Callsid", "To", "a", "to" }, keys)
    end)
end)
