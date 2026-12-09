-- lib/sanitize.lua — the single sanitizer for customer text (contract C4).
--
-- A value that contains  $ { } ` | [ ] CR LF NUL  (and "," or whitespace in a
-- dial-string position) is REJECTED — never repaired by deleting characters.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local S = assert(loadfile(helpers.scripts_dir .. "lib/sanitize.lua"))()

describe("sanitize.is_safe / text: the forbidden set", function()
    local bad = {
        "${webhook_signing_secret}", "a$b", "a{b", "a}b", "a`b", "a|b",
        "a[b", "a]b", "line1\rline2", "line1\nline2", "nul\0byte",
    }
    for _, v in ipairs(bad) do
        it("rejects " .. v:gsub("%c", "?"), function()
            assert.is_false(S.is_safe(v))
            assert.is_nil(S.text(v))
        end)
    end

    it("accepts ordinary prose, including commas and punctuation", function()
        assert.is_true(S.is_safe("Hello, welcome. Press 1 for sales; 2 for support!"))
        assert.are.equal("Thanks - goodbye.", S.text("Thanks - goodbye."))
    end)

    it("rejects a comma and whitespace only in a dial-string position", function()
        assert.is_true(S.is_safe("a,b"))
        assert.is_false(S.is_safe("a,b", true))
        assert.is_false(S.is_safe("a b", true))
        assert.is_nil(S.token("user,sip_h_X-Evil=1"))
        assert.are.equal("s3cret-Value_1", S.token("s3cret-Value_1"))
    end)

    it("rejects non-strings", function()
        assert.is_false(S.is_safe(nil))
        assert.is_false(S.is_safe(42))
        assert.is_nil(S.text({}))
    end)
end)

describe("sanitize.spoken_text (<Say>)", function()
    it("folds layout line breaks to spaces before the check", function()
        assert.are.equal("Hello there. Goodbye.", S.spoken_text("  Hello there.\n   Goodbye.\r\n"))
    end)

    it("still rejects variable expansion and separators", function()
        assert.is_nil(S.spoken_text("Your code is ${customer_id}"))
        assert.is_nil(S.spoken_text("flite|kal|injected"))
        assert.is_nil(S.spoken_text("a{b}"))
    end)

    it("rejects empty / whitespace-only text", function()
        assert.is_nil(S.spoken_text(""))
        assert.is_nil(S.spoken_text(" \n\t "))
    end)
end)

describe("sanitize.digits / extension / nanp", function()
    it("accepts formatted numbers and returns digits only", function()
        assert.are.equal("16175550100", S.digits("+1 (617) 555-0100"))
        assert.are.equal("6175550100", S.digits("617.555.0100"))
        assert.are.equal("100", S.digits(100))
    end)

    it("rejects anything that is not just a number", function()
        assert.is_nil(S.digits("6175550100,sofia/external/1@evil.example"))
        assert.is_nil(S.digits("6175550100|6175550101"))
        assert.is_nil(S.digits("617555${x}"))
        assert.is_nil(S.digits("sip:6175550100@host"))
        assert.is_nil(S.digits("*67"))
        assert.is_nil(S.digits(""))
        assert.is_nil(S.digits("1234567890123456"))   -- > 15 digits
    end)

    it("extension is 1-6 digits and nothing else", function()
        assert.are.equal("100", S.extension("100"))
        assert.are.equal("100", S.extension(100))
        assert.is_nil(S.extension("1234567"))
        assert.is_nil(S.extension("1,loopback/9/default"))
        assert.is_nil(S.extension("+100"))
        assert.is_nil(S.extension("10a"))
    end)

    it("nanp accepts 10 / 1+10 / +1+10 with a valid NPA and NXX", function()
        assert.are.equal("6175550100", S.nanp("6175550100"))
        assert.are.equal("6175550100", S.nanp("16175550100"))
        assert.are.equal("6175550100", S.nanp("+1 617 555 0100"))
        assert.is_nil(S.nanp("1175550100"))     -- NPA starts with 1
        assert.is_nil(S.nanp("6171550100"))     -- NXX starts with 1
        assert.is_nil(S.nanp("442071234567"))   -- UK
        assert.is_nil(S.nanp("61755501"))
    end)

    it("pstn_target: NANP always, anything else only with international", function()
        assert.are.equal("6175550100", S.pstn_target("+16175550100", false))
        assert.is_nil(S.pstn_target("+442071234567", false))
        assert.are.equal("442071234567", S.pstn_target("+442071234567", true))
        assert.is_nil(S.pstn_target("+11175550100", true))   -- +1 must be valid NANP
        assert.is_nil(S.pstn_target("0123456789", true))
        assert.is_nil(S.pstn_target("1234567", true))
    end)
end)

