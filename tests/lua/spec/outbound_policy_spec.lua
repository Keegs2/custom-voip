-- lib/outbound_policy.lua — destination policy, the caller-ID rule (contract C1)
-- and the `default_outbound` decision helper, plus the script that applies it
-- (docker/freeswitch/scripts/default_outbound.lua) run end to end in the harness.

package.path = (debug.getinfo(1, "S").source:match("^@(.*/spec/)") or "./")
    :gsub("spec/$", "?.lua;") .. package.path

local helpers = require("helpers")
local fwmock = require("mocks.freeswitch_mock")
local sessmock = require("mocks.session_mock")
local dbmock = require("mocks.db_mock")

local P = assert(loadfile(helpers.scripts_dir .. "lib/outbound_policy.lua"))()
local contains = helpers.contains

-- ===========================================================================
-- Destination policy
-- ===========================================================================
describe("outbound_policy.to_nanp", function()
    it("accepts the three digit-only spellings", function()
        assert.are.equal("6175550100", P.to_nanp("6175550100"))
        assert.are.equal("6175550100", P.to_nanp("16175550100"))
        assert.are.equal("6175550100", P.to_nanp("+16175550100"))
    end)

    it("refuses everything else", function()
        assert.is_nil(P.to_nanp("617-555-0100"))
        assert.is_nil(P.to_nanp("6175550100,6175550101"))
        assert.is_nil(P.to_nanp("0175550100"))
        assert.is_nil(P.to_nanp("6170550100"))
        assert.is_nil(P.to_nanp("+442071234567"))
        assert.is_nil(P.to_nanp("26175550100"))
        assert.is_nil(P.to_nanp(""))
        assert.is_nil(P.to_nanp(nil))
    end)
end)

describe("outbound_policy.check_destination", function()
    it("allows a US/Canada number with international off", function()
        local d = P.check_destination("+16175550100", { intl_enabled = false })
        assert.is_true(d.ok)
        assert.are.equal("6175550100", d.dial)
        assert.are.equal("+16175550100", d.e164)
        assert.is_true(P.check_destination("4165550100", {}).ok)        -- Toronto
        assert.is_true(P.check_destination("18005551212", {}).ok)       -- toll-free
        assert.is_true(P.check_destination("7875550100", {}).ok)        -- Puerto Rico (US)
    end)

    it("always refuses premium rate: NPA 900 and NXX 976", function()
        for _, intl in ipairs({ false, true }) do
            local a = P.check_destination("19005550100", { intl_enabled = intl })
            assert.is_false(a.ok)
            assert.are.equal("premium_npa:900", a.reason)
            local b = P.check_destination("6179760100", { intl_enabled = intl })
            assert.is_false(b.ok)
            assert.are.equal("premium_nxx:976", b.reason)
        end
    end)

    it("refuses NANP area codes outside the US and Canada unless international is on", function()
        for _, npa in ipairs({ "876", "809", "473", "284", "242", "441", "868", "649" }) do
            local off = P.check_destination("1" .. npa .. "5550100", { intl_enabled = false })
            assert.is_false(off.ok)
            assert.are.equal("non_us_ca_npa:" .. npa, off.reason)
            -- an unreadable policy (nil) is the same as "off"
            assert.is_false(P.check_destination("1" .. npa .. "5550100", {}).ok)
            assert.is_true(P.check_destination("1" .. npa .. "5550100", { intl_enabled = true }).ok)
        end
    end)

    it("refuses an N11 service code used as an area code", function()
        assert.is_false(P.check_destination("9115550100", { intl_enabled = true }).ok)
        assert.is_false(P.check_destination("4115550100", { intl_enabled = true }).ok)
    end)

    it("never allows an emergency or service short code, in any spelling", function()
        for _, n in ipairs({ "911", "+911", "1911", "+1911", "933", "211", "311", "411", "511",
                             "611", "711", "811", "988", "+1988" }) do
            assert.is_true(P.is_emergency(n))
            for _, opts in ipairs({ {}, { intl_enabled = true }, { intl_enabled = true, allow_non_nanp = true } }) do
                local d = P.check_destination(n, opts)
                assert.is_false(d.ok)
                assert.are.equal("emergency_number", d.reason)
            end
        end
        for _, n in ipairs({ "2125550142", "+12125550142", "9112", "111", "011", "9", "", "91 1", "+442071234567" }) do
            assert.is_false(P.is_emergency(n))
        end
        assert.is_false(P.is_emergency(nil))
        assert.is_false(P.is_emergency(911))
    end)

    it("is NANP-only unless the caller opts in to non-NANP (and international is on)", function()
        assert.are.equal("not_nanp", P.check_destination("+442071234567", { intl_enabled = true }).reason)
        assert.are.equal("international_not_enabled",
            P.check_destination("+442071234567", { allow_non_nanp = true }).reason)
        local d = P.check_destination("+442071234567", { allow_non_nanp = true, intl_enabled = true })
        assert.is_true(d.ok)
        assert.are.equal("442071234567", d.dial)
        assert.is_false(d.nanp)
    end)

    it("refuses anything that is not a digit string", function()
        assert.is_false(P.check_destination("6175550100,sofia/external/x@evil", { intl_enabled = true }).ok)
        assert.is_false(P.check_destination("617555${x}", {}).ok)
        assert.is_false(P.check_destination(nil, {}).ok)
    end)
end)

