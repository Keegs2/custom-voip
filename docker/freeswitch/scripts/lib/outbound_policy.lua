-- lib/outbound_policy.lua — who may dial what, and as whom (contracts C1 + C4)
--
-- The decision logic for calls that leave the platform toward the carrier on
-- behalf of a tenant: softphone (extension) PSTN calls from the `default`
-- dialplan context, <Dial> legs of programmable-voice documents, and PSTN legs
-- of UCaaS ring plans. It lives here, as pure functions, so it can be unit
-- tested; the dialplan XML only matches a shape and runs a script.
--
-- Nothing in this module talks to FreeSWITCH or the database. Callers pass in
-- the facts (channel variables, lookup results) and act on the decision.
--
-- Loaded through the loadfile() pattern (mod_lua's package searcher breaks
-- require() for script-directory modules).

local M = {}

-- ---------------------------------------------------------------------------
-- Destination policy
-- ---------------------------------------------------------------------------

-- Premium-rate NANP: always refused, with or without international calling.
--   NPA 900          pay-per-call
--   NXX 976 (any NPA) pay-per-call exchanges
M.PREMIUM_NPAS = { ["900"] = true }
M.PREMIUM_NXXS = { ["976"] = true }

-- NANP area codes OUTSIDE the United States and Canada. They are dialed like a
-- domestic number (+1 NPA NXX XXXX) but are billed as international and are the
-- classic toll-fraud destinations, so they need the customer's
-- international_calling_enabled flag. US territories (Puerto Rico 787/939,
-- US Virgin Islands 340, Guam 671, Northern Mariana Islands 670, American
-- Samoa 684) are part of the United States and are NOT in this list.
M.NON_US_CA_NPAS = {
    ["242"] = true,  -- Bahamas
    ["246"] = true,  -- Barbados
    ["264"] = true,  -- Anguilla
    ["268"] = true,  -- Antigua and Barbuda
    ["284"] = true,  -- British Virgin Islands
    ["345"] = true,  -- Cayman Islands
    ["441"] = true,  -- Bermuda
    ["473"] = true,  -- Grenada
    ["649"] = true,  -- Turks and Caicos Islands
    ["658"] = true,  -- Jamaica
    ["664"] = true,  -- Montserrat
    ["721"] = true,  -- Sint Maarten
    ["758"] = true,  -- Saint Lucia
    ["767"] = true,  -- Dominica
    ["784"] = true,  -- Saint Vincent and the Grenadines
    ["809"] = true,  -- Dominican Republic
    ["829"] = true,  -- Dominican Republic
    ["849"] = true,  -- Dominican Republic
    ["868"] = true,  -- Trinidad and Tobago
    ["869"] = true,  -- Saint Kitts and Nevis
    ["876"] = true,  -- Jamaica
}

-- to_nanp(value) -> ten_digits | nil
-- Accepts NXXNXXXXXX, 1NXXNXXXXXX and +1NXXNXXXXXX written with digits only
-- (an optional leading "+"). Anything else — letters, separators, a different
-- length, an NPA or NXX starting with 0/1 — is not a NANP number.
function M.to_nanp(value)
    if type(value) ~= "string" then return nil end
    local d = value:match("^%+?(%d+)$")
    if not d then return nil end
    if #d == 11 and d:sub(1, 1) == "1" then d = d:sub(2) end
    if #d ~= 10 then return nil end
    if not d:match("^[2-9]%d%d[2-9]%d%d%d%d%d%d$") then return nil end
    return d
end

-- check_nanp(ten_digits, intl_enabled) -> true | false, reason
-- intl_enabled must be exactly true to open the non-US/CA area codes; nil
-- (policy unreadable) and false both keep them closed.
function M.check_nanp(ten, intl_enabled)
    if type(ten) ~= "string" or not ten:match("^[2-9]%d%d[2-9]%d%d%d%d%d%d$") then
        return false, "not_nanp"
    end
    local npa, nxx = ten:sub(1, 3), ten:sub(4, 6)
    -- N11 is never an area code (211, 311, 411, 511, 611, 711, 811, 911).
    if npa:sub(2, 3) == "11" then return false, "service_code_npa:" .. npa end
    if M.PREMIUM_NPAS[npa] then return false, "premium_npa:" .. npa end
    if M.PREMIUM_NXXS[nxx] then return false, "premium_nxx:" .. nxx end
    if M.NON_US_CA_NPAS[npa] and intl_enabled ~= true then
        return false, "non_us_ca_npa:" .. npa
    end
    return true
