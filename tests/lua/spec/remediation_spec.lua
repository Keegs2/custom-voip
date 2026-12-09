-- Script-level checks for the unified remediation (docs/UNIFIED_REMEDIATION_CONTRACTS.md):
--   (handlers/api_voice.lua is covered by pv_engine_spec.lua: the sanitizer
--    gate (C4), the internal-URL rule and X-Ingest-Secret scope (C3), and
--    <Dial callerId> ownership)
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