-- ===========================================================================
-- Caller-ID rule (contract C1)
-- ===========================================================================
describe("outbound_policy.trusted_extension", function()
    it("uses the directory extension, then the verto login — never caller_id_number", function()
        assert.are.equal("1001", P.trusted_extension({ effective_caller_id_number = "1001" }))
        assert.are.equal("204", P.trusted_extension({
            verto_user = "204@customer_7.voiceplatform.local" }))
        assert.is_nil(P.trusted_extension({ caller_id_number = "1001" }))
        assert.is_nil(P.trusted_extension({}))
    end)

    it("prefers the extension kept aside earlier in the call", function()
        assert.are.equal("1001", P.trusted_extension({
            caller_extension = "1001", effective_caller_id_number = "6175550100" }))
    end)

    it("does not mistake a DID for an extension", function()
        assert.is_nil(P.trusted_extension({ effective_caller_id_number = "6175550100" }))
    end)
end)

describe("outbound_policy.resolve_caller_id", function()
    local function lookup_for(map, answered)
        return function(cust, ext)
            if answered == false then return nil, false end
            return map[tostring(cust) .. ":" .. tostring(ext)], true
        end
    end

    it("refuses without a customer_id, whatever else is present", function()
        local did, why = P.resolve_caller_id({
            extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for({ ["7:1001"] = "+16175550100" }),
        })
        assert.is_nil(did)
        assert.are.equal("no_customer_id", why)
        assert.is_nil(P.resolve_caller_id({ customer_id = "abc", directory_did = "+16175550100" }))
        assert.is_nil(P.resolve_caller_id({ customer_id = "0", directory_did = "+16175550100" }))
    end)

    it("keys the lookup on customer_id + extension", function()
        local seen = {}
        local did, src = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = function(cust, ext)
                seen.cust, seen.ext = cust, ext
                return "+16175550100", true
            end,
        })
        assert.are.equal("6175550100", did)
        assert.are.equal("directory+database", src)
        assert.are.equal(7, seen.cust)
        assert.are.equal("1001", seen.ext)
    end)

    it("never crosses tenants: the same extension in two customers", function()
        local map = { ["7:1001"] = "+16175550100", ["8:1001"] = "+12125550199" }
        assert.are.equal("6175550100", (P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for(map) })))
        assert.are.equal("2125550199", (P.resolve_caller_id({
            customer_id = "8", extension = "1001", directory_did = "+12125550199",
            lookup = lookup_for(map) })))
        -- customer 8 presenting customer 7's number is refused: the lookup is
        -- for (8, 1001), which is a different number
        local did, why = P.resolve_caller_id({
            customer_id = "8", extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for(map) })
        assert.is_nil(did)
        assert.are.equal("assigned_number_changed", why)
    end)

    it("the database can never SUPPLY a number the directory did not give", function()
        -- The API leaves outbound_caller_id_number empty unless the number is
        -- an inventory number assigned to the customer. extensions.assigned_did
        -- alone is not enough.
        local did, why = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "",
            lookup = lookup_for({ ["7:1001"] = "+16175550100" }),
        })
        assert.is_nil(did)
        assert.are.equal("no_assigned_number", why)
    end)

    it("the database revokes a stale directory value", function()
        -- number unassigned after the softphone signed in
        local did, why = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for({}),
        })
        assert.is_nil(did)
        assert.are.equal("number_no_longer_assigned", why)
        -- number changed after sign-in: the stale one is not presented
        local did2, why2 = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for({ ["7:1001"] = "+12125550199" }),
        })
        assert.is_nil(did2)
        assert.are.equal("assigned_number_changed", why2)
    end)

    it("the directory value stands when the database cannot be asked", function()
        local did, src = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = lookup_for({}, false),
        })
        assert.are.equal("6175550100", did)
        assert.are.equal("directory", src)
        -- a lookup that throws is "cannot be asked"
        local did2 = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "+16175550100",
            lookup = function() error("connection lost") end,
        })
        assert.are.equal("6175550100", did2)
    end)

    it("empty -> rejected; there is no default number", function()
        local did, why = P.resolve_caller_id({ customer_id = "7", extension = "1001" })
        assert.is_nil(did)
        assert.are.equal("no_assigned_number", why)
        assert.is_nil(P.resolve_caller_id({ customer_id = "7", extension = "1001", directory_did = "" }))
    end)

    it("an assigned number that is not NANP is not presented", function()
        local did, why = P.resolve_caller_id({
            customer_id = "7", extension = "1001", directory_did = "1001" })
        assert.is_nil(did)
        assert.are.equal("assigned_number_not_nanp", why)
    end)