end

-- is_emergency(value) -> boolean
-- Emergency and service short codes in every spelling a caller or an API
-- client can give them: N11 (211 ... 911), 933 (the 911 test line) and 988,
-- bare, with a leading "1" and with a leading "+". These are never dialed by
-- this module's callers; 911 from a softphone is routed by the dialplan's own
-- emergency extension before any script asks.
function M.is_emergency(value)
    if type(value) ~= "string" then return false end
    local d = value:match("^%+?(%d+)$")
    if not d then return false end
    if #d == 4 and d:sub(1, 1) == "1" then d = d:sub(2) end
    if #d ~= 3 then return false end
    return d:match("^[2-9]11$") ~= nil or d == "933" or d == "988"
end

-- check_destination(value, opts) -> { ok=true, dial=, e164=, nanp= } | { ok=false, reason= }
--   opts.intl_enabled   : customers.international_calling_enabled (true to allow)
--   opts.allow_non_nanp : accept a non-NANP E.164 number when intl_enabled
--                         (programmable-voice / ring-plan legs). The softphone
--                         dialplan never sets it: it is NANP only.
-- `dial` is what goes in the request URI toward the SBC (10 digits for NANP,
-- country code + number otherwise); `e164` is the "+"-prefixed form.
function M.check_destination(value, opts)
    opts = opts or {}
    if M.is_emergency(value) then return { ok = false, reason = "emergency_number" } end
    local ten = M.to_nanp(value)
    if ten then
        local ok, reason = M.check_nanp(ten, opts.intl_enabled)
        if not ok then return { ok = false, reason = reason } end
        return { ok = true, dial = ten, e164 = "+1" .. ten, nanp = true }
    end
    if type(value) ~= "string" then return { ok = false, reason = "not_a_number" } end
    local d = value:match("^%+?(%d+)$")
    if not d then return { ok = false, reason = "not_a_number" } end
    if not opts.allow_non_nanp then return { ok = false, reason = "not_nanp" } end
    if opts.intl_enabled ~= true then return { ok = false, reason = "international_not_enabled" } end
    if #d < 8 or #d > 15 then return { ok = false, reason = "bad_length" } end
    if d:sub(1, 1) == "0" or d:sub(1, 1) == "1" then return { ok = false, reason = "not_e164" } end
    return { ok = true, dial = d, e164 = "+" .. d, nanp = false }
end

-- ---------------------------------------------------------------------------
-- Caller ID (contract C1)
-- ---------------------------------------------------------------------------

-- valid_customer_id(value) -> integer | nil       a positive integer, digits only
function M.valid_customer_id(value)
    if type(value) == "number" then
        if value >= 1 and value == math.floor(value) then return math.floor(value) end
        return nil
    end
    if type(value) ~= "string" or not value:match("^%d+$") then return nil end
    local n = tonumber(value)
    if not n or n < 1 then return nil end
    return math.floor(n)
end

-- trusted_extension(vars) -> ext | nil
-- The calling extension as the DIRECTORY states it, never as the client states
-- it. `effective_caller_id_number` is a directory variable (the extension
-- number, contract C1). mod_verto's `verto_user` ("<ext>@<domain>") is the
-- authenticated login and is the second source. `caller_extension` is the value
-- this module stored earlier in the same call (the caller-ID step overwrites
-- effective_caller_id_number with the DID, so the extension is kept aside).
-- `caller_id_number` is supplied by the softphone itself and is deliberately
-- NOT consulted.
function M.trusted_extension(vars)
    vars = vars or {}
    local kept = vars.caller_extension
    if type(kept) == "string" and kept:match("^%d+$") and #kept <= 6 then return kept end
    local ext = vars.effective_caller_id_number
    if type(ext) == "string" and ext:match("^%d+$") and #ext <= 6 then return ext end
    local vu = vars.verto_user
    if type(vu) == "string" then
        local u = vu:match("^(%d+)@")
        if u and #u <= 6 then return u end
    end
    return nil
end

