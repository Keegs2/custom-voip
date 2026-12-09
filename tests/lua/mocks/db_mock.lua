-- Mock of lib/db_client.lua (and lib/redis_client.lua / lib/redis_cps.lua)
-- for headless Lua testing.
--
-- The production scripts load these via load_module(name) which does
-- loadfile(".../lib/<name>.lua")() — the test harness intercepts loadfile and
-- returns these mocks instead, so no PostgreSQL / Redis / luasql is needed.
--
-- Only the query functions the routing scripts actually call are implemented;
-- each returns a configurable canned row (or nil for "not found").
local M = {}

-- Build a db_client mock. `cfg` controls the canned responses:
--   cfg.rcf            : table returned by lookup_rcf (or nil)
--   cfg.trunk_did      : table returned by lookup_trunk_did (or nil)
--   cfg.extension_did  : table returned by lookup_extension_did (or nil)
--   cfg.endpoint_ips   : array returned by get_trunk_endpoint_ips
--   cfg.trunk_by_ip    : table returned by lookup_trunk_by_ip
function M.new_db(cfg)
    cfg = cfg or {}
    local db = {}
    db._cfg = cfg

    function db.lookup_rcf(did)
        cfg.last_rcf_did = did
        return cfg.rcf
    end

    -- Programmable Voice (contract K2). Every function returns (value, answered).
    --   cfg.pv_number            : pv_fs_number row (or nil)
    --   cfg.pv_call              : pv_fs_call row (or nil)
    --   cfg.pv_commands          : queue of { id=, command=, args=<JSON text> }
    --   cfg.pv_secrets           : signing secrets, newest first (default none)
    --   cfg.pv_call_seconds      : number, or function(customer_id, destination)
    --   cfg.pv_inbound_seconds   : number
    --   cfg.pv_unavailable       : table of function names that cannot be asked
    local function pv_down(name)
        return type(cfg.pv_unavailable) == "table" and cfg.pv_unavailable[name] == true
    end

    function db.lookup_pv_number(did)
        cfg.last_pv_did = did
        if pv_down("lookup_pv_number") then return nil, false end
        return cfg.pv_number, true
    end

    function db.lookup_pv_call(call_uuid)
        cfg.last_pv_call_uuid = call_uuid
        if pv_down("lookup_pv_call") then return nil, false end
        return cfg.pv_call, true
    end

    function db.pv_take_command(call_uuid)
        cfg.last_command_uuid = call_uuid
        if pv_down("pv_take_command") then return nil, false end
        return table.remove(cfg.pv_commands or {}, 1), true
    end

    function db.pv_signing_secrets(customer_id)
        cfg.last_secrets_customer = customer_id
        if pv_down("pv_signing_secrets") then return nil, false end
        return cfg.pv_secrets or {}, true
    end

    function db.pv_max_call_seconds(customer_id, destination)
        cfg.last_call_seconds = { customer_id = customer_id, destination = destination }
        if pv_down("pv_max_call_seconds") then return nil, false end
        local v = cfg.pv_call_seconds
        if type(v) == "function" then v = v(customer_id, destination) end
        if v == nil then v = 3600 end
        return v, true
    end

    function db.pv_max_inbound_seconds(customer_id)
        cfg.last_inbound_seconds_customer = customer_id
        if pv_down("pv_max_inbound_seconds") then return nil, false end
        local v = cfg.pv_inbound_seconds
        if v == nil then v = 3600 end
        return v, true
    end

    function db.lookup_trunk_did(did)
        cfg.last_trunk_did = did
        return cfg.trunk_did
    end

    -- UCaaS extension-by-DID lookup (extensions.assigned_did). Returns a row
    -- with extension / customer_id / display_name, or nil for "not found".
    function db.lookup_extension_did(did)
        cfg.last_extension_did = did
        return cfg.extension_did
    end

    function db.lookup_trunk_by_ip(ip)
        cfg.last_trunk_ip = ip
        return cfg.trunk_by_ip
    end

    function db.get_trunk_endpoint_ips(trunk_id)
        cfg.last_endpoint_trunk = trunk_id
        return cfg.endpoint_ips
    end

    function db.lookup_customer(id)
        cfg.last_customer_id = id
        return cfg.customer
    end

    -- Per-customer fraud policy (international flag + concurrent-call cap).
    -- cfg.fraud_policy : table returned ({ intl_enabled=, max_concurrent= }) or
    --                    nil (= unreadable; callers must fail closed).
    function db.get_customer_fraud_policy(id)
        cfg.last_policy_customer = id
        if cfg.fraud_policy == nil then return nil, "db_error" end
        return cfg.fraud_policy, nil
    end

    -- Outbound caller ID lookup, keyed on (extension, customer_id). Returns
    -- (row, answered). cfg.ext_dids maps "<customer_id>:<ext>" -> E.164;
    -- cfg.ext_did_unavailable = true simulates a database that cannot be asked.
    function db.lookup_did_for_extension(ext, customer_id)
        cfg.last_ext_lookup = { ext = ext, customer_id = customer_id }
        if cfg.ext_did_unavailable then return nil, false end
        if customer_id == nil or ext == nil then return nil, false end
        local did = (cfg.ext_dids or {})[tostring(customer_id) .. ":" .. tostring(ext)]
        if did then return { assigned_did = did }, true end
        return nil, true
    end

    -- Number ownership (programmable-voice <Dial callerId>). Returns
    -- (owned, answered). cfg.owned_numbers maps "<customer_id>:<10 digits>" -> true.
    function db.customer_owns_number(customer_id, did)
        cfg.last_owns = { customer_id = customer_id, did = did }
        if cfg.owns_unavailable then return false, false end
        return (cfg.owned_numbers or {})[tostring(customer_id) .. ":" .. tostring(did)] == true, true
    end

    -- Meeting-room lookup keyed on (customer_id, room_number). Returns
    -- (row, answered). cfg.rooms maps "<customer_id>:<room>" -> row.
    function db.lookup_conference_room(customer_id, room_number)
        cfg.last_room = { customer_id = customer_id, room_number = room_number }
        if cfg.rooms_unavailable then return nil, false end
        return (cfg.rooms or {})[tostring(customer_id) .. ":" .. tostring(room_number)], true
    end

    -- Visual Voicemail mailbox resolution. Default nil (no mailbox) so existing
    -- rcf/ucaas specs take the LEGACY spool path unchanged; a spec can set
    -- cfg.voicemail / cfg.attached_mailbox to exercise the new encrypted paths.
    function db.lookup_voicemail_did(did)
        cfg.last_voicemail_did = did
        return cfg.voicemail
    end

    function db.lookup_attached_mailbox(product, ref)
        cfg.last_attached = { product = product, ref = ref }
        return cfg.attached_mailbox
    end

    -- trunk_outbound.lua's default-DID fallback uses get_connection():execute().
    function db.get_connection()
        if cfg.connection == false then return nil end
        return {
            execute = function(_, _sql)
                return {
                    fetch = function() return cfg.default_did_row end,
                    close = function() end,
                }
            end,
        }
    end

    return db
end

-- Minimal redis mocks (fail-open no-ops). Returning these from load_module is
-- optional; passing nil also works since every redis call is `if redis then`.
function M.new_redis()
    local r = {}
    function r.check_prefix() return false, nil, nil end
    function r.cps_check() return true, 0 end
    function r.acquire_channel() return true, 0, 999 end
    function r.release_channel() return 0 end
    function r.velocity_check() return true, nil, 0 end
    function r.health_check() return true, "OK" end
    return r
end

function M.new_redis_cps()
    local r = {}
    function r.check_cps_with_tier()
        return { allowed = true, current_cps = 0, limit = 9999, tier = "free", tier_name = "Free" }
    end
    return r
end

return M