end)

-- ===========================================================================
-- default_outbound decision helper
-- ===========================================================================
describe("outbound_policy.decide_default_outbound", function()
    local function base(over)
        local i = {
            customer_id = "7", destination = "+16175550123", customer_active = true,
            intl_enabled = false, caller_id = "6175550100",
        }
        for k, v in pairs(over or {}) do
            if v == "__nil__" then i[k] = nil else i[k] = v end
        end
        return i
    end

    it("allows a domestic call from an identified extension with a number", function()
        local d = P.decide_default_outbound(base())
        assert.is_true(d.allow)
        assert.are.equal("6175550123", d.dial)
        assert.are.equal("+16175550123", d.e164)
        assert.are.equal("6175550100", d.caller_id)
        assert.are.equal(7, d.customer_id)
    end)

    it("403 without a customer_id (checked before anything else)", function()
        for _, cid in ipairs({ "__nil__", "", "abc", "0", "-1", "7;x" }) do
            local d = P.decide_default_outbound(base({ customer_id = cid, destination = "19005550100" }))
            assert.is_false(d.allow)
            assert.are.equal("CALL_REJECTED", d.cause)
            assert.are.equal("403", d.sip)
            assert.are.equal("no_customer_id", d.reason)
        end
    end)

    it("refuses a suspended / unknown customer", function()
        local d = P.decide_default_outbound(base({ customer_active = false }))
        assert.is_false(d.allow)
        assert.are.equal("customer_not_active", d.reason)
    end)

    it("refuses 900 / 976 even with international enabled", function()
        assert.are.equal("destination:premium_npa:900",
            P.decide_default_outbound(base({ destination = "19005550100", intl_enabled = true })).reason)
        assert.are.equal("destination:premium_nxx:976",
            P.decide_default_outbound(base({ destination = "6179765550", intl_enabled = true })).reason)
    end)

    it("refuses a Caribbean NANP number unless international is enabled", function()
        local off = P.decide_default_outbound(base({ destination = "+18765550100" }))
        assert.is_false(off.allow)
        assert.are.equal("destination:non_us_ca_npa:876", off.reason)
        assert.is_false(P.decide_default_outbound(
            base({ destination = "+18765550100", intl_enabled = "__nil__" })).allow)
        assert.is_true(P.decide_default_outbound(
            base({ destination = "+18765550100", intl_enabled = true })).allow)
    end)

    it("is NANP only, even with international enabled", function()
        local d = P.decide_default_outbound(base({ destination = "+442071234567", intl_enabled = true }))
        assert.is_false(d.allow)
        assert.are.equal("destination:not_nanp", d.reason)
    end)

    it("rejects when there is no caller ID to present", function()
        local d = P.decide_default_outbound(base({
            caller_id = "__nil__", caller_id_reason = "no_assigned_number" }))
        assert.is_false(d.allow)
        assert.are.equal("CALL_REJECTED", d.cause)
        assert.are.equal("caller_id:no_assigned_number", d.reason)
    end)
end)