-- resolve_caller_id(args) -> ten_digits, source | nil, reason
--   args.customer_id   : channel variable set by the directory
--   args.extension     : trusted_extension() result
--   args.directory_did : ${outbound_caller_id_number} from the directory
--   args.lookup        : function(customer_id, extension) -> did | nil, ok
--                        `ok` is true when the database answered (did may be
--                        nil = no number assigned) and false/nil when it could
--                        not be asked. Optional.
-- Rule:
--   * No customer_id -> refused. Nothing is looked up by number alone.
--   * The number presented is the DIRECTORY's ${outbound_caller_id_number}. The
--     API leaves it empty unless the extension's assigned number is an
--     inventory number assigned to that customer, so: empty (or not a valid
--     NANP number) -> refused. There is no default number and no fallback to
--     another tenant's or the platform's number.
--   * The database lookup, keyed on customer_id + extension, can only CONFIRM
--     or REVOKE that value — never supply one the directory did not give. The
--     directory variables of a softphone are those of its sign-in; if the
--     extension's number was removed or changed since, the stale value is not
--     presented (refused until the softphone signs in again).
--   * When the database cannot be asked, the directory value stands.
function M.resolve_caller_id(args)
    args = args or {}
    local cid = M.valid_customer_id(args.customer_id)
    if not cid then return nil, "no_customer_id" end

    local did = args.directory_did
    if type(did) ~= "string" or did == "" then return nil, "no_assigned_number" end
    local ten = M.to_nanp(did)
    if not ten then return nil, "assigned_number_not_nanp" end

    if type(args.lookup) == "function" and args.extension then
        local ok_call, db_did, answered = pcall(args.lookup, cid, args.extension)
        if ok_call and answered then
            if type(db_did) ~= "string" or db_did == "" then
                return nil, "number_no_longer_assigned"
            end
            if M.to_nanp(db_did) ~= ten then
                return nil, "assigned_number_changed"
            end
            return ten, "directory+database"
        end
    end
    return ten, "directory"
end

-- caller_id_for_session(get_var, db) -> ten_digits, source, extension | nil, reason, extension
-- The one place a script turns channel variables into an outbound caller ID.
--   get_var(name) -> string | nil   reads a channel variable ("" counts as nil)
--   db                              lib/db_client (or nil when it did not load)
function M.caller_id_for_session(get_var, db)
    local function v(name)
        local val = get_var(name)
        if val == nil or val == "" then return nil end
        return val
    end
    local extension = M.trusted_extension({
        caller_extension = v("caller_extension"),
        effective_caller_id_number = v("effective_caller_id_number"),
        verto_user = v("verto_user"),
    })
    local lookup = nil
    if db and db.lookup_did_for_extension then
        lookup = function(cust, ext)
            local row, answered = db.lookup_did_for_extension(ext, cust)
            local did = (type(row) == "table") and row.assigned_did or nil
            return did, answered
        end
    end
    local did, source = M.resolve_caller_id({
        customer_id = v("customer_id"),
        extension = extension,
        directory_did = v("outbound_caller_id_number"),
        lookup = lookup,
    })
    return did, source, extension
end

-- ---------------------------------------------------------------------------
-- Softphone PSTN call (dialplan extension `default_outbound`)
-- ---------------------------------------------------------------------------

-- decide_default_outbound(input) -> decision
--   input.customer_id       : ${customer_id} (directory)
--   input.destination       : ${destination_number}
--   input.customer_active   : true when the customer row is active
--   input.intl_enabled      : customers.international_calling_enabled (or nil)
--   input.caller_id         : resolve_caller_id() result (10 digits) or nil
--   input.caller_id_reason  : why caller_id is nil
-- decision = { allow=true, dial=, e164=, caller_id= }
--          | { allow=false, cause=<FS hangup cause>, sip=<status>, reason= }
-- The order matters: identity first (no customer_id -> 403 before anything
-- about the destination is evaluated or logged as a routing attempt).
function M.decide_default_outbound(input)
    input = input or {}
    local function deny(cause, sip, reason)
        return { allow = false, cause = cause, sip = sip, reason = reason }
    end

    local cid = M.valid_customer_id(input.customer_id)
    if not cid then return deny("CALL_REJECTED", "403", "no_customer_id") end
    if input.customer_active ~= true then
        return deny("CALL_REJECTED", "403", "customer_not_active")
    end

    local dest = M.check_destination(input.destination, {
        intl_enabled = input.intl_enabled, allow_non_nanp = false,
    })
    if not dest.ok then
        return deny("CALL_REJECTED", "403", "destination:" .. tostring(dest.reason))
    end

    local from = M.to_nanp(input.caller_id or "")
    if not from then
        return deny("CALL_REJECTED", "403",
            "caller_id:" .. tostring(input.caller_id_reason or "no_assigned_number"))
    end

    return {
        allow = true, customer_id = cid,
        dial = dest.dial, e164 = dest.e164, caller_id = from,
    }
