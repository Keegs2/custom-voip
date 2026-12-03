-- Script-level checks for the unified remediation (docs/UNIFIED_REMEDIATION_CONTRACTS.md):
--   * handlers/api_voice.lua   customer TwiML never reaches FreeSWITCH unescaped (C4),
--                              internal-URL rule + X-Ingest-Secret scope (C3),
--                              <Dial callerId> ownership (C4)
--   * handlers/ucaas.lua       no proxy_media on PSTN->WebRTC; ring-plan targets validated
--   * lookup_user_did.lua      caller-ID rule (C1)
--   * conference_join.lua      meeting-room PINs
--   * emergency.lua            SANDBOX_BLOCK_911
--   * inbound_router.lua / trunk_outbound.lua   A-leg sofia_session_timeout=1800
--
-- All run the REAL scripts inside the mocked sandbox (helpers.run_script).

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local fwmock = require("mocks.freeswitch_mock")
local sessmock = require("mocks.session_mock")
local dbmock = require("mocks.db_mock")

local contains = helpers.contains
local SCRIPTS = helpers.scripts_dir

local function executes_of(rec, app)
    local out = {}
    for _, e in ipairs(rec.executes) do
        if e.app == app then out[#out + 1] = e.data end
    end
    return out
end

-- ===========================================================================
-- handlers/api_voice.lua — driven end to end with a canned webhook response
-- ===========================================================================
-- `io.popen` is replaced so the engine's curl call returns `twiml` and the
-- command line it built is captured (to check the X-Ingest-Secret scope).
local function run_twiml(twiml, opts)
    opts = opts or {}
    local fw = fwmock.new()
    local vars = {
        uuid = "uuid-api",
        caller_id_number = "+15558675309",
        destination_number = "+16175550100",     -- the customer's API number
        customer_id = "7",
        voice_url = opts.voice_url or "https://hooks.example.com/voice",
        direction = "inbound",
        sip_call_id = opts.sip_call_id or "callid-api@67.231.2.12",
        webhook_signing_secret = "whsec_test",
    }
    for k, v in pairs(opts.vars or {}) do vars[k] = v end
    local session, rec = sessmock.new({ vars = vars })
    local commands = {}
    local io_proxy = setmetatable({
        popen = function(cmd)
            commands[#commands + 1] = cmd
            local body = twiml
            if type(opts.responses) == "table" then
                body = opts.responses[#commands] or ""
            end
            return {
                read = function() return body end,
                close = function() return true, "exit", 0 end,
            }
        end,
    }, { __index = io })
    local db_cfg = opts.db or {}
    helpers.run_script(SCRIPTS .. "handlers/api_voice.lua", {
        env = opts.env or {
            EXTERNAL_SIP_IP = "203.0.113.5",
            SBC_PROXY_IP = "10.0.0.1",
            API_HOST = "127.0.0.1",
            API_PORT = "8088",
            INGEST_SHARED_SECRET = "ingest-secret-for-tests-0123456789abcdef",
        },
        freeswitch = fw,
        session = session,
        modules = { db_client = dbmock.new_db(db_cfg) },
        globals = { io = io_proxy },
    })
    return rec, commands, db_cfg
end

describe("api_voice <Say>: customer text is checked before speak", function()
    it("speaks ordinary text through the configured engine", function()
        local rec = run_twiml("<Response><Say>Hello, thanks for calling.</Say></Response>")
        local speaks = executes_of(rec, "speak")
        assert.are.equal(1, #speaks)
        assert.are.equal("tts_commandline|slt|Hello, thanks for calling.", speaks[1])
    end)

    it("refuses text that would expand a channel variable, and continues", function()
        local rec = run_twiml(
            "<Response><Say>Your secret is ${webhook_signing_secret}</Say><Say>Next</Say></Response>")
        local speaks = executes_of(rec, "speak")
        assert.are.equal(1, #speaks)
        assert.are.equal("tts_commandline|slt|Next", speaks[1])
        for _, e in ipairs(rec.executes) do
            assert.is_false(contains(tostring(e.data), "${"))
        end
    end)

    it("refuses a pipe (speak argument separator) and braces", function()
        local rec = run_twiml(
            "<Response><Say>a|b</Say><Say>{origination_caller_id_number=1}x</Say></Response>")
        assert.are.equal(0, #executes_of(rec, "speak"))
    end)

    it("a voice attribute cannot smuggle a separator", function()
        local rec = run_twiml('<Response><Say voice="x|y">Hi</Say></Response>')
        local speaks = executes_of(rec, "speak")
        assert.are.equal("tts_commandline|slt|Hi", speaks[1])
    end)

    it("folds line breaks instead of passing them through", function()
        local rec = run_twiml("<Response><Say>Line one.\n      Line two.</Say></Response>")
        assert.are.equal("tts_commandline|slt|Line one. Line two.", executes_of(rec, "speak")[1])
    end)
end)

describe("api_voice <Play> and <Gather> prompts", function()
    it("<Play> accepts https and refuses file paths, http and injections", function()
        local rec = run_twiml(table.concat({
            "<Response>",
            "<Play>https://cdn.example.com/a.wav</Play>",
            "<Play>/usr/local/freeswitch/conf/freeswitch.xml</Play>",
            "<Play>http://cdn.example.com/a.wav</Play>",
            "<Play>file_string://a!b</Play>",
            "<Play>https://cdn.example.com/${uuid}.wav</Play>",
            "</Response>" }))
        local plays = executes_of(rec, "playback")
        assert.are.equal(1, #plays)
        assert.are.equal("https://cdn.example.com/a.wav", plays[1])
    end)

    it("<Play> accepts the platform API base over http (internal)", function()
        local rec = run_twiml("<Response><Play>http://127.0.0.1:8088/media/prompts/1.wav</Play></Response>")
        assert.are.equal("http://127.0.0.1:8088/media/prompts/1.wav", executes_of(rec, "playback")[1])
    end)

    it("<Gather> child prompts go through the same checks", function()
        local rec = run_twiml(table.concat({
            '<Response><Gather numDigits="1" finishOnKey="#,x=1">',
            "<Say>Press ${customer_id}</Say>",
            "<Play>/etc/passwd</Play>",
            "<Say>Press one</Say>",
            "</Gather></Response>" }))
        local speaks = executes_of(rec, "speak")
        assert.are.equal(1, #speaks)
        assert.are.equal("flite|kal|Press one", speaks[1])
        assert.are.equal(0, #executes_of(rec, "playback"))
    end)
end)

describe("api_voice <Dial>: targets", function()
    local OWN = { owned_numbers = { ["7:6175550100"] = true, ["7:6175550199"] = true } }

    it("dials a valid number through the SBC with the 10-digit form", function()
        local rec = run_twiml("<Response><Dial>+1 (212) 555-0142</Dial></Response>", { db = OWN })
        assert.are.equal(1, #rec.bridges)
        assert.is_true(contains(rec.bridges[1], "}sofia/external/2125550142@10.0.0.1:5060"))
    end)

    it("refuses a number target that carries a second endpoint or variables", function()
        local rec = run_twiml(table.concat({
            "<Response><Dial>",
            "<Number>2125550142,sofia/external/19005550100@10.0.0.1</Number>",
            "<Number>2125550143|loopback/9196/default</Number>",
            "<Number>${destination_number}</Number>",
            "<Number>[leg_timeout=1]2125550144</Number>",
            "</Dial></Response>" }), { db = OWN })
        assert.are.equal(0, #rec.bridges)
    end)

    it("applies the destination policy: premium and non-US/CA are skipped", function()
        local rec = run_twiml(table.concat({
            "<Response><Dial>",
            "<Number>19005550100</Number>",
            "<Number>18765550100</Number>",
            "<Number>+442071234567</Number>",
            "<Number>2125550142</Number>",
            "</Dial></Response>" }),
            { db = { fraud_policy = { intl_enabled = false, max_concurrent = 0 } } })
        assert.are.equal(1, #rec.bridges)
        assert.is_false(contains(rec.bridges[1], "9005550100"))
        assert.is_false(contains(rec.bridges[1], "8765550100"))
        assert.is_false(contains(rec.bridges[1], "442071234567"))
        assert.is_true(contains(rec.bridges[1], "sofia/external/2125550142@"))
    end)

    it("international numbers need the customer flag", function()
        local rec = run_twiml("<Response><Dial>+442071234567</Dial></Response>",
            { db = { fraud_policy = { intl_enabled = true, max_concurrent = 0 } } })
        assert.is_true(contains(rec.bridges[1], "sofia/external/442071234567@10.0.0.1:5060"))
    end)

    it("<Sip> must be sip:user@public-host[:port]", function()
        local rec = run_twiml(table.concat({
            "<Response><Dial>",
            "<Sip>sip:agent@pbx.example.com:5080</Sip>",
            "<Sip>sip:a@127.0.0.1:5080</Sip>",
            "<Sip>sip:a@10.0.0.1</Sip>",
            "<Sip>sip:a@203.0.113.5</Sip>",
            "<Sip>sip:a@169.254.169.254</Sip>",
            "<Sip>sip:a@customer_7.voiceplatform.local</Sip>",
            "<Sip>sip:a@pbx.example.com;transport=tcp</Sip>",
            "</Dial></Response>" }))
        assert.are.equal(1, #rec.bridges)
        local b = rec.bridges[1]
        assert.is_true(contains(b, "}sofia/external/sip:agent@pbx.example.com:5080"))
        assert.is_false(contains(b, "127.0.0.1"))
        assert.is_false(contains(b, "169.254"))
        assert.is_false(contains(b, "voiceplatform.local"))
        assert.is_false(contains(b, "sofia/internal/"))
        assert.is_false(contains(b, "|"))
    end)

    it("<Sip> credentials cannot inject channel variables", function()
        local rec = run_twiml(
            '<Response><Dial><Sip username="u,sip_h_X-Carrier=tc1" password="p">sip:a@pbx.example.com</Sip></Dial></Response>')
        assert.are.equal(0, #rec.bridges)
        local ok = run_twiml(
            '<Response><Dial><Sip username="user1" password="p4ss-word">sip:a@pbx.example.com</Sip></Dial></Response>')
        assert.is_true(contains(ok.bridges[1], "sip_auth_username=user1,sip_auth_password=p4ss-word}"))
    end)

    it("<Client> identity is a plain token on the customer's own domain", function()
        local rec = run_twiml(table.concat({
            "<Response><Dial>",
            "<Client>alice.smith</Client>",
            "<Client>bob,sofia/external/x@evil.example</Client>",
            "<Client>carol@customer_8.voiceplatform.local</Client>",
            "</Dial></Response>" }))
        assert.are.equal(1, #rec.bridges)
        assert.are.equal(
            "{ignore_early_media=false,call_timeout=30}verto.rtc/alice.smith@customer_7.voiceplatform.local",
            rec.bridges[1])
    end)

    it("a peer-supplied Call-ID cannot break out of the dial-string variable block", function()
        local rec = run_twiml("<Response><Dial>2125550142</Dial></Response>",
            { sip_call_id = "abc}sofia/external/19005550100@10.0.0.1,x={y" })
        assert.are.equal(1, #rec.bridges)
        local b = rec.bridges[1]
        -- one variable block, one endpoint: the injected text is inert
        assert.are.equal(1, select(2, b:gsub("{", "")))
        assert.are.equal(1, select(2, b:gsub("}", "")))
        assert.are.equal(1, select(2, b:gsub("sofia/external/", "")))
        assert.matches("}sofia/external/2125550142@10%.0%.0%.1:5060$", b)
    end)
end)

describe("api_voice <Dial callerId>: ownership", function()
    local OWN = { owned_numbers = { ["7:6175550199"] = true } }

    it("presents a number the customer owns", function()
        local rec, _, cfg = run_twiml(
            '<Response><Dial callerId="+16175550199">2125550142</Dial></Response>', { db = OWN })
        assert.are.equal("6175550199", rec.set_map["effective_caller_id_number"])
        assert.are.equal("7", tostring(cfg.last_owns.customer_id))
    end)

    it("replaces a number the customer does not own with the call's API number", function()
        local rec = run_twiml(
            '<Response><Dial callerId="+12025550111">2125550142</Dial></Response>', { db = OWN })
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
        assert.are.equal(1, #rec.bridges)
    end)

    it("does the same when ownership cannot be confirmed (database down)", function()
        local rec = run_twiml(
            '<Response><Dial callerId="+16175550199">2125550142</Dial></Response>',
            { db = { owned_numbers = { ["7:6175550199"] = true }, owns_unavailable = true } })
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
    end)

    it("never copies raw callerId text into a channel variable", function()
        local rec = run_twiml(
            '<Response><Dial callerId="6175550199,x=${uuid}">2125550142</Dial></Response>', { db = OWN })
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
    end)

    it("without callerId the call's API number is presented, not the PSTN caller", function()
        local rec = run_twiml("<Response><Dial>2125550142</Dial></Response>", { db = OWN })
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
    end)
end)

describe("api_voice: other verbs", function()
    it("<Record finishOnKey> is one DTMF key", function()
        local rec = run_twiml('<Response><Record finishOnKey="#,record_stereo=true" maxLength="10"/></Response>')
        local sets = executes_of(rec, "set")
        assert.are.equal("playback_terminators=#", sets[1])
    end)

    it("<Hangup reason> is a mapped reason or a cause name", function()
        local rec = run_twiml('<Response><Hangup reason="USER_BUSY ${x}"/></Response>')
        assert.are.equal("NORMAL_CLEARING", rec.hangups[1])
        local rec2 = run_twiml('<Response><Hangup reason="busy"/></Response>')
        assert.are.equal("USER_BUSY", rec2.hangups[1])
    end)

    it("<Enqueue waitUrl> and <Conference waitUrl> fall back to silence unless https", function()
        local rec = run_twiml('<Response><Enqueue waitUrl="/etc/passwd undef x">support</Enqueue></Response>')
        assert.are.equal("fifo_7_support in undef silence_stream://-1", executes_of(rec, "fifo")[1])
        local rec2 = run_twiml('<Response><Conference waitUrl="local_stream://moh">Room A</Conference></Response>')
        assert.are.equal("silence_stream://-1", rec2.set_map["conference_moh_sound"])
        assert.are.equal("conf_7_room_a@default+flags{speak}", executes_of(rec2, "conference")[1])
    end)
end)

describe("api_voice <Stream>: the AI-agent media URL", function()
    local SECRET = "ingest-secret-for-tests-0123456789abcdef"
    local URL = "ws://127.0.0.1:8088/ws/ai-agent?agent=12&call=uuid-api&k=" .. SECRET

    local function run_stream(twiml)
        local fw, fwrec = fwmock.new()
        -- mod_audio_stream "is loaded"
        local api = fw.API()
        local orig = api.executeString
        api.executeString = function(self, cmd)
            orig(self, cmd)
            if cmd == "module_exists mod_audio_stream" then return "true" end
            return "+OK"
        end
        local session, rec = sessmock.new({ vars = {
            uuid = "uuid-api", caller_id_number = "+15558675309",
            destination_number = "+16175550100", customer_id = "7",
            voice_url = "http://127.0.0.1:8088/ivr/webhook/ai-agent/12", direction = "inbound",
        } })
        -- <Connect> holds the call while the session is up: end it after the fork.
        local ready_calls = 0
        session.ready = function()
            ready_calls = ready_calls + 1
            return ready_calls < 6
        end
        local commands = {}
        local io_proxy = setmetatable({
            popen = function(cmd)
                commands[#commands + 1] = cmd
                return { read = function() return twiml end,
                         close = function() return true, "exit", 0 end }
            end,
        }, { __index = io })
        helpers.run_script(SCRIPTS .. "handlers/api_voice.lua", {
            env = { SBC_PROXY_IP = "10.0.0.1", API_HOST = "127.0.0.1", API_PORT = "8088",
                    INGEST_SHARED_SECRET = SECRET },
            freeswitch = fw, session = session,
            modules = { db_client = dbmock.new_db({}) },
            globals = { io = io_proxy },
        })
        return rec, fwrec, commands
    end

    it("accepts a URL with ? & = and hands it to uuid_audio_stream unchanged", function()
        local _, fwrec, commands = run_stream(
            '<Response><Connect><Stream url="' .. URL:gsub("&", "&amp;") .. '"/></Connect></Response>')
        -- the agent webhook is internal: fetched over http with the secret header
        assert.is_true(contains(commands[1], "X-Ingest-Secret: " .. SECRET))
        local started
        for _, c in ipairs(fwrec.api_calls) do
            if type(c.args) == "string" and contains(c.args, "uuid_audio_stream uuid-api start ") then
                started = c.args
            end
        end
        assert.are.equal("uuid_audio_stream uuid-api start " .. URL .. " mono 8000", started)
    end)

    it("never writes the stream URL or its secret to the log", function()
        local _, fwrec = run_stream(
            '<Response><Connect><Stream url="' .. URL:gsub("&", "&amp;") .. '"/></Connect></Response>')
        for _, l in ipairs(fwrec.logs) do
            assert.is_false(contains(tostring(l.msg), SECRET))
            assert.is_false(contains(tostring(l.msg), "ws/ai-agent"))
        end
    end)

    it("a malformed document is not dumped to the log either", function()
        local _, fwrec = run_stream('<Response><Connect><Stream url="' .. URL:gsub("&", "&amp;") .. '">')
        for _, l in ipairs(fwrec.logs) do
            assert.is_false(contains(tostring(l.msg), SECRET))
        end
    end)

    it("refuses a stream URL that would add arguments to the API command", function()
        local _, fwrec = run_stream(
            '<Response><Stream url="wss://ai.example.com/s mono 16000 extra"/></Response>')
        for _, c in ipairs(fwrec.api_calls) do
            assert.is_false(type(c.args) == "string" and contains(c.args, "uuid_audio_stream uuid-api start"))
        end
    end)
end)

describe("api_voice: internal-URL rule (C3) at the HTTP layer", function()
    local function has_secret(cmd)
        return contains(cmd, "X-Ingest-Secret: ingest-secret-for-tests-0123456789abcdef")
    end

    it("a customer voice_url never receives X-Ingest-Secret", function()
        local _, commands = run_twiml("<Response><Say>Hi</Say></Response>")
        assert.is_true(#commands >= 1)
        assert.is_true(contains(commands[1], "'https://hooks.example.com/voice'"))
        assert.is_false(has_secret(commands[1]))
    end)

    it("the platform API base is fetched over http and receives the secret", function()
        local rec, commands = run_twiml("<Response><Say>Hi</Say></Response>",
            { voice_url = "http://127.0.0.1:8088/ivr/webhook/42" })
        assert.is_true(has_secret(commands[1]))
        assert.are.equal(1, #executes_of(rec, "speak"))
    end)

    it("a look-alike host or port does not receive the secret and is refused over http", function()
        for _, url in ipairs({
            "http://127.0.0.1:80880/ivr/webhook/42",
            "http://127.0.0.1.evil.example:8088/ivr/webhook/42",
            "http://127.0.0.1:8088@evil.example/ivr/webhook/42",
            "http://api:8000/ivr/webhook/42",
        }) do
            local rec, commands = run_twiml("<Response><Say>Hi</Say></Response>", { voice_url = url })
            assert.are.equal(0, #commands)                       -- never fetched
            assert.are.equal(0, #executes_of(rec, "speak"))
        end
    end)

    it("a redirect from an internal flow to a customer URL drops the secret", function()
        local _, commands = run_twiml(nil, {
            voice_url = "http://127.0.0.1:8088/ivr/webhook/42",
            responses = {
                "<Response><Redirect>https://hooks.example.com/next</Redirect></Response>",
                "<Response><Hangup/></Response>",
            },
        })
        assert.is_true(has_secret(commands[1]))
        assert.is_true(contains(commands[2], "'https://hooks.example.com/next'"))
        assert.is_false(has_secret(commands[2]))
    end)
end)

-- ===========================================================================
-- handlers/ucaas.lua
-- ===========================================================================
local INBOUND = SCRIPTS .. "inbound_router.lua"

local function run_ucaas(ring_plan, db_over)
    local fw = fwmock.new()
    local session, rec = sessmock.new({ vars = {
        destination_number = "+13105551111",
        caller_id_number = "+15558675309",
        caller_id_name = "Alice",
        sip_from_user = "", sip_from_display = "",
        sip_received_ip = "67.231.2.12",
        sip_call_id = "callid-ucaas@67.231.2.12",
        uuid = "uuid-ucaas",
    } })
    local cfg = { extension_did = {
        extension = "100", customer_id = "13", display_name = "Jane Doe", ring_plan = ring_plan,
    } }
    for k, v in pairs(db_over or {}) do cfg[k] = v end
    helpers.run_script(INBOUND, {
        env = { EXTERNAL_SIP_IP = "203.0.113.5", SBC_PROXY_IP = "10.0.0.1", SBC_PROXY_IP_FAILOVER = "10.0.0.2" },
        freeswitch = fw, session = session,
        modules = { db_client = dbmock.new_db(cfg) },
    })
    return rec
end

describe("UCaaS inbound PSTN -> WebRTC: FreeSWITCH stays in the media path", function()
    local rec = run_ucaas(nil)

    it("does not set proxy_media (SRTP termination + transcoding need default media)", function()
        assert.is_nil(rec.set_map["proxy_media"])
        for _, b in ipairs(rec.bridges) do
            assert.is_false(contains(b, "proxy_media"))
            assert.is_false(contains(b, "bypass_media"))
        end
    end)

    it("the no-answer fallback answers and records on the same channel", function()
        assert.is_true(rec.answered >= 1)
        assert.are.equal(1, #executes_of(rec, "record"))
    end)

    it("sets the A-leg session timer before anything answers", function()
        assert.are.equal("1800", rec.set_map["sofia_session_timeout"])
    end)
end)

describe("UCaaS ring plan: leg targets are validated (C4)", function()
    it("an injected endpoint in a leg is skipped, valid legs still ring", function()
        local rec = run_ucaas({
            strategy = "sequential", ring_timeout = 20,
            legs = {
                { to = "1,sofia/external/a@evil.example" },
                { to = "100|loopback/9196/default" },
                { to = "${destination_number}" },
                { to = "101" },
            },
            fallback = { type = "hangup" },
        })
        assert.are.equal(1, #rec.bridges)
        assert.is_true(contains(rec.bridges[1], "verto.rtc/101@customer_13.voiceplatform.local"))
        assert.is_false(contains(rec.bridges[1], "evil"))
    end)

    it("parallel: refused legs are dropped from the simring", function()
        local rec = run_ucaas({
            strategy = "parallel", ring_timeout = 20,
            legs = {
                { to = "100" },
                { to = "2125550142,sofia/external/19005550100@10.0.0.1" },
                { to = "+12125550142", timeout = "9,x=1" },
            },
            fallback = { type = "hangup" },
        })
        assert.are.equal(1, #rec.bridges)
        local b = rec.bridges[1]
        assert.is_true(contains(b, "verto.rtc/100@"))
        assert.is_true(contains(b, "sofia/external/2125550142@10.0.0.1:5060"))
        assert.is_false(contains(b, "9005550100"))
        assert.is_false(contains(b, "x=1"))
    end)

    it("PSTN legs follow the destination policy: international needs the customer flag", function()
        local plan = {
            strategy = "sequential", ring_timeout = 20,
            legs = { { to = "+442071234567" }, { to = "+18765550100" }, { to = "+19005550100" } },
            fallback = { type = "hangup" },
        }
        local off = run_ucaas(plan, { fraud_policy = { intl_enabled = false, max_concurrent = 0 } })
        assert.are.equal(0, #off.bridges)
        local unreadable = run_ucaas(plan)            -- no policy row -> fail closed
        assert.are.equal(0, #unreadable.bridges)
        local on = run_ucaas(plan, { fraud_policy = { intl_enabled = true, max_concurrent = 0 } })
        assert.are.equal(2, #on.bridges)              -- 900 stays refused
        assert.is_true(contains(on.bridges[1], "sofia/external/442071234567@"))
        assert.is_true(contains(on.bridges[2], "sofia/external/8765550100@"))
    end)

    it("a refused forward fallback is not dialed; the caller gets voicemail", function()
        local rec = run_ucaas({
            strategy = "sequential", ring_timeout = 10,
            legs = { { to = "100" } },
            fallback = { type = "forward", to = "8005551212,sofia/external/x@evil.example" },
        })
        assert.are.equal(1, #rec.bridges)
        assert.are.equal(1, #executes_of(rec, "record"))
    end)

    it("timeouts are clamped integers", function()
        local rec = run_ucaas({
            strategy = "sequential", ring_timeout = "25.7",
            legs = { { to = "100", timeout = 99999 } },
            fallback = { type = "hangup" },
        })
        assert.is_true(contains(rec.bridges[1], "call_timeout=600}"))
    end)
end)

-- ===========================================================================
-- lookup_user_did.lua
-- ===========================================================================
local function run_lookup(vars, db_cfg)
    local fw = fwmock.new()
    local session, rec = sessmock.new({ vars = vars })
    local cfg = db_cfg or {}
    helpers.run_script(SCRIPTS .. "lookup_user_did.lua", {
        env = {}, freeswitch = fw, session = session,
        modules = { db_client = dbmock.new_db(cfg) },
    })
    return rec, cfg
end

describe("lookup_user_did.lua (C1)", function()
    it("presents the directory number, confirmed by customer_id + extension", function()
        local rec, cfg = run_lookup({
            customer_id = "7", effective_caller_id_number = "1001", caller_id_number = "9999",
            outbound_caller_id_number = "+16175550100",
        }, { ext_dids = { ["7:1001"] = "+16175550100", ["8:1001"] = "+12125550199" } })
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
        assert.are.equal("6175550100", rec.set_map["outbound_did"])
        assert.are.equal("1001", rec.set_map["caller_extension"])
        assert.are.equal("1001", cfg.last_ext_lookup.ext)
        assert.are.equal(7, cfg.last_ext_lookup.customer_id)
        assert.are.equal(0, #rec.hangups)
    end)

    it("rejects when the directory gives no number — no default number exists", function()
        local rec = run_lookup({ customer_id = "7", effective_caller_id_number = "1001" },
            { ext_dids = { ["7:1001"] = "+16175550100" } })
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.are.equal("", rec.set_map["outbound_did"])
        for _, w in ipairs(rec.set_list) do
            assert.is_false(contains(tostring(w.value), "7743260301"))
        end
    end)

    it("rejects without a customer_id even if caller_id_number matches an extension", function()
        local rec, cfg = run_lookup({ caller_id_number = "1001", outbound_caller_id_number = "+16175550100" },
            { ext_dids = { ["7:1001"] = "+16175550100" } })
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.is_nil(cfg.last_ext_lookup)
    end)
end)

-- ===========================================================================
-- conference_join.lua
-- ===========================================================================
local function run_conf(vars, rooms, unavailable)
    local fw = fwmock.new()
    local session, rec = sessmock.new({ vars = vars })
    helpers.run_script(SCRIPTS .. "conference_join.lua", {
        env = {}, freeswitch = fw, session = session,
        modules = { db_client = dbmock.new_db({ rooms = rooms, rooms_unavailable = unavailable }) },
    })
    return rec
end

describe("conference_join.lua", function()
    local ROOMS = {
        ["7:100"] = { status = "active" },
        ["7:101"] = { status = "active", pin = "4321", moderator_pin = "9876" },
        ["8:100"] = { status = "active", pin = "1111" },
    }

    it("joins the customer's own room with real mod_conference syntax", function()
        local rec = run_conf({ customer_id = "7", conf_room_number = "100" }, ROOMS)
        assert.are.equal("room_7_100@video+flags{speak}", executes_of(rec, "conference")[1])
        assert.are.equal(0, rec.answered)       -- the conference app answers
    end)

    it("checks the API-stored PIN and never passes it to mod_conference", function()
        local ok = run_conf({ customer_id = "7", conf_room_number = "101", conf_supplied_pin = "4321" }, ROOMS)
        assert.are.equal("room_7_101@video+flags{speak}", executes_of(ok, "conference")[1])
        local bad = run_conf({ customer_id = "7", conf_room_number = "101", conf_supplied_pin = "1111" }, ROOMS)
        assert.are.equal(0, #executes_of(bad, "conference"))
        assert.are.equal("CALL_REJECTED", bad.hangups[1])
        local none = run_conf({ customer_id = "7", conf_room_number = "101" }, ROOMS)
        assert.are.equal(0, #executes_of(none, "conference"))
    end)

    it("the moderator PIN joins as moderator", function()
        local rec = run_conf({ customer_id = "7", conf_room_number = "101", conf_supplied_pin = "9876" }, ROOMS)
        assert.are.equal("room_7_101@video+flags{speak|moderator}", executes_of(rec, "conference")[1])
    end)

    it("another customer's room number is a different room with its own PIN", function()
        local rec = run_conf({ customer_id = "8", conf_room_number = "100" }, ROOMS)
        assert.are.equal(0, #executes_of(rec, "conference"))     -- customer 8's room 100 has a PIN
        local ok = run_conf({ customer_id = "8", conf_room_number = "100", conf_supplied_pin = "1111" }, ROOMS)
        assert.are.equal("room_8_100@video+flags{speak}", executes_of(ok, "conference")[1])
    end)

    it("fails closed: no customer_id, unknown room, unreadable database", function()
        assert.are.equal(0, #executes_of(run_conf({ conf_room_number = "100" }, ROOMS), "conference"))
        assert.are.equal(0, #executes_of(run_conf({ customer_id = "7", conf_room_number = "555" }, ROOMS), "conference"))
        assert.are.equal(0, #executes_of(
            run_conf({ customer_id = "7", conf_room_number = "100" }, ROOMS, true), "conference"))
    end)
end)

-- ===========================================================================
-- emergency.lua — SANDBOX_BLOCK_911
-- ===========================================================================
local function run_emergency(number, env)
    local fw = fwmock.new()
    -- emergency.lua fires a CUSTOM event on the routed path.
    fw.Event = function() return { addHeader = function() end, fire = function() end } end
    local session, rec = sessmock.new({ vars = {
        uuid = "uuid-911", emergency_number = number, destination_number = number,
        caller_id_number = "6175550100", caller_id_name = "Front Desk",
    } })
    helpers.run_script(SCRIPTS .. "emergency.lua", {
        env = env, freeswitch = fw, session = session,
        modules = { db_client = dbmock.new_db({}) },
    })
    return rec
end

describe("emergency.lua on the sandbox", function()
    local base = { SBC_PROXY_IP = "10.0.0.1", EXTERNAL_SIP_IP = "203.0.113.5",
                   EMERGENCY_DEFAULT_CALLBACK = "6175550100", EMERGENCY_DEFAULT_LOCATION = "HQ" }

    it("SANDBOX_BLOCK_911=true: 911 is answered locally and never bridged", function()
        local env = { SANDBOX_BLOCK_911 = "true" }
        for k, v in pairs(base) do env[k] = v end
        local rec = run_emergency("911", env)
        assert.are.equal(0, #rec.bridges)
        assert.is_true(rec.answered >= 1)
        assert.is_true(#executes_of(rec, "playback") >= 1)
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.are.equal("sandbox", rec.set_map["emergency_blocked"])
        assert.is_nil(rec.set_map["sip_h_X-Emergency-Location"])
    end)

    it("without the flag 911 still routes to the emergency carrier path", function()
        local rec = run_emergency("911", base)
        assert.is_true(#rec.bridges >= 1)
        assert.is_true(contains(rec.bridges[1], "sip_h_X-Carrier=emergency"))
        assert.is_true(contains(rec.bridges[1], "sofia/external/911@10.0.0.1:5060"))
    end)

    it("only the exact value true blocks", function()
        local env = { SANDBOX_BLOCK_911 = "TRUE" }
        for k, v in pairs(base) do env[k] = v end
        assert.is_true(#run_emergency("911", env).bridges >= 1)
    end)

    it("933 (test echo) is unchanged by the flag", function()
        local env = { SANDBOX_BLOCK_911 = "true" }
        for k, v in pairs(base) do env[k] = v end
        local rec = run_emergency("933", env)
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("true", rec.set_map["is_emergency_test"])
        assert.are.equal("NORMAL_CLEARING", rec.hangups[1])
        assert.is_nil(rec.set_map["emergency_blocked"])
    end)
end)

-- ===========================================================================
-- A-leg session timer (ported production fix)
-- ===========================================================================
describe("A-leg sofia_session_timeout=1800", function()
    it("inbound_router sets it for every routed call (plain set, not export)", function()
        local fw = fwmock.new()
        local session, rec = sessmock.new({ vars = {
            destination_number = "+16174544217", caller_id_number = "+15558675309",
            sip_from_user = "", sip_from_display = "", uuid = "uuid-se",
        } })
        helpers.run_script(INBOUND, {
            env = { EXTERNAL_SIP_IP = "203.0.113.5", SBC_PROXY_IP = "10.0.0.1" },
            freeswitch = fw, session = session,
            modules = { db_client = dbmock.new_db({ rcf = {
                customer_id = "55", forward_to = "17775556666", traffic_grade = "standard",
                pass_caller_id = "t", ring_timeout = "30", max_channels = "0",
            } }) },
        })
        assert.are.equal("1800", rec.set_map["sofia_session_timeout"])
        for _, e in ipairs(rec.exports) do
            assert.is_false(contains(e, "sofia_session_timeout"))
        end
        assert.is_true(#rec.bridges >= 1)
    end)

    it("trunk_outbound sets it for the PBX-facing leg", function()
        local src = assert(io.open(SCRIPTS .. "trunk_outbound.lua", "r")):read("*a")
        local set_at = src:find('set_var("sofia_session_timeout", "1800")', 1, true)
        local bridge_at = src:find('session:execute("bridge"', 1, true)
        assert.is_not_nil(set_at)
        assert.is_not_nil(bridge_at)
        assert.is_true(set_at < bridge_at)
    end)
end)