describe("outbound_policy velocity + failover helpers", function()
    it("velocity key is customer_<id>_out", function()
        assert.are.equal("customer_7_out", P.velocity_key("7"))
        assert.is_nil(P.velocity_key("x"))
    end)

    it("velocity limit: customer value, else env default, else 30; capped", function()
        assert.are.equal(60, P.velocity_limit("60", nil))
        assert.are.equal(45, P.velocity_limit(nil, "45"))
        assert.are.equal(30, P.velocity_limit(nil, nil))
        assert.are.equal(30, P.velocity_limit("0", "abc"))
        assert.are.equal(600, P.velocity_limit("100000", nil))
    end)

    it("the next carrier is tried on a route failure only", function()
        assert.is_true(P.should_try_next_carrier("NORMAL_TEMPORARY_FAILURE"))
        assert.is_true(P.should_try_next_carrier("PROGRESS_TIMEOUT"))
        assert.is_true(P.should_try_next_carrier(""))
        assert.is_false(P.should_try_next_carrier("USER_BUSY"))
        assert.is_false(P.should_try_next_carrier("NO_ANSWER"))
        assert.is_false(P.should_try_next_carrier("CALL_REJECTED"))
        assert.is_false(P.should_try_next_carrier("ORIGINATOR_CANCEL"))
    end)
end)

-- ===========================================================================
-- Meeting rooms
-- ===========================================================================
describe("outbound_policy.decide_conference_join", function()
    local function join(over)
        local i = { customer_id = "7", room_number = "100", supplied_pin = "",
                    room = { status = "active" } }
        for k, v in pairs(over or {}) do
            if v == "__nil__" then i[k] = nil else i[k] = v end
        end
        return P.decide_conference_join(i)
    end

    it("uses mod_conference syntax name@profile+flags{...}, namespaced by customer", function()
        local d = join()
        assert.is_true(d.allow)
        assert.are.equal("room_7_100@video+flags{speak}", d.data)
        assert.is_false(d.moderator)
    end)

    it("never puts a PIN in the data string", function()
        local d = join({ supplied_pin = "4321", room = { status = "active", pin = "4321" } })
        assert.is_true(d.allow)
        assert.are.equal("room_7_100@video+flags{speak}", d.data)
        assert.is_false(contains(d.data, "4321"))
    end)

    it("a room PIN must be dialed; wrong or missing is refused", function()
        local room = { status = "active", pin = "4321" }
        assert.are.equal("pin_required", join({ room = room }).reason)
        assert.are.equal("wrong_pin", join({ room = room, supplied_pin = "0000" }).reason)
        assert.is_false(join({ room = room, supplied_pin = "0000" }).allow)
    end)

    it("the moderator PIN joins as moderator, also in a PIN-protected room", function()
        local room = { status = "active", pin = "4321", moderator_pin = "9876" }
        local d = join({ room = room, supplied_pin = "9876" })
        assert.is_true(d.allow)
        assert.is_true(d.moderator)
        assert.are.equal("room_7_100@video+flags{speak|moderator}", d.data)
        assert.is_false(join({ room = room, supplied_pin = "4321" }).moderator)
    end)

    it("an open room with only a moderator PIN admits members without one", function()
        local room = { status = "active", moderator_pin = "9876" }
        assert.is_true(join({ room = room }).allow)
        assert.is_false(join({ room = room }).moderator)
        assert.is_false(join({ room = room, supplied_pin = "1111" }).moderator)
    end)

    it("refuses without a customer, for an unknown room, or a disabled room", function()
        assert.are.equal("no_customer_id", join({ customer_id = "__nil__" }).reason)
        assert.are.equal("room_not_found", join({ room = "__nil__" }).reason)
        assert.are.equal("room_disabled", join({ room = { status = "disabled" } }).reason)
        assert.are.equal("bad_room_number", join({ room_number = "1;x" }).reason)
        assert.are.equal("bad_pin_format", join({ supplied_pin = "12a" }).reason)
    end)
end)