end

-- Per-customer velocity cap (new calls per minute) on softphone PSTN calls.
-- velocity_limit(customer_cpm, env_default) -> integer in 1..600
function M.velocity_limit(customer_cpm, env_default)
    local n = tonumber(customer_cpm)
    if not n or n < 1 then n = tonumber(env_default) end
    if not n or n < 1 then n = 30 end
    n = math.floor(n)
    if n > 600 then n = 600 end
    return n
end

-- mod_hash limit key for the velocity cap: customer_<id>_out
function M.velocity_key(customer_id)
    local cid = M.valid_customer_id(customer_id)
    if not cid then return nil end
    return string.format("customer_%d_out", cid)
end

-- should_try_next_carrier(disposition) -> boolean
-- After a failed carrier attempt, try the next carrier ONLY when the failure is
-- about the route. When the far end was reached (busy, no answer, rejected) or
-- the caller gave up, the same number is not dialed a second time.
local ROUTE_FAILURES = {
    [""] = true,
    NORMAL_TEMPORARY_FAILURE = true,
    RECOVERY_ON_TIMER_EXPIRE = true,
    NETWORK_OUT_OF_ORDER = true,
    DESTINATION_OUT_OF_ORDER = true,
    SERVICE_UNAVAILABLE = true,
    SWITCH_CONGESTION = true,
    NORMAL_CIRCUIT_CONGESTION = true,
    REQUESTED_CHAN_UNAVAIL = true,
    GATEWAY_DOWN = true,
    PROGRESS_TIMEOUT = true,
    BEARERCAPABILITY_NOTAVAIL = true,
    INTERWORKING = true,
}
function M.should_try_next_carrier(disposition)
    return ROUTE_FAILURES[tostring(disposition or "")] == true
end

-- ---------------------------------------------------------------------------
-- UCaaS meeting rooms (*88<room>[*<pin>])
-- ---------------------------------------------------------------------------

-- decide_conference_join(input) -> decision
--   input.customer_id  : ${customer_id} (directory)
--   input.room_number  : digits dialed after *88
--   input.supplied_pin : digits dialed after the "*" separator ("" when none)
--   input.room         : the conferences row for (customer_id, room_number):
--                        { pin=, moderator_pin=, status= }, or nil when there
--                        is no such room / the database could not be read
-- decision = { allow=true, data="room_<cid>_<n>@<profile>+flags{...}", flags=, moderator= }
--          | { allow=false, cause=, reason= }
-- The PIN the API stored is compared HERE. It is never placed in the conference
-- data string as "+<pin>": mod_conference treats a "+pin" in the data string as
-- the room's PIN when the room is created and as the value to check the caller
-- against otherwise, so a caller-supplied pin would authenticate against itself.
function M.decide_conference_join(input)
    input = input or {}
    local cid = M.valid_customer_id(input.customer_id)
    if not cid then return { allow = false, cause = "CALL_REJECTED", reason = "no_customer_id" } end
    local room_no = input.room_number
    if type(room_no) ~= "string" or not room_no:match("^%d+$") or #room_no < 2 or #room_no > 4 then
        return { allow = false, cause = "NO_ROUTE_DESTINATION", reason = "bad_room_number" }
    end
    local room = input.room
    if type(room) ~= "table" then
        return { allow = false, cause = "NO_ROUTE_DESTINATION", reason = "room_not_found" }
    end
    if room.status ~= nil and room.status ~= "active" then
        return { allow = false, cause = "CALL_REJECTED", reason = "room_disabled" }
    end

    local function nonempty(v) return type(v) == "string" and v ~= "" end
    local supplied = input.supplied_pin
    if type(supplied) ~= "string" then supplied = "" end
    if supplied ~= "" and not supplied:match("^%d+$") then
        return { allow = false, cause = "CALL_REJECTED", reason = "bad_pin_format" }
    end

    local moderator = false
    if nonempty(room.moderator_pin) and supplied == room.moderator_pin then
        moderator = true
    elseif nonempty(room.pin) and supplied ~= room.pin then
        return { allow = false, cause = "CALL_REJECTED",
                 reason = (supplied == "") and "pin_required" or "wrong_pin" }
    end

    local profile = input.profile or "video"
    local flags = moderator and "speak|moderator" or "speak"
    local room_name = string.format("room_%d_%s", cid, room_no)
    return {
        allow = true, moderator = moderator, flags = flags,
        room_name = room_name,
        max_members = M.conference_capacity(room),
        data = string.format("%s@%s+flags{%s}", room_name, profile, flags),
    }
