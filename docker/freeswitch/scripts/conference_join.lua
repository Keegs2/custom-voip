-- conference_join.lua — join one of the customer's meeting rooms (*88<room>[*<pin>])
--
-- Run by the `conference_room` extension of the `default` dialplan context with:
--   conf_room_number    digits dialed after *88
--   conf_supplied_pin   digits dialed after the "*" separator ("" when none)
--   customer_id         directory variable (authenticated extension)
--
-- The room must exist for THIS customer (conferences.customer_id + room_number,
-- created through the API). Its PINs are the ones the API stored:
--   pin            when set, the caller must have dialed it (*88<room>*<pin>)
--   moderator_pin  when the caller dialed it, they join as moderator
-- The comparison is done here, by lib/outbound_policy.decide_conference_join.
-- The PIN is NOT passed to mod_conference as "+<pin>": that form makes the
-- first caller's digits the room PIN and checks later callers against whatever
-- they dialed themselves.
--
-- The room joins as  room_<customer_id>_<room>@video+flags{speak[|moderator]}
-- (mod_conference syntax: name@profile+flags{...}). The conference application
-- answers the channel itself; no explicit answer is issued before it (an
-- explicit answer blocks a WebRTC channel).
--
-- Size: the room holds at most its own max_members, never more than the
-- platform limit (lib/outbound_policy.MEETING_MAX_MEMBERS). The number is
-- handed to mod_conference as `conference_max_members`; it applies when the
-- room is created and mod_conference refuses the member after the last one.
--
-- One person, one place: a person (directory variable extension_id) who joins
-- a room they are already in replaces their earlier call (a second tab, a
-- second device, or the call a dropped connection left behind, which
-- FreeSWITCH keeps for detach-timeout-sec). Without this the same person is
-- drawn twice in the meeting picture.
--
-- Fail closed: no customer_id, an unknown room, a database that cannot be read
-- or a wrong PIN ends the call; nothing is joined.

local LOG = "[conference_join]"

local function load_module(name)
    local path = "/usr/local/freeswitch/scripts/lib/" .. name .. ".lua"
    local func, err = loadfile(path)
    if not func then
        freeswitch.consoleLog("ERR", LOG .. " failed to load " .. name .. ": " .. tostring(err) .. "\n")
        return nil
    end
    local ok, result = pcall(func)
    if not ok then
        freeswitch.consoleLog("ERR", LOG .. " failed to run " .. name .. ": " .. tostring(result) .. "\n")
        return nil
    end
    return result
end

if not session then
    freeswitch.consoleLog("ERR", LOG .. " no session object\n")
    return
end

local function get_var(name)
    local ok, val = pcall(function() return session:getVariable(name) end)
    if ok and val and val ~= "" then return val end
    return nil
end

local uuid = get_var("uuid") or "unknown"

local function reject(cause, reason)
    -- The reason is logged; a PIN never is.
    freeswitch.consoleLog("WARNING", string.format("%s [%s] refused: %s\n", LOG, uuid, tostring(reason)))
    pcall(function() session:setVariable("blocked_reason", "conference:" .. tostring(reason)) end)
    pcall(function() session:hangup(cause) end)
end

local policy = load_module("outbound_policy")
if not policy then
    reject("CALL_REJECTED", "policy_unavailable")
    return
end

local customer_id = policy.valid_customer_id(get_var("customer_id"))
local room_number = get_var("conf_room_number")
local supplied_pin = get_var("conf_supplied_pin") or ""

local room = nil
if customer_id and room_number then
    local db = load_module("db_client")
    if db and db.lookup_conference_room then
        local ok, row, answered = pcall(db.lookup_conference_room, customer_id, room_number)
        if ok and answered and type(row) == "table" then room = row end
    end
end

local decision = policy.decide_conference_join({
    customer_id = customer_id,
    room_number = room_number,
    supplied_pin = supplied_pin,
    room = room,
})

if not decision.allow then
    reject(decision.cause, decision.reason)
    return
end

freeswitch.consoleLog("INFO", string.format(
    "%s [%s] customer=%d room=%s moderator=%s\n",
    LOG, uuid, customer_id, room_number, tostring(decision.moderator)))

-- The channel variable carries the same member flags as the data string.
pcall(function() session:setVariable("conference_member_flags", decision.flags) end)
pcall(function() session:setVariable("conference_max_members", tostring(decision.max_members)) end)

-- One person, one place in the meeting (see the header). mod_hash remembers
-- the call each person joined with; an entry whose call is gone, or is no
-- longer in this room, is simply replaced. Best effort: any failure here
-- leaves the join itself untouched.
local member_key = policy.conference_member_key(decision.room_name, get_var("extension_id"))
if member_key and uuid:match("^[%w%-]+$") then
    pcall(function()
        local api = freeswitch.API()
        local function run(cmd, args)
            local out = api:execute(cmd, args)
            if type(out) ~= "string" then return "" end
            return (out:gsub("%s+$", ""))
        end
        local earlier = run("hash", "select/meeting_member/" .. member_key)
        if earlier ~= "" and earlier ~= uuid and earlier:match("^[%w%-]+$")
            and run("uuid_exists", earlier) == "true"
            and run("uuid_getvar", earlier .. " conference_name") == decision.room_name then
            freeswitch.consoleLog("INFO", string.format(
                "%s [%s] replaces this person's earlier call in the room\n", LOG, uuid))
            run("uuid_kill", earlier .. " NORMAL_CLEARING")
            -- Let the room take that member out before this one is counted
            -- (the room may be full).
            freeswitch.msleep(300)
        end
        run("hash", "insert/meeting_member/" .. member_key .. "/" .. uuid)
    end)
end

-- Name banner under this participant's tile on the meeting video canvas. Only
-- when the image's FreeSWITCH core can draw text (the entrypoint exports
-- CONF_VIDEO_BANNERS=true when the core is linked with FreeType): without it
-- mod_conference would draw an empty bar. The name is the directory's display
-- name (set by the API), never what the client sent, and it is reduced to plain
-- characters by lib/outbound_policy.conference_banner_text before it is set.
local banners_ok, banners = pcall(os.getenv, "CONF_VIDEO_BANNERS")
if banners_ok and banners == "true" and policy.conference_banner_text then
    local banner = policy.conference_banner_text(get_var("effective_caller_id_name"))
    if banner then
        pcall(function() session:setVariable("video_banner_text", banner) end)
    end
end

pcall(function() session:execute("conference", decision.data) end)