-- ===========================================================================
-- default_outbound.lua — the script, end to end in the harness
-- ===========================================================================
local SCRIPT = helpers.scripts_dir .. "default_outbound.lua"

local function run_outbound(opts)
    opts = opts or {}
    local fw = fwmock.new()
    local vars = {
        uuid = "uuid-out",
        destination_number = "+16175550123",
        -- client-supplied: must never decide anything
        caller_id_number = "1999",
        customer_id = "7",
        customer_domain = "customer_7.voiceplatform.local",
        effective_caller_id_number = "1001",
        outbound_caller_id_number = "+16175550100",
        verto_user = "1001@customer_7.voiceplatform.local",
    }
    for k, v in pairs(opts.vars or {}) do
        if v == "__nil__" then vars[k] = nil else vars[k] = v end
    end
    if opts.disposition then vars.originate_disposition = opts.disposition end
    local session, rec = sessmock.new({ vars = vars })
    local db_cfg = opts.db or {}
    if db_cfg.customer == nil and not opts.no_customer then
        db_cfg.customer = { id = "7", status = "active", cpm_limit = "40" }
    end
    if db_cfg.fraud_policy == nil and not opts.no_policy then
        db_cfg.fraud_policy = { intl_enabled = false, max_concurrent = 10 }
    end
    if db_cfg.ext_dids == nil then
        db_cfg.ext_dids = { ["7:1001"] = "+16175550100" }
    end
    helpers.run_script(SCRIPT, {
        env = opts.env or {
            EXTERNAL_SIP_IP = "203.0.113.5",
            SBC_PROXY_IP = "10.0.0.1",
            SBC_PROXY_IP_FAILOVER = "10.0.0.2",
        },
        freeswitch = fw,
        session = session,
        modules = { db_client = dbmock.new_db(db_cfg) },
    })
    return rec, db_cfg
end