end

-- conference_capacity(room) -> integer
-- How many members the meeting room may hold: the room's own max_members
-- (set through the API), never above MEETING_MAX_MEMBERS. That constant is
-- the platform limit and must equal max-members of the "video" profile
-- (conference.conf.xml) and MEETING_MAX_MEMBERS in the API
-- (services/conference_rooms.py); the largest video grid
-- (conference_layouts.conf.xml) must hold at least that many cameras, because
-- a camera with no tile is silently left out of the picture.
-- conference_join.lua passes the result to mod_conference as
-- `conference_max_members`, which applies when the room is created.
M.MEETING_MAX_MEMBERS = 50

function M.conference_capacity(room)
    local n = type(room) == "table" and tonumber(room.max_members) or nil
    if not n or n ~= math.floor(n) or n < 2 then return M.MEETING_MAX_MEMBERS end
    if n > M.MEETING_MAX_MEMBERS then return M.MEETING_MAX_MEMBERS end
    return math.floor(n)
end

-- conference_member_key(room_name, extension_id) -> string | nil
-- The mod_hash key under which conference_join.lua remembers which call of a
-- person is in a room ("one person, one place in the meeting"). nil unless
-- both parts are plain: the key is put on an API command line.
function M.conference_member_key(room_name, extension_id)
    if type(room_name) ~= "string" or not room_name:match("^room_%d+_%d+$") then return nil end
    local ext = tostring(extension_id or "")
    if not ext:match("^%d+$") or #ext > 12 then return nil end
    return room_name .. "_" .. ext
end

-- conference_banner_text(name) -> string | nil
-- The value of the `video_banner_text` channel variable: the participant's name
-- drawn by mod_conference under their tile on the meeting canvas (mux mode).
-- The name is customer text. mod_conference parses the variable itself: a
-- leading "{...}" is an option list split on "," and the text starts after the
-- first "}", so those characters must never come from the name. Only letters,
-- digits, spaces and . ' - (plus UTF-8 bytes, for accented names) are kept;
-- everything else becomes a space. At most 40 bytes, cut on a character
-- boundary. nil when nothing printable is left (no banner is set then).
--
-- Size: mod_conference makes the bar twice the font size high, whatever the
-- size of the tile, and the bar covers the bottom of the camera. On the
-- 1280x720 canvas a tile is 144 px high with 25 cameras and 90 px with 50, so
-- the font is held at 10-12 px (a 20-24 px bar): at 22 px the bar hid a third
-- of every face in a 5x5 grid and half of it beyond.
local BANNER_STYLE = "{fg=#ffffff,bg=#14161c,min_font_size=10,max_font_size=12}"

function M.conference_banner_text(name)
    if type(name) ~= "string" then return nil end
    local clean = name:gsub("[^%w%.'%- \128-\255]", " ")
    clean = clean:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")
    if #clean > 40 then
        clean = clean:sub(1, 40)
        -- Drop a UTF-8 sequence cut in the middle: trailing continuation bytes
        -- and the lead byte they belonged to.
        local cut = #clean
        while cut > 0 and clean:byte(cut) >= 128 and clean:byte(cut) < 192 do cut = cut - 1 end
        if cut > 0 and clean:byte(cut) >= 192 then
            local lead = clean:byte(cut)
            local need = (lead >= 240 and 4) or (lead >= 224 and 3) or 2
            if #clean - cut + 1 < need then clean = clean:sub(1, cut - 1) end
        end
        clean = clean:gsub(" $", "")
    end
    if clean == "" or not clean:match("[%w\128-\255]") then return nil end
    return BANNER_STYLE .. clean
end

return M