describe("sanitize: small tokens", function()
    it("client identity is [A-Za-z0-9_.-]{1,64}", function()
        assert.are.equal("alice.smith-01", S.client_identity(" alice.smith-01 "))
        assert.is_nil(S.client_identity("alice@evil.example"))
        assert.is_nil(S.client_identity("a/b"))
        assert.is_nil(S.client_identity("a,b"))
        assert.is_nil(S.client_identity(""))
        assert.is_nil(S.client_identity(string.rep("a", 65)))
    end)

    it("dtmf_key is one key", function()
        assert.are.equal("#", S.dtmf_key("#"))
        assert.are.equal("*", S.dtmf_key("*"))
        assert.are.equal("5", S.dtmf_key("5"))
        assert.is_nil(S.dtmf_key("12"))
        assert.is_nil(S.dtmf_key("#,execute_on_answer=x"))
        assert.is_nil(S.dtmf_key(""))
    end)

    it("dtmf_string is collected keys and nothing else", function()
        assert.are.equal("1234*#", S.dtmf_string("1234*#"))
        assert.are.equal("", S.dtmf_string(""))
        assert.is_nil(S.dtmf_string("12,34"))
        assert.is_nil(S.dtmf_string("1${x}"))
        assert.is_nil(S.dtmf_string("1 2"))
        assert.is_nil(S.dtmf_string(string.rep("1", 129)))
        assert.is_nil(S.dtmf_string(nil))
    end)

    it("hangup_cause is a FreeSWITCH cause name", function()
        assert.are.equal("USER_BUSY", S.hangup_cause("USER_BUSY"))
        assert.is_nil(S.hangup_cause("user_busy"))
        assert.is_nil(S.hangup_cause("USER BUSY"))
        assert.is_nil(S.hangup_cause("X${y}"))
    end)

    it("bounded_int parses, floors and clamps; default when not a number", function()
        assert.are.equal(30, S.bounded_int("30", 1, 600, 5))
        assert.are.equal(12, S.bounded_int("12.9", 1, 600, 5))
        assert.are.equal(600, S.bounded_int("99999", 1, 600, 5))
        assert.are.equal(1, S.bounded_int("-4", 1, 600, 5))
        assert.are.equal(5, S.bounded_int("30,x=1", 1, 600, 5))
        assert.are.equal(5, S.bounded_int(nil, 1, 600, 5))
    end)
end)

describe("sanitize.sip_uri (<Dial><Sip>)", function()
    local platform = { "203.0.113.5", "34.1.2.3", "sbc.internal.example" }

    it("accepts sip:user@public-host[:port], with or without the scheme", function()
        assert.are.equal("sip:alice@pbx.example.com", S.sip_uri("sip:alice@pbx.example.com", platform))
        assert.are.equal("sip:alice@pbx.example.com:5080", S.sip_uri("alice@PBX.example.com:5080", platform))
        assert.are.equal("sip:+16175550100@198.51.101.7", S.sip_uri("sip:+16175550100@198.51.101.7", platform))
    end)

    local refused = {
        ["loopback"]            = "sip:a@127.0.0.1",
        ["rfc1918 10/8"]        = "sip:a@10.142.0.103",
        ["rfc1918 172.16/12"]   = "sip:a@172.28.0.5:5060",
        ["rfc1918 192.168/16"]  = "sip:a@192.168.10.2",
        ["link-local/metadata"] = "sip:a@169.254.169.254",
        ["cgnat"]               = "sip:a@100.64.0.1",
        ["multicast"]           = "sip:a@224.0.0.1",
        ["platform ip"]         = "sip:a@34.1.2.3",
        ["platform name"]       = "sip:a@sbc.internal.example",
        ["localhost"]           = "sip:a@localhost",
        ["unqualified name"]    = "sip:a@api",
        [".local name"]         = "sip:a@customer_5.voiceplatform.local",
        [".internal name"]      = "sip:a@db.c.project.internal",
        ["short ipv4 form"]     = "sip:a@127.1",
        ["decimal ipv4 form"]   = "sip:a@2130706433",
        ["ipv6 literal"]        = "sip:a@[::1]",
        ["uri parameter"]       = "sip:a@pbx.example.com;transport=tcp",
        ["uri header"]          = "sip:a@pbx.example.com?Replaces=x",
        ["sips scheme"]         = "sips:a@pbx.example.com",
        ["tel scheme"]          = "tel:+16175550100",
        ["no user"]             = "sip:pbx.example.com",
        ["bad port"]            = "sip:a@pbx.example.com:99999",
        ["second target"]       = "sip:a@pbx.example.com,sofia/external/b@evil.example",
        ["pipe failover"]       = "sip:a@pbx.example.com|user/1001",
        ["variable"]            = "sip:${x}@pbx.example.com",
        ["whitespace"]          = "sip:a@pbx.example.com x",
    }
    for label, uri in pairs(refused) do
        it("refuses " .. label, function()
            assert.is_nil(S.sip_uri(uri, platform))
        end)
    end
end)

describe("sanitize.https_url / ws_url", function()
    it("https_url accepts https only", function()
        assert.are.equal("https://cdn.example.com/a.mp3?x=1", S.https_url("https://cdn.example.com/a.mp3?x=1"))
        assert.is_nil(S.https_url("http://cdn.example.com/a.mp3"))
        assert.is_nil(S.https_url("file:///etc/passwd"))
        assert.is_nil(S.https_url("/usr/local/freeswitch/conf/vars.xml"))
        assert.is_nil(S.https_url("shout://x"))
        assert.is_nil(S.https_url("https://user:pw@cdn.example.com/a.mp3"))
        assert.is_nil(S.https_url("https://cdn.example.com/a.mp3 extra"))
        assert.is_nil(S.https_url("https://cdn.example.com/${x}.mp3"))
        assert.is_nil(S.https_url("https://a.example/x,https://b.example/y"))
    end)

    it("ws_url accepts one ws/wss token", function()
        assert.are.equal("wss://ai.example.com/stream?k=abc", S.ws_url("wss://ai.example.com/stream?k=abc"))
        assert.are.equal("ws://127.0.0.1:8088/ws/ai-agent", S.ws_url("ws://127.0.0.1:8088/ws/ai-agent"))
        assert.is_nil(S.ws_url("https://ai.example.com/stream"))
        assert.is_nil(S.ws_url("wss://ai.example.com/stream mono 8000 extra"))
        assert.is_nil(S.ws_url("wss://ai.example.com/${uuid}"))
        assert.is_nil(S.ws_url("wss://u:p@ai.example.com/"))
    end)
end)