local function limits(rec)
    local out = {}
    for _, e in ipairs(rec.executes) do
        if e.app == "limit" then out[#out + 1] = e.data end
    end
    return out
end

describe("default_outbound.lua: allowed domestic call", function()
    local rec, cfg = run_outbound()

    it("bridges through the SBC on the external profile with the 10-digit number", function()
        assert.is_true(#rec.bridges >= 1)
        assert.is_true(contains(rec.bridges[1], "}sofia/external/6175550123@10.0.0.1:5060"))
        assert.is_true(contains(rec.bridges[1], "sip_h_X-Carrier=primary"))
    end)

    it("presents the extension's assigned number, not the client's caller_id_number", function()
        assert.is_true(contains(rec.bridges[1], "origination_caller_id_number=6175550100"))
        assert.are.equal("6175550100", rec.set_map["effective_caller_id_number"])
        assert.are.equal("+16175550100", rec.set_map["sip_h_X-Original-CID"])
        assert.is_false(contains(rec.bridges[1], "1999"))
    end)

    it("looked the number up by customer_id + extension", function()
        assert.are.equal("1001", cfg.last_ext_lookup.ext)
        assert.are.equal(7, cfg.last_ext_lookup.customer_id)
    end)

    it("applies the per-customer velocity cap on customer_<id>_out and the concurrency cap", function()
        local l = limits(rec)
        assert.are.equal("hash outbound customer_7_out 40/60 !CALL_REJECTED", l[1])
        assert.are.equal("hash customer 7 10 !USER_BUSY", l[2])
    end)

    it("uses default media: no proxy_media, no sip_enable_soa=false", function()
        assert.is_nil(rec.set_map["proxy_media"])
        for _, b in ipairs(rec.bridges) do
            assert.is_false(contains(b, "proxy_media"))
            assert.is_false(contains(b, "sip_enable_soa"))
        end
    end)

    it("fails over to the secondary carrier on a route failure", function()
        assert.are.equal(2, #rec.bridges)
        assert.is_true(contains(rec.bridges[2], "sip_h_X-Carrier=secondary"))
        assert.is_true(contains(rec.bridges[2], "@10.0.0.2:5060"))
    end)
end)

describe("default_outbound.lua: answered and far-end results", function()
    it("stops after a connected call", function()
        local rec = run_outbound({ disposition = "SUCCESS" })
        assert.are.equal(1, #rec.bridges)
        assert.are.equal(0, #rec.hangups)
    end)

    it("does not re-dial a busy number on the second carrier", function()
        local rec = run_outbound({ disposition = "USER_BUSY" })
        assert.are.equal(1, #rec.bridges)
        assert.are.equal("USER_BUSY", rec.hangups[#rec.hangups])
    end)
end)

describe("default_outbound.lua: the gate", function()
    it("no customer_id -> CALL_REJECTED 403, nothing bridged, nothing looked up", function()
        local rec, cfg = run_outbound({ vars = { customer_id = "__nil__" } })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.are.equal("sip:403", rec.set_map["proto_specific_hangup_cause"])
        assert.are.equal("no_customer_id", rec.set_map["blocked_reason"])
        assert.is_nil(cfg.last_ext_lookup)
        assert.is_nil(cfg.last_customer_id)
    end)

    it("a client-chosen caller_id_number cannot stand in for the directory identity", function()
        -- no directory extension, no directory DID: only the spoofable field
        local rec = run_outbound({
            vars = { effective_caller_id_number = "__nil__", verto_user = "__nil__",
                     outbound_caller_id_number = "__nil__", caller_id_number = "1001" },
        })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.matches("^caller_id:", rec.set_map["blocked_reason"])
    end)

    it("no assigned number -> rejected, never a default number", function()
        local rec = run_outbound({
            vars = { outbound_caller_id_number = "__nil__" },
            db = { ext_dids = {} },
        })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("CALL_REJECTED", rec.hangups[1])
        assert.are.equal("caller_id:no_assigned_number", rec.set_map["blocked_reason"])
    end)

    it("an empty directory number is not replaced from the extensions table", function()
        -- the directory withheld it (not an assigned inventory number)
        local rec = run_outbound({ vars = { outbound_caller_id_number = "__nil__" } })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("caller_id:no_assigned_number", rec.set_map["blocked_reason"])
    end)

    it("a number removed since sign-in is not presented", function()
        local rec = run_outbound({ db = { ext_dids = {} } })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("caller_id:number_no_longer_assigned", rec.set_map["blocked_reason"])
    end)

    it("an inactive / unknown customer is rejected (database fails closed)", function()
        local rec = run_outbound({ no_customer = true })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("customer_not_active", rec.set_map["blocked_reason"])
    end)

    it("premium and non-US/CA destinations are rejected", function()
        local a = run_outbound({ vars = { destination_number = "19005550100" } })
        assert.are.equal(0, #a.bridges)
        assert.are.equal("destination:premium_npa:900", a.set_map["blocked_reason"])
        local b = run_outbound({ vars = { destination_number = "+18765550100" } })
        assert.are.equal(0, #b.bridges)
        assert.are.equal("destination:non_us_ca_npa:876", b.set_map["blocked_reason"])
    end)

    it("an unreadable fraud policy keeps non-US/CA closed but domestic open", function()
        local blocked = run_outbound({ no_policy = true, vars = { destination_number = "+18765550100" } })
        assert.are.equal(0, #blocked.bridges)
        local ok = run_outbound({ no_policy = true })
        assert.is_true(#ok.bridges >= 1)
    end)

    it("international enabled opens the non-US/CA NANP codes", function()
        local rec = run_outbound({
            vars = { destination_number = "+18765550100" },
            db = { fraud_policy = { intl_enabled = true, max_concurrent = 0 } },
        })
        assert.is_true(contains(rec.bridges[1], "sofia/external/8765550100@"))
    end)

    it("TEST_MODE never bridges", function()
        local rec = run_outbound({ env = { TEST_MODE = "true", SBC_PROXY_IP = "10.0.0.1" } })
        assert.are.equal(0, #rec.bridges)
        assert.are.equal("NORMAL_CLEARING", rec.hangups[1])
    end)
end)

describe("outbound_policy.conference_banner_text", function()
    local STYLE = "{fg=#ffffff,bg=#14161c,min_font_size=10,max_font_size=12}"

    it("keeps a plain name and prefixes the fixed style", function()
        assert.are.equal(STYLE .. "Jon Trabucco", P.conference_banner_text("Jon Trabucco"))
        assert.are.equal(STYLE .. "O'Neil-Smith Jr.", P.conference_banner_text("O'Neil-Smith Jr."))
    end)

    it("never lets the name reach mod_conference's option parser", function()
        -- "{", "}" and "," are the banner option syntax; "$" starts a variable.
        assert.are.equal(STYLE .. "bg red x Eve y", P.conference_banner_text("{bg=red,x}Eve${y}"))
        local out = P.conference_banner_text("a}b{c,d")
        assert.are.equal(STYLE .. "a b c d", out)
        assert.is_nil(out:sub(#STYLE + 1):find("[{},$]"))
    end)

    it("collapses whitespace and control characters", function()
        assert.are.equal(STYLE .. "Kris Noonan", P.conference_banner_text("  Kris\t\n  Noonan  "))
    end)

    it("keeps accented names and cuts long ones on a character boundary", function()
        assert.are.equal(STYLE .. "Zo\195\169 M\195\188ller", P.conference_banner_text("Zo\195\169 M\195\188ller"))
        local long = string.rep("a", 39) .. "\195\169" .. "tail"
        assert.are.equal(STYLE .. string.rep("a", 39), P.conference_banner_text(long))
        assert.are.equal(STYLE .. string.rep("b", 40), P.conference_banner_text(string.rep("b", 60)))
    end)

    it("sets nothing when no printable character is left", function()
        assert.is_nil(P.conference_banner_text(nil))
        assert.is_nil(P.conference_banner_text(""))
        assert.is_nil(P.conference_banner_text("{}$,"))
        assert.is_nil(P.conference_banner_text(" . - ' "))
        assert.is_nil(P.conference_banner_text(42))
    end)
end)

describe("outbound_policy meeting size and one place per person", function()
    it("caps a room at its own max_members, never above the platform limit", function()
        assert.are.equal(50, P.MEETING_MAX_MEMBERS)
        assert.are.equal(25, P.conference_capacity({ max_members = 25 }))
        assert.are.equal(25, P.conference_capacity({ max_members = "25" }))
        assert.are.equal(2, P.conference_capacity({ max_members = 2 }))
        assert.are.equal(50, P.conference_capacity({ max_members = 50 }))
        assert.are.equal(50, P.conference_capacity({ max_members = 500 }))
    end)

    it("falls back to the platform limit when the room has no usable number", function()
        assert.are.equal(50, P.conference_capacity(nil))
        assert.are.equal(50, P.conference_capacity({}))
        assert.are.equal(50, P.conference_capacity({ max_members = 0 }))
        assert.are.equal(50, P.conference_capacity({ max_members = 1 }))
        assert.are.equal(50, P.conference_capacity({ max_members = -3 }))
        assert.are.equal(50, P.conference_capacity({ max_members = 2.5 }))
        assert.are.equal(50, P.conference_capacity({ max_members = "many" }))
    end)

    it("a join decision carries the room name and its capacity", function()
        local d = P.decide_conference_join({
            customer_id = "7", room_number = "100", supplied_pin = "",
            room = { status = "active", max_members = 12 },
        })
        assert.is_true(d.allow)
        assert.are.equal("room_7_100", d.room_name)
        assert.are.equal(12, d.max_members)
        assert.are.equal("room_7_100@video+flags{speak}", d.data)
    end)

    it("builds the member key only from plain parts", function()
        assert.are.equal("room_7_100_42", P.conference_member_key("room_7_100", "42"))
        assert.are.equal("room_7_100_42", P.conference_member_key("room_7_100", 42))
        assert.is_nil(P.conference_member_key("room_7_100", nil))
        assert.is_nil(P.conference_member_key("room_7_100", ""))
        assert.is_nil(P.conference_member_key("room_7_100", "4 2"))
        assert.is_nil(P.conference_member_key("room_7_100", "42/x"))
        assert.is_nil(P.conference_member_key("room_7_100/x", "42"))
        assert.is_nil(P.conference_member_key("conf_7_sales", "42"))
        assert.is_nil(P.conference_member_key(nil, "42"))
    end)
end)
