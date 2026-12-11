-- handlers/api_voice.lua — the Programmable Voice engine
--
-- Fetches an XML document of instructions from the customer's server and runs
-- it on one call leg. Loaded with loadfile() and called as engine(entry):
--
--   inbound_router.lua   engine({ mode = "inbound", number = <pv_fs_number row> })
--   outbound_api.lua     engine({ mode = "rest",    call   = <pv_fs_call row> })
--   pv_reenter.lua       engine({ mode = "reenter" })    a live command (redirect)
--
-- What the engine guarantees (docs/PV_ENGINE.md has the detail):
--   * Limits fail closed. Concurrent calls per customer (mod_hash limit on
--     pv_<customer_id>), a maximum duration enforced by FreeSWITCH's scheduler,
--     and the destination policy (lib/outbound_policy) on every leg that leaves
--     the platform. Emergency and N11 numbers are never dialed.
--   * An inbound call is answered only when an instruction needs media, so
--     <Reject> really rejects and a dead webhook never produces an answered,
--     billed, silent call.
--   * Every URL from a customer is resolved, checked and pinned (lib/pv_net).
--     A URL inside a document may point at the platform API base only when
--     the document itself came from there.
--   * Every request is signed (lib/pv_sign); secrets are read by customer id
--     and exist only in this script's memory, never in a channel variable.
--   * Every customer value that reaches FreeSWITCH passed lib/sanitize.
--   * Each fact is reported as a pv::event (lib/pv_event). Status callbacks to
--     the customer are sent by the API, not from here.

package.path = "/usr/local/share/lua/5.3/?.lua;/usr/local/share/lua/5.3/?/init.lua;/usr/share/lua/5.3/?.lua;/usr/share/lua/5.3/?/init.lua;/usr/local/freeswitch/scripts/lib/?.lua;" .. (package.path or "")
package.cpath = "/usr/local/lib/lua/5.3/?.so;/usr/local/lib/lua/5.3/?/?.so;/usr/lib/lua/5.3/?.so;/usr/lib/lua/5.3/?/?.so;" .. (package.cpath or "")

local LOG_PREFIX = "[api_voice]"

local function env_int(name, default, low, high)
    local n = tonumber(os.getenv(name) or "")
    if not n then return default end
    n = math.floor(n)
    if n < low then return low end
    if n > high then return high end
    return n
end

local SBC_PROXY_IP = os.getenv("SBC_PROXY_IP") or "127.0.0.1"
local API_HOST = os.getenv("API_HOST")
local API_PORT = os.getenv("API_PORT")
local INGEST_SHARED_SECRET = os.getenv("INGEST_SHARED_SECRET")
local ALLOW_HTTP = (os.getenv("WEBHOOK_ALLOW_HTTP") == "true")   -- development only
local SIP_DIAL_ENABLED = (os.getenv("PV_SIP_DIAL_ENABLED") == "true")
local NODE = os.getenv("FS_NODE_ID") or "freeswitch"
local PV_DIR = os.getenv("PV_DIR") or "/dev/shm/pv"

-- Instruction fetch budget: FETCH_ATTEMPTS tries of FETCH_TIMEOUT seconds on a
-- URL, then the same on the fallback URL: at most about 12 s in all.
local FETCH_TIMEOUT = 3
local FETCH_ATTEMPTS = 2
-- Follow-on documents in one call: from customer servers, and (counted
-- separately) from the platform API base, whose documents are short by design.
local MAX_REDIRECT_DEPTH = 10
local MAX_PLATFORM_DOCUMENTS = 60
-- <Dial ringAll="true">: the most numbers that ring at once.
local RING_ALL_MAX = 10
-- Spoken once when a follow-on document cannot be fetched on an answered call.
local FETCH_FAILED_TEXT = "We're sorry, this call can't be completed right now."
local MAX_VERBS_PER_CALL = 1000
local GATHER_DEFAULT_TIMEOUT = 5
local DIAL_DEFAULT_TIMEOUT = 30
local MAX_CALL_SECONDS = 14400
local RECORD_MAX_SECONDS = env_int("PV_RECORD_MAX_SECONDS", 3600, 1, MAX_CALL_SECONDS)
local RECORD_DEFAULT_TIMEOUT = 5
local STREAM_SAMPLE_RATE = os.getenv("STREAM_SAMPLE_RATE") or "8000"
local STREAM_CONNECT_SECONDS = 5
local MEDIA_MAX_BYTES = 5 * 1024 * 1024
local MEDIA_TIMEOUT = 10
local MEDIA_CACHE_MINUTES = 15
local MEDIA_CACHE_FILES = 50
local ALL_KEYS = "1234567890*#"
local RINGBACK = "%(2000,4000,440,480)"
-- Per-leg media settings for a leg this engine plays, speaks or records on.
-- Set on the leg only, before it is answered; never a profile setting.
local RTP_TIMER = "soft"
local JITTER_BUFFER = "60:200"

-- <Say> engine (docker/freeswitch/CLAUDE.md "TTS"): `speak` is invoked as
-- <engine>|<voice>|<text>.
local TTS_ENGINE = os.getenv("TTS_ENGINE") or "tts_commandline"
local TTS_DEFAULT_VOICE = os.getenv("TTS_DEFAULT_VOICE") or "slt"
local CONF_PROFILE_AUDIO = os.getenv("CONF_AUDIO_PROFILE") or "default"
local CONF_PROFILE_VIDEO = os.getenv("CONF_VIDEO_PROFILE") or "video"

-- Voice names: for flite, the common voice tokens are mapped to the voices it
-- ships; any other engine receives the requested voice as it is.
local FLITE_VOICE_MAP = {
    ["man"]   = "rms",  ["male"] = "rms",
    ["woman"] = "slt",  ["female"] = "slt",
    ["alice"] = "slt",
    ["kal"]   = "kal",  ["kal16"] = "kal16",
    ["awb"]   = "awb",  ["rms"] = "rms",   ["slt"] = "slt",
}

local function map_tts_voice(voice, language)
    -- Non-flite engines own their voice catalog: pass the requested voice through.
    if TTS_ENGINE ~= "flite" then
        return voice or TTS_DEFAULT_VOICE
    end
    if not voice or voice == "" then
        -- A language hint with no voice: en male-ish default, else the configured default.
        return TTS_DEFAULT_VOICE
    end
    local key = tostring(voice):lower()
    -- Twilio "Polly.Joanna" / "Google.en-US-Wavenet-D" → strip vendor prefix, then
    -- fall back to the configured default (flite can't render those exact voices).
    if FLITE_VOICE_MAP[key] then
        return FLITE_VOICE_MAP[key]
    end
    -- Gendered guess from a vendor voice name when we can infer it.
    if key:find("joanna") or key:find("salli") or key:find("kendra")
        or key:find("woman") or key:find("female") then
        return "slt"
    end
    if key:find("matthew") or key:find("joey") or key:find("man") then
        return "rms"
    end
    return TTS_DEFAULT_VOICE
end

-- Strip SSML so markup is NEVER read literally. We are not a full SSML engine;
-- we remove tags (<speak>, <break>, <prosody>, <say-as>, ...) and decode the
-- five XML entities, leaving the plain spoken text. <break>/<say-as> nuances are
-- intentionally dropped (documented limitation) — correctness over fidelity.
local function strip_ssml(text)
    if not text or text == "" then return text end
    -- Only do work if it actually looks like markup.
    if not text:find("<", 1, true) then return text end
    local t = text
    -- <break .../> and <break></break> → a small spoken pause (comma).
    t = t:gsub("<%s*[bB][rR][eE][aA][kK][^>]*/?>", ", ")
    -- Drop every remaining tag (opening, closing, self-closing).
    t = t:gsub("<%s*/?%s*[%w:_%-]+[^>]*>", " ")
    -- Decode the standard XML entities that survive in text nodes.
    t = t:gsub("&lt;", "<"):gsub("&gt;", ">"):gsub("&quot;", '"')
         :gsub("&apos;", "'"):gsub("&amp;", "&")
    -- Collapse whitespace introduced by tag removal.
    t = t:gsub("%s+", " "):gsub("^%s*(.-)%s*$", "%1")
    return t
end


local function sanitize_token(s)
    s = tostring(s or ""):lower()
    s = s:gsub("[^%a%d]", "_")
    s = s:gsub("_+", "_"):gsub("^_+", ""):gsub("_+$", "")
    if s == "" then s = "default" end
    return s
end

-- ============================================
-- Libraries (loadfile(): see scripts/CLAUDE.md, mod_lua module loading)
-- ============================================

local function load_lib(name)
    local path = "/usr/local/freeswitch/scripts/lib/" .. name .. ".lua"
    local chunk, lerr = loadfile(path)
    if not chunk then
        freeswitch.consoleLog("ERR", string.format("%s cannot load %s: %s\n", LOG_PREFIX, path, tostring(lerr)))
        return nil
    end
    local ok, mod = pcall(chunk)
    if not ok then
        freeswitch.consoleLog("ERR", string.format("%s cannot initialise %s: %s\n", LOG_PREFIX, name, tostring(mod)))
        return nil
    end
    return mod
end

local xml_lib = load_lib("xml")
local hmac = load_lib("hmac_sha256")
local json = load_lib("json")
local sanitize = load_lib("sanitize")
local internal_url = load_lib("internal_url")
local outbound_policy = load_lib("outbound_policy")
local pv_sign = load_lib("pv_sign")
local pv_net = load_lib("pv_net")
local pv_event = load_lib("pv_event")
local pv_rec = load_lib("pv_rec")
local db = load_lib("db_client")

-- This platform's own addresses: never the target of a fetch or a <Sip> leg.
local PLATFORM_HOSTS = {}
for _, name in ipairs({ "EXTERNAL_SIP_IP", "EXTERNAL_RTP_IP", "SBC_PROXY_IP",
                        "SBC_PROXY_IP_FAILOVER", "API_HOST", "DB_HOST", "REDIS_HOST",
                        "HOMER_IP" }) do
    local v = os.getenv(name)
    if v and v ~= "" then PLATFORM_HOSTS[#PLATFORM_HOSTS + 1] = v end
end


-- ============================================
-- Document parser
-- ============================================
-- lib/xml.lua parses; this flattens the tree into the instruction list: the
-- children of <Response> are the instructions, each with its attributes, its
-- own text and its element children. A malformed document is an error, never
-- a partial list.

-- BEGIN PARSER SECTION
-- (Sliced verbatim by tests/twiml/lua_parser_harness.lua. Keep this region
--  self-contained except for the injected upvalue `xml_lib`.)
local function parse_xml(xml_string)
    if not xml_string or xml_string == "" then
        return nil, "Empty XML string"
    end
    if not xml_lib then
        return nil, "XML library unavailable"
    end

    local root, perr = xml_lib.parse(xml_string)
    if not root then
        return nil, "malformed XML: " .. tostring(perr)
    end

    -- TwiML is case-sensitive on the root element: it must be exactly <Response>.
    if root.tag ~= "Response" then
        return nil, "No <Response> root element found (got <" .. tostring(root.tag) .. ">)"
    end

    local function trim(s)
        return (tostring(s or ""):gsub("^%s*(.-)%s*$", "%1"))
    end

    local verbs = {}
    for _, child in ipairs(root.kids) do
        if type(child) == "table" then
            -- Element children of this verb (Gather>Say/Play/Pause, Dial>Number, ...)
            local elem_kids = {}
            for _, gk in ipairs(child.kids) do
                if type(gk) == "table" then
                    elem_kids[#elem_kids + 1] = gk
                end
            end

            local verb = {
                verb = child.tag,
                attrs = child.attrs,
                text = trim(xml_lib.direct_text(child)),
                children = {},
            }

            for _, gk in ipairs(elem_kids) do
                table.insert(verb.children, {
                    verb = gk.tag,
                    attrs = gk.attrs,
                    text = trim(xml_lib.direct_text(gk)),
                })
            end

            table.insert(verbs, verb)
        end
    end

    return verbs, nil
end
-- END PARSER SECTION

-- ============================================
-- Pure helpers
-- ============================================

local function url_encode(value)
    return (tostring(value):gsub("([^%w%-_.~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end))
end

-- Form-encode `params` with the keys in bytewise order, so the body that is
-- signed is the body that is sent, every time.
local function form_body(params)
    local keys = {}
    for k in pairs(params) do keys[#keys + 1] = k end
    table.sort(keys, pv_sign.bytewise)
    local parts = {}
    for i, k in ipairs(keys) do
        parts[i] = url_encode(k) .. "=" .. url_encode(params[k])
    end
    return table.concat(parts, "&")
end

-- Resolve a URL from a document against the URL the document came from.
-- Returns nil when it cannot be made absolute.
local function resolve_url(url, base_url)
    if type(url) ~= "string" then return nil end
    url = url:gsub("^%s+", ""):gsub("%s+$", "")
    if url == "" then return nil end
    if url:match("^https?://") then return url end
    local base = type(base_url) == "string" and base_url:match("^(https?://[^/?#]+)") or nil
    if not base then return nil end
    if url:sub(1, 1) ~= "/" then url = "/" .. url end
    return base .. url
end

local function http_method(value, default)
    if value == "GET" or value == "get" then return "GET" end
    if value == "POST" or value == "post" then return "POST" end
    return default or "POST"
end

local function is_true(value)
    return value == "true" or value == "1"
end

-- Attributes reported in a `verb` event. Text content, <Sip> credentials and
-- media-stream URLs (which carry credentials) are never reported.
local EVENT_ATTRS = {
    "voice", "language", "loop", "length", "reason", "numDigits", "timeout", "finishOnKey",
    "action", "method", "actionOnEmptyResult", "callerId", "record", "timeLimit", "ringAll",
    "hangupOnStar", "answerOnBridge", "maxLength", "playBeep", "muted",
    "startConferenceOnEnter", "endConferenceOnExit", "beep", "maxParticipants",
    "waitUrl", "waitMethod",
}
local EVENT_URL_ATTRS = { action = true, waitUrl = true }

local function event_attrs(attrs)
    local out = {}
    for _, name in ipairs(EVENT_ATTRS) do
        local v = attrs and attrs[name]
        if type(v) == "string" then
            if EVENT_URL_ATTRS[name] then v = pv_event.safe_url(v) or "" end
            out[name] = v:sub(1, 256)
        end
    end
    return out
end

-- Terminal call status (contract K2) of a leg from its hang-up cause.
local function final_status(answered, cause)
    if answered then return "completed" end
    if cause == "USER_BUSY" then return "busy" end
    if cause == "NO_ANSWER" or cause == "NO_USER_RESPONSE" or cause == "ALLOTTED_TIMEOUT"
        or cause == "PROGRESS_TIMEOUT" then
        return "no-answer"
    end
    if cause == "ORIGINATOR_CANCEL" then return "canceled" end
    return "failed"
end

-- The calling number of an inbound leg as the customer sees it: E.164 when the
-- network gave a number, "anonymous" otherwise. (Never handed to FreeSWITCH.)
local function caller_number(raw)
    local d = tostring(raw or ""):gsub("[^%d+]", "")
    local digits = d:match("^%+?(%d+)$")
    if not digits or #digits < 3 or #digits > 15 then return "anonymous" end
    local ten = outbound_policy.to_nanp(digits)
    if ten then return "+1" .. ten end
    return "+" .. digits
end

local function sip_code_of(value)
    local code = type(value) == "string" and value:match("(%d%d%d)") or nil
    return code and tonumber(code) or nil
end

-- ============================================
-- One call
-- ============================================

local function run(entry)
    if not session then
        freeswitch.consoleLog("ERR", LOG_PREFIX .. " no session\n")
        return
    end
    local function get_var(name)
        local ok, val = pcall(function() return session:getVariable(name) end)
        if ok and val and val ~= "" then return val end
        return nil
    end
    local function set_var(name, value)
        pcall(function() session:setVariable(name, tostring(value)) end)
    end
    local function session_ready()
        local ok, result = pcall(function() return session:ready() end)
        return ok and result and true or false
    end

    local uuid = get_var("uuid") or "unknown"
    local function log(level, msg)
        freeswitch.consoleLog(level, string.format("%s [%s] %s\n", LOG_PREFIX, uuid, msg))
    end

    local function end_now(cause)
        pcall(function() session:hangup(cause) end)
    end

    -- Without these the engine cannot keep its guarantees: nothing runs.
    if not (xml_lib and hmac and json and sanitize and internal_url and outbound_policy
            and pv_sign and pv_net and pv_event and pv_rec and db) then
        log("ERR", "a required library did not load; refusing the call")
        end_now("NORMAL_TEMPORARY_FAILURE")
        return
    end

    local api = freeswitch.API()
    local function api_exec(cmd)
        local ok, out = pcall(function() return api:executeString(cmd) end)
        if ok and type(out) == "string" then return out end
        return ""
    end
    local function now_ms()
        local ok, t = pcall(function() return tonumber(api:getTime()) end)
        if ok and t then return t end
        return os.time() * 1000
    end
    -- A new UUIDv4: FreeSWITCH's, or sixteen bytes from the kernel. Never a
    -- pseudo-random one (every script run starts from the same seed).
    local function new_uuid()
        local u = api_exec("create_uuid"):gsub("%s+", ""):lower()
        if pv_rec.valid_id(u) then return u end
        local f = io.open("/dev/urandom", "rb")
        local bytes = f and f:read(16) or nil
        if f then f:close() end
        if not bytes or #bytes ~= 16 then error("no source of UUIDs") end
        local b = { bytes:byte(1, 16) }
        b[7] = (b[7] & 0x0F) | 0x40
        b[9] = (b[9] & 0x3F) | 0x80
        return string.format("%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
            b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10], b[11], b[12], b[13],
            b[14], b[15], b[16])
    end

    -- The call. Everything a later re-entry needs is also kept in pv_* channel
    -- variables (ids and numbers only: never a URL, never a secret).
    local C = {
        mode = entry.mode,
        depth = 0,
        platform_depth = 0,
        verb_index = 0,
    }

    local events = pv_event.new({
        new_event = function(class, subclass) return freeswitch.Event(class, subclass) end,
        json = json, uuid = new_uuid, now_ms = now_ms, log = log,
    })
    local function emit(kind, detail, ids)
        return events.emit(ids or C, kind, detail)
    end
    -- A refusal that does not end the call by itself (a leg, a URL).
    local function note_refused(what, code, message)
        log("WARNING", string.format("refused %s: %s (%s)", what, code, tostring(message)))
        emit("refused", { what = what, code = code, message = tostring(message or code) })
    end

    local function hung_up()
        local state
        pcall(function() state = session:getState() end)
        return state == "CS_HANGUP" or state == "CS_REPORTING" or state == "CS_DESTROY"
    end
    -- A live command (uuid_transfer to pv_control) takes the channel away from
    -- this script: it is not ready, and it is not hung up either. The script
    -- must then leave the channel alone; pv_reenter.lua owns it now.
    local function taken_over()
        return not session_ready() and not hung_up()
    end

    local function end_call(cause, ended_by)
        if taken_over() then return end
        C.engine_ended = true
        C.end_cause = C.end_cause or cause
        if ended_by and not C.ended_by then C.ended_by = ended_by end
        end_now(cause)
    end
    -- A refusal that ends the call.
    local function refuse(what, code, message, cause)
        note_refused(what, code, message)
        end_call(cause, (what == "concurrency" or what == "balance" or what == "limit") and "limit" or "error")
    end

    local function complete()
        if C.completed or taken_over() then return end
        C.completed = true
        if session_ready() then
            C.engine_ended = true
            end_now("NORMAL_CLEARING")
        end
        local cause = get_var("hangup_cause")
        if not cause then
            pcall(function() cause = session:hangupCause() end)
            if cause == "" then cause = nil end
        end
        cause = cause or C.end_cause or "NORMAL_CLEARING"
        local now = now_ms()
        local answered_ms = tonumber(get_var("pv_answered_ms") or "")
        local started_ms = tonumber(get_var("pv_started_ms") or "") or now
        local ended_by = C.ended_by
        if not ended_by then
            if cause == "ALLOTTED_TIMEOUT" then
                ended_by = "limit"
            elseif cause == "MANAGER_REQUEST" then
                ended_by = "api"
            elseif not C.engine_ended then
                ended_by = (C.direction == "inbound") and "caller" or "callee"
            end
        end
        emit("call.completed", {
            status = final_status(answered_ms ~= nil, cause),
            hangup_cause = cause,
            sip_code = sip_code_of(get_var("sip_term_status") or get_var("sip_invite_failure_status")
                or get_var("proto_specific_hangup_cause")),
            duration_seconds = math.max(0, math.floor((now - started_ms) / 1000)),
            billsec = answered_ms and math.max(0, math.floor((now - answered_ms) / 1000)) or 0,
            ended_by = ended_by,
        })
        log("INFO", string.format("call ended cause=%s ended_by=%s", cause, tostring(ended_by)))
    end

    -- ----------------------------------------
    -- Limits (contract K4): each one fails closed
    -- ----------------------------------------

    local function limit_usage()
        return tonumber((api_exec(string.format("limit_usage hash pv pv_%d", C.customer_id)):gsub("%s+", "")))
    end

    -- One concurrent-call slot for this leg, held until it hangs up.
    local function take_slot()
        local max = C.max_concurrent
        if not max or max < 1 or max ~= math.floor(max) then
            refuse("concurrency", "limits_unavailable",
                "the concurrent-call limit could not be read", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        pcall(function()
            session:execute("limit", string.format("hash pv pv_%d %d !USER_BUSY", C.customer_id, max))
        end)
        if not session_ready() then
            C.engine_ended = true
            C.end_cause = "USER_BUSY"
            C.ended_by = "limit"
            note_refused("concurrency", "concurrency_limit",
                string.format("the account is at its limit of %d concurrent calls", max))
            return false
        end
        local usage = limit_usage()
        if not usage or usage < 1 then
            refuse("concurrency", "limits_unavailable",
                "the concurrent-call counter is not available", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        return true
    end

    -- ----------------------------------------
    -- HTTP: instruction fetches (lib/pv_net, lib/pv_sign)
    -- ----------------------------------------

    local net = pv_net.new({
        popen = io.popen, open = io.open, remove = os.remove, now_ms = now_ms,
        sanitize = sanitize, internal_url = internal_url,
    }, {
        dir = PV_DIR .. "/f", api_host = API_HOST, api_port = API_PORT,
        allow_http = ALLOW_HTTP, platform_hosts = PLATFORM_HOSTS,
        token = uuid:gsub("[^%w%-]", ""),
    })

    -- The customer's signing secrets, read once per script run and kept only
    -- here. false = the database could not be asked: nothing is sent then.
    local secrets
    local function signing_secrets()
        if secrets == nil then
            local ok, list, answered = pcall(db.pv_signing_secrets, C.customer_id)
            secrets = (ok and answered and type(list) == "table") and list or false
        end
        return secrets
    end

    local function ingest_header(target)
        if target.kind == "internal" and INGEST_SHARED_SECRET and INGEST_SHARED_SECRET ~= "" then
            return "X-Ingest-Secret: " .. INGEST_SHARED_SECRET
        end
        return nil
    end

    -- The document being run, and whether it came from the platform API base.
    local function set_document(url)
        C.doc_url = url
        C.doc_internal = net.is_internal(url)
    end
    -- The rule for a URL found INSIDE the current document: the platform API
    -- base only from a document that itself came from the platform API base.
    local function document_rule()
        return { internal = C.doc_internal == true }
    end

    -- One request for a document. Returns verbs | nil, error, may_retry.
    -- `rule` is document_rule() for a URL from a document, nil for a URL the
    -- platform stored (voice URL, fallback URL, live command).
    local function request_document(purpose, url, method, params, attempt, rule)
        local detail = {
            purpose = purpose, method = method, url = pv_event.safe_url(url) or "", attempt = attempt,
            signed = false, status_code = 0, latency_ms = 0, bytes = 0,
        }
        local function failed(err, may_retry)
            detail.error = err
            emit("fetch", detail)
            log("WARNING", string.format("fetch %s attempt %d failed: %s", purpose, attempt, err))
            return nil, err, may_retry
        end

        local target, why, refused = net.check(url, rule)
        if not target then
            if refused then note_refused("url", "url_not_allowed", why) end
            return failed(why, not refused)
        end
        local keys = signing_secrets()
        if keys == false then return failed("signing_unavailable", true) end

        local body, final_url = form_body(params), url
        if method == "GET" then
            if body ~= "" then
                final_url = url .. (url:find("?", 1, true) and "&" or "?") .. body
            end
            body = nil
        end
        detail.url = pv_event.safe_url(final_url)

        local headers = { "X-Crag-Call-Sid: " .. C.call_sid }
        local signature = pv_sign.headers(hmac, {
            secrets = keys, t = math.floor(now_ms() / 1000), method = method,
            url = final_url, body = body, params = params,
        })
        if signature then
            headers[#headers + 1] = "X-Revup-Signature: " .. signature["X-Revup-Signature"]
            headers[#headers + 1] = "X-Crag-Signature: " .. signature["X-Crag-Signature"]
            detail.signed = true
        end
        headers[#headers + 1] = ingest_header(target)

        local r = net.request({
            target = target, method = method, url = final_url, body = body,
            headers = headers, timeout = FETCH_TIMEOUT,
        })
        detail.status_code, detail.latency_ms, detail.bytes = r.status_code, r.latency_ms, r.bytes
        if not r.ok then
            local client_error = r.status_code >= 400 and r.status_code < 500
            return failed(r.error, not client_error)
        end
        local verbs = parse_xml(r.body)
        -- The body is not logged: a document can carry a credential.
        if not verbs then return failed("invalid_document", false) end
        emit("fetch", detail)
        return verbs
    end

    local function webhook_params(extra)
        local params = {
            CallSid = C.call_sid,
            AccountSid = C.account_sid,
            From = C.from,
            To = C.to,
            CallStatus = get_var("pv_answered_ms") and "in-progress" or "ringing",
            Direction = C.direction,
            ApiVersion = "v2",
        }
        for k, v in pairs(extra or {}) do params[k] = v end
        return params
    end

    -- Fetch a document: the URL, then the fallback URL. Returns verbs, url | nil.
    local function fetch_document(purpose, url, method, extra, rule)
        local params = webhook_params(extra)
        local plan = { { purpose, url, rule } }
        if C.fallback_url and C.fallback_url ~= url then
            plan[2] = { "fallback", C.fallback_url }
        end
        for _, step in ipairs(plan) do
            for attempt = 1, FETCH_ATTEMPTS do
                if hung_up() or taken_over() then return nil end
                local verbs, _, may_retry = request_document(step[1], step[2], method, params, attempt, step[3])
                if verbs then return verbs, step[2] end
                if not may_retry then break end
            end
        end
        return nil
    end

    -- ----------------------------------------
    -- Media
    -- ----------------------------------------

    local MEDIA_DIR = PV_DIR .. "/media"
    local media_seq = 0

    local function file_exists(path)
        local f = io.open(path, "rb")
        if not f then return false end
        f:close()
        return true
    end

    -- A customer media URL as a local file: fetched by the engine itself (same
    -- URL rule and pin as every fetch), kept in a small tmpfs cache. FreeSWITCH
    -- is only ever given the local path. Returns path | nil, reason.
    local function media_file(raw_url)
        if type(raw_url) ~= "string" then return nil, "empty" end
        local url = raw_url:gsub("^%s+", ""):gsub("%s+$", "")
        if url == "" then return nil, "empty" end
        if not sanitize.is_safe(url, true) then return nil, "forbidden_character" end
        local target, why, refused = net.check(url, document_rule())
        if not target then
            if refused then note_refused("url", "url_not_allowed", why) end
            return nil, why
        end
        pcall(function()
            local p = io.popen(string.format(
                "find '%s' -maxdepth 1 -type f -mmin +%d -delete 2>/dev/null; "
                .. "ls -1t '%s' 2>/dev/null | tail -n +%d | while read -r f; do rm -f -- '%s'/\"$f\"; done",
                MEDIA_DIR, MEDIA_CACHE_MINUTES, MEDIA_DIR, MEDIA_CACHE_FILES + 1, MEDIA_DIR), "r")
            if p then p:read("*a"); p:close() end
        end)
        local key = MEDIA_DIR .. "/" .. hmac.hex(hmac.sha256(url))
        for _, ext in ipairs({ ".wav", ".mp3" }) do
            if file_exists(key .. ext) then return key .. ext end
        end
        media_seq = media_seq + 1
        local part = string.format("%s.%s.%d.part", key, uuid:gsub("[^%w%-]", ""), media_seq)
        local r = net.request({
            target = target, method = "GET", url = url, headers = { ingest_header(target) },
            timeout = MEDIA_TIMEOUT, max_bytes = MEDIA_MAX_BYTES, save_to = part,
        })
        if not r.ok then return nil, r.error end
        local f = io.open(part, "rb")
        local head = f and f:read(12) or ""
        if f then f:close() end
        local ext
        if head:sub(1, 4) == "RIFF" and head:sub(9, 12) == "WAVE" then
            ext = ".wav"
        elseif head:sub(1, 3) == "ID3" or (#head >= 2 and head:byte(1) == 0xFF and head:byte(2) & 0xE0 == 0xE0) then
            ext = ".mp3"
        end
        if not ext or not os.rename(part, key .. ext) then
            os.remove(part)
            return nil, ext and "cache_unavailable" or "unsupported_media"
        end
        return key .. ext
    end

    local function ensure_answered()
        local answered = false
        pcall(function() answered = session:answered() end)
        if not answered then
            pcall(function() session:answer() end)
            pcall(function() answered = session:answered() end)
            if not answered or not session_ready() then return false end
            pcall(function() session:sleep(250) end)
        end
        if not get_var("pv_answered_ms") then set_var("pv_answered_ms", string.format("%d", now_ms())) end
        return true
    end

    local function tts_voice(attrs)
        local voice = map_tts_voice(attrs.voice, attrs.language or "en")
        return sanitize.voice_name(voice) or TTS_DEFAULT_VOICE
    end

    -- Speak customer text. Returns true when it was handed to FreeSWITCH.
    local function speak(voice, raw_text)
        local text, why = sanitize.spoken_text(strip_ssml(raw_text or ""))
        if not text then
            log("WARNING", "text refused (" .. tostring(why) .. ")")
            return false
        end
        pcall(function() session:execute("speak", TTS_ENGINE .. "|" .. voice .. "|" .. text) end)
        return true
    end

    local function play(raw_url)
        local path, why = media_file(raw_url)
        if not path then
            log("WARNING", "media refused or not fetched (" .. tostring(why) .. ")")
            return false, why
        end
        pcall(function() session:execute("playback", path) end)
        return true
    end

    -- ----------------------------------------
    -- Documents
    -- ----------------------------------------

    local execute_verbs

    -- Fetch a follow-on document and run it. A failed fetch ends the call:
    -- there is nothing left to do that the customer asked for.
    local function follow(purpose, url, method, extra)
        -- Two counters: documents asked of the platform API base, and
        -- documents asked of anywhere else.
        local limit
        if net.is_internal(url) then
            C.platform_depth = C.platform_depth + 1
            if C.platform_depth > MAX_PLATFORM_DOCUMENTS then limit = MAX_PLATFORM_DOCUMENTS end
        else
            C.depth = C.depth + 1
            if C.depth > MAX_REDIRECT_DEPTH then limit = MAX_REDIRECT_DEPTH end
        end
        if limit then
            refuse("limit", "too_many_redirects", "more than " .. limit .. " documents in one call",
                "NORMAL_TEMPORARY_FAILURE")
            return "stop"
        end
        local verbs, from_url = fetch_document(purpose, url, method, extra, document_rule())
        if not verbs then
            if not hung_up() and not taken_over() then
                log("ERR", purpose .. " document could not be fetched; ending the call")
                -- An answered call is told once, in the engine's own words
                -- (the same checked path as <Say>), instead of going silent.
                local answered = false
                pcall(function() answered = session:answered() end)
                if answered and session_ready() then
                    speak(tts_voice({}), FETCH_FAILED_TEXT)
                end
                if not taken_over() then end_call("NORMAL_TEMPORARY_FAILURE", "error") end
            end
            return "stop"
        end
        set_document(from_url)
        execute_verbs(verbs)
        return "stop"
    end

    -- An action URL from a document, made absolute, or the document's own URL.
    local function action_url(value)
        if value == nil or value == "" then return C.doc_url end
        return resolve_url(value, C.doc_url)
    end

    -- ----------------------------------------
    -- Verbs. Each returns flow ("stop" | nil), result (for verb.done).
    -- ----------------------------------------

    local function execute_say(verb)
        if not ensure_answered() then return "stop", "not_answered" end
        local loop = sanitize.bounded_int(verb.attrs.loop, 1, 20, 1)
        local voice = tts_voice(verb.attrs)
        for _ = 1, loop do
            if not session_ready() then break end
            if not speak(voice, verb.text) then return nil, "refused" end
        end
        return nil, "ok"
    end

    local function execute_play(verb)
        if not ensure_answered() then return "stop", "not_answered" end
        local loop = sanitize.bounded_int(verb.attrs.loop, 1, 20, 1)
        for _ = 1, loop do
            if not session_ready() then break end
            local ok, why = play(verb.text)
            if not ok then return nil, "failed:" .. tostring(why) end
        end
        return nil, "ok"
    end

    local function execute_pause(verb)
        local length = sanitize.bounded_int(verb.attrs.length, 0, 600, 1)
        pcall(function() session:execute("sleep", tostring(length * 1000)) end)
        return nil, "ok"
    end

    local function execute_hangup(verb)
        local reasons = { completed = "NORMAL_CLEARING", busy = "USER_BUSY",
                          rejected = "CALL_REJECTED", ["no-answer"] = "NO_ANSWER" }
        local reason = verb.attrs.reason
        local cause = reasons[reason or "completed"] or sanitize.hangup_cause(reason) or "NORMAL_CLEARING"
        end_call(cause)
        return "stop", "ok"
    end

    -- <Reject>: the call is refused, not answered. busy -> 486, otherwise 603.
    -- On a call that is already answered there is nothing to reject: it ends.
    local function execute_reject(verb)
        if get_var("pv_answered_ms") or C.direction ~= "inbound" then
            end_call("NORMAL_CLEARING")
            return "stop", "already_answered"
        end
        end_call(verb.attrs.reason == "busy" and "USER_BUSY" or "CALL_REJECTED")
        return "stop", verb.attrs.reason == "busy" and "busy" or "rejected"
    end

    -- Run one prompt of a <Gather> so that any key stops it. Returns the key.
    local function interruptible(fn)
        set_var("playback_terminator_used", "")
        fn()
        return get_var("playback_terminator_used")
    end

    local function execute_gather(verb)
        local a = verb.attrs
        if not ensure_answered() then return "stop", "not_answered" end
        local num_digits = sanitize.bounded_int(a.numDigits, 1, 128, 128)
        local timeout = sanitize.bounded_int(a.timeout, 1, 120, GATHER_DEFAULT_TIMEOUT)
        local finish = a.finishOnKey
        if finish == nil then
            finish = "#"
        elseif finish ~= "" then
            finish = sanitize.dtmf_key(finish) or "#"
        end

        -- Prompts: any key ends the prompt and is the first digit (barge-in).
        local first
        pcall(function() session:execute("set", "playback_terminators=" .. ALL_KEYS) end)
        for _, child in ipairs(verb.children or {}) do
            if first or not session_ready() then break end
            if child.verb == "Say" then
                local voice = tts_voice(child.attrs)
                local loop = sanitize.bounded_int(child.attrs.loop, 1, 20, 1)
                for _ = 1, loop do
                    if first or not session_ready() then break end
                    first = interruptible(function() speak(voice, child.text) end)
                end
            elseif child.verb == "Play" then
                first = interruptible(function() play(child.text) end)
            elseif child.verb == "Pause" then
                local ms = sanitize.bounded_int(child.attrs.length, 0, 600, 1) * 1000
                first = interruptible(function()
                    pcall(function() session:execute("sleep", tostring(ms)) end)
                end)
            end
        end
        pcall(function() session:execute("set", "playback_terminators=none") end)
        set_var("playback_terminator_used", "")
        if not session_ready() then return "stop", "call_ended" end

        local digits = ""
        local finished = false
        if first then
            if first == finish then finished = true else digits = first end
        end
        if not finished and #digits < num_digits then
            local ok, more = pcall(function()
                return session:getDigits(num_digits - #digits, finish, timeout * 1000, timeout * 1000)
            end)
            if ok and type(more) == "string" then digits = digits .. more end
        end
        digits = sanitize.dtmf_string(digits) or ""
        if not session_ready() then return "stop", "call_ended" end

        if digits == "" and not is_true(a.actionOnEmptyResult) then
            return nil, "no_input"
        end
        local url = action_url(a.action)
        if not url then
            note_refused("url", "url_not_allowed", "the Gather action is not an absolute or resolvable URL")
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
            return "stop", "bad_action"
        end
        return follow("action", url, http_method(a.method), { Digits = digits }), "digits"
    end

    -- conf_<cid>_<name>: the room name the API's conference control relies on.
    local function conference_room_name(name)
        return string.format("conf_%d_%s", C.customer_id, sanitize_token(name))
    end
    local function queue_name(name)
        return string.format("fifo_%d_%s", C.customer_id, sanitize_token(name))
    end

    local function hold_music(wait_url)
        if wait_url and wait_url ~= "" then
            local path, why = media_file(resolve_url(wait_url, C.doc_url) or wait_url)
            if path then return path end
            log("WARNING", "waitUrl not usable (" .. tostring(why) .. "); using silence")
        end
        return "silence_stream://-1"
    end

    local function execute_conference(verb)
        local name = verb.text or ""
        if name == "" then return nil, "no_name" end
        if not ensure_answered() then return "stop", "not_answered" end
        local a = verb.attrs or {}
        local profile = (a.video and a.video ~= "" and a.video ~= "false")
            and CONF_PROFILE_VIDEO or CONF_PROFILE_AUDIO
        local flags = { "speak" }
        if is_true(a.muted) then flags[#flags + 1] = "mute" end
        if a.startConferenceOnEnter == "false" then flags[#flags + 1] = "wait-mod" end
        if a.endConferenceOnExit == "true" then
            flags[#flags + 1] = "endconf"
            flags[#flags + 1] = "moderator"
        end
        local beep = a.beep or "true"
        if beep == "false" then
            set_var("conference_enter_sound", "")
            set_var("conference_exit_sound", "")
        elseif beep == "onEnter" then
            set_var("conference_exit_sound", "")
        elseif beep == "onExit" then
            set_var("conference_enter_sound", "")
        end
        set_var("conference_moh_sound", hold_music(a.waitUrl))
        local max_p = sanitize.bounded_int(a.maxParticipants, 0, 1000, 0)
        if max_p > 0 then set_var("conference_max_members", tostring(max_p)) end
        pcall(function()
            session:execute("conference", string.format("%s@%s+flags{%s}",
                conference_room_name(name), profile, table.concat(flags, "|")))
        end)
        return nil, "left"
    end

    local function execute_enqueue(verb)
        local name = verb.text or ""
        if name == "" then return nil, "no_name" end
        if not ensure_answered() then return "stop", "not_answered" end
        local a = verb.attrs or {}
        local qname = queue_name(name)
        local moh = hold_music(a.waitUrl)
        pcall(function() session:execute("fifo", string.format("%s in undef %s", qname, moh)) end)
        if not session_ready() then return "stop", "call_ended" end
        local fifo_status = get_var("fifo_status") or ""
        local result = (fifo_status == "DONE") and "bridged" or (fifo_status == "ABORT") and "leave" or "hangup"
        if a.action and a.action ~= "" then
            local url = action_url(a.action)
            if not url then
                end_call("NORMAL_TEMPORARY_FAILURE", "error")
                return "stop", "bad_action"
            end
            return follow("action", url, http_method(a.method), {
                QueueResult = result, QueueSid = qname,
                QueueTime = sanitize.bounded_int(get_var("fifo_target_seconds"), 0, 86400, 0),
            }), result
        end
        return nil, result
    end

    local function execute_dial_queue(queue_child, dial_verb)
        local name = queue_child.text or ""
        if name == "" then return nil, "no_name" end
        if not ensure_answered() then return "stop", "not_answered" end
        local qname = queue_name(name)
        set_var("continue_on_fail", "true")
        set_var("hangup_after_bridge", "false")
        pcall(function() session:execute("fifo", string.format("%s out nowait", qname)) end)
        if not session_ready() then return "stop", "call_ended" end
        local status = (get_var("fifo_status") == "DONE") and "completed" or "no-answer"
        local a = dial_verb.attrs
        if a.action and a.action ~= "" then
            local url = action_url(a.action)
            if not url then
                end_call("NORMAL_TEMPORARY_FAILURE", "error")
                return "stop", "bad_action"
            end
            return follow("action", url, http_method(a.method),
                { DialCallStatus = status, QueueSid = qname }), status
        end
        return nil, status
    end

    -- ----------------------------------------
    -- Recording (lib/pv_rec): tmpfs spool, queued upload
    -- ----------------------------------------

    local recorder = pv_rec.new({
        popen = io.popen, open = io.open, rename = os.rename, remove = os.remove,
        json = json, now = os.time, log = log,
    }, { dir = PV_DIR .. "/rec" })

    -- A place for a new recording, or nil after a `refused` event.
    local function start_recording(seconds, channels)
        local ok, why = recorder.room_for(seconds, channels)
        if not ok then
            note_refused("limit", "recording_unavailable", why)
            return nil
        end
        local id = new_uuid()
        return id, recorder.wav_path(id)
    end

    -- The file is closed: report it, queue it, start its upload.
    local function finish_recording(id, started_ms, channels, source)
        local size = recorder.size(id)
        if not size or size <= 44 then
            recorder.discard(id)
            return nil
        end
        local duration_ms = tonumber(get_var("record_ms") or "")
        if not duration_ms or duration_ms <= 0 then
            duration_ms = math.max(0, now_ms() - started_ms)
        end
        local queued = recorder.enqueue({
            recording_uuid = id, customer_id = C.customer_id, call_uuid = uuid,
            call_sid = C.call_sid, duration_ms = duration_ms, channels = channels,
            source = source, kind = (source == "dial") and "call" or "programmable",
        })
        if not queued then
            log("ERR", "recording " .. id .. " could not be queued; audio deleted")
            recorder.discard(id)
            return nil
        end
        emit("recording", {
            recording_uuid = id, seconds = math.floor(duration_ms / 1000 + 0.5),
            channels = channels, source = source,
        })
        api_exec("luarun pv_rec_upload.lua " .. id)
        return math.floor(duration_ms / 1000 + 0.5)
    end

    local function execute_record(verb)
        local a = verb.attrs
        if not ensure_answered() then return "stop", "not_answered" end
        local max_length = sanitize.bounded_int(a.maxLength, 1, RECORD_MAX_SECONDS, RECORD_MAX_SECONDS)
        local timeout = sanitize.bounded_int(a.timeout, 1, 600, RECORD_DEFAULT_TIMEOUT)
        local finish = sanitize.dtmf_key(a.finishOnKey or "#") or "#"

        local id, path = start_recording(max_length, 1)
        if not id then return nil, "refused" end

        if a.playBeep ~= "false" then
            pcall(function() session:execute("playback", "tone_stream://%(1000,0,640)") end)
        end
        set_var("playback_terminator_used", "")
        set_var("record_ms", "")
        pcall(function() session:execute("set", "playback_terminators=" .. finish) end)
        local started = now_ms()
        if session_ready() then
            pcall(function()
                session:execute("record", string.format("%s %d 200 %d", path, max_length, timeout))
            end)
        end
        pcall(function() session:execute("set", "playback_terminators=none") end)
        local key = get_var("playback_terminator_used") or ""
        local seconds = finish_recording(id, started, 1, "record")
        if not seconds then return nil, "empty" end
        if not session_ready() then return "stop", "call_ended" end

        local url = action_url(a.action)
        if not url then
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
            return "stop", "bad_action"
        end
        return follow("action", url, http_method(a.method), {
            RecordingSid = id, RecordingDuration = seconds, Digits = sanitize.dtmf_key(key) or "",
        }), "recorded"
    end

    -- ----------------------------------------
    -- <Dial>
    -- ----------------------------------------

    local function own_number()
        local own = (C.direction == "inbound") and C.to or C.from
        return outbound_policy.to_nanp((tostring(own or ""):gsub("[%s%-%.%(%)]", "")))
    end

    -- <Dial callerId>: presented only when it is a number the customer owns;
    -- otherwise the call's own Programmable Voice number.
    local function dial_caller_id(requested)
        local fallback = own_number()
        if not requested or requested == "" then return fallback end
        local ten = sanitize.nanp(requested)
        if not ten then return fallback end
        if fallback and ten == fallback then return ten end
        local ok, owned, answered = pcall(db.customer_owns_number, C.customer_id, ten)
        if ok and answered and owned then return ten end
        log("WARNING", "callerId is not a number this customer owns; using the call's own number")
        return fallback
    end

    -- A PSTN target: destination policy, then what the balance allows.
    -- Returns { dial=, e164=, seconds= } or nil after a `refused` event.
    local function pstn_target(text, time_limit)
        local digits = sanitize.digits(text)
        local dest = digits and outbound_policy.check_destination(digits, {
            intl_enabled = C.intl_enabled, allow_non_nanp = true,
        }) or { ok = false, reason = "not_a_number" }
        if not dest.ok then
            if dest.reason == "emergency_number" then
                note_refused("destination", "emergency_not_supported",
                    "emergency and service numbers cannot be called")
            else
                note_refused("destination", "destination_not_allowed", dest.reason)
            end
            return nil
        end
        local ok, seconds, answered = pcall(db.pv_max_call_seconds, C.customer_id, dest.e164)
        if not ok or not answered or not seconds then
            note_refused("limit", "limits_unavailable", "the balance could not be read")
            return nil
        end
        if seconds < 1 then
            note_refused("balance", "insufficient_balance", "the balance does not cover this destination")
            return nil
        end
        dest.seconds = math.min(seconds, time_limit, MAX_CALL_SECONDS)
        return dest
    end

    local function sip_target(child)
        if not SIP_DIAL_ENABLED then
            note_refused("destination", "sip_dial_disabled", "<Sip> is not enabled on this platform")
            return nil
        end
        local a = child.attrs or {}
        if (a.username and a.username ~= "") or (a.password and a.password ~= "") then
            note_refused("destination", "sip_credentials_not_supported",
                "<Sip> with a username or password is not supported")
            return nil
        end
        local uri, why = sanitize.sip_uri(child.text or "", PLATFORM_HOSTS)
        if not uri then
            note_refused("destination", "destination_not_allowed", why)
            return nil
        end
        return { endpoint = "sofia/external/" .. uri, to = uri }
    end

    local function client_target(child)
        local id, why = sanitize.client_identity(child.text or "")
        if not id then
            note_refused("destination", "destination_not_allowed", why)
            return nil
        end
        return {
            endpoint = string.format("verto.rtc/%s@customer_%d.voiceplatform.local", id, C.customer_id),
            to = "client:" .. id,
        }
    end

    -- Ring one target and bridge it. Returns the leg's terminal status.
    local function dial_leg(target, opts)
        -- Each leg is a concurrent call of the customer: refuse at the limit.
        local usage = limit_usage()
        if not usage or not C.max_concurrent then
            note_refused("concurrency", "limits_unavailable", "the concurrent-call counter is not available")
            return "failed"
        end
        if usage >= C.max_concurrent then
            note_refused("concurrency", "concurrency_limit",
                string.format("the account is at its limit of %d concurrent calls", C.max_concurrent))
            return "failed"
        end

        local leg_uuid = new_uuid()
        local leg = { call_sid = pv_event.call_sid(leg_uuid), customer_id = C.customer_id }
        local seconds = math.min(target.seconds or opts.time_limit, opts.time_limit)
        local vars = {
            "origination_uuid=" .. leg_uuid,
            string.format("call_timeout=%d", opts.timeout),
            "ignore_early_media=false",
            "product_type=api",
            string.format("customer_id=%d", C.customer_id),
            string.format("pv_customer_id=%d", C.customer_id),
            "pv_call_sid=" .. leg.call_sid,
            "pv_parent_call_sid=" .. C.call_sid,
            "pv_parent_uuid=" .. uuid,
            "pv_direction=outbound-dial",
            "force_process_cdr=true",
            string.format("execute_on_originate='limit hash pv pv_%d -1'", C.customer_id),
            "execute_on_ring='lua pv_leg.lua ringing'",
            string.format("execute_on_answer_1='sched_hangup +%d ALLOTTED_TIMEOUT'", seconds),
            "execute_on_answer_2='lua pv_leg.lua answered'",
        }
        if opts.caller_id then
            vars[#vars + 1] = "origination_caller_id_number=" .. opts.caller_id
            vars[#vars + 1] = "origination_caller_id_name=" .. opts.caller_id
        end
        local endpoint = target.endpoint
        if target.dial then
            vars[#vars + 1] = "sip_enable_soa=false"
            vars[#vars + 1] = "sip_h_X-Carrier=primary"
            vars[#vars + 1] = "sip_h_X-CID=" .. C.correlation_id
            endpoint = string.format("sofia/external/%s@%s:5060", target.dial, SBC_PROXY_IP)
        end

        emit("call.initiated", {
            direction = "outbound-dial", from = opts.caller_id or C.from,
            to = target.e164 or target.to, number_did = C.number_did,
            parent_call_sid = C.call_sid, node = NODE,
        }, leg)

        set_var("pv_dial_answered_ms", "")
        set_var("originate_disposition", "")
        local started = now_ms()
        pcall(function()
            session:execute("bridge", "{" .. table.concat(vars, ",") .. "}" .. endpoint)
        end)
        local ended = now_ms()

        local disposition = get_var("originate_disposition") or ""
        local answered_ms = tonumber(get_var("pv_dial_answered_ms") or "")
        local answered = disposition == "SUCCESS"
        local cause = answered and (get_var("bridge_hangup_cause") or "NORMAL_CLEARING")
            or (disposition ~= "" and disposition or "NORMAL_TEMPORARY_FAILURE")
        local status = final_status(answered, cause)
        local billsec = answered and math.max(0, math.floor((ended - (answered_ms or started)) / 1000)) or 0
        emit("call.completed", {
            status = status, hangup_cause = cause,
            sip_code = sip_code_of(get_var("last_bridge_proto_specific_hangup_cause")),
            duration_seconds = math.max(0, math.floor((ended - started) / 1000)),
            billsec = billsec,
            ended_by = (cause == "ALLOTTED_TIMEOUT") and "limit" or nil,
        }, leg)
        return status, leg.call_sid, billsec
    end

    -- <Dial ringAll="true">: every number rings at once, in ONE bridge. Each
    -- leg is still its own call: its own UUID and SID, its own slot (taken by
    -- execute_on_originate on that leg, released when that leg hangs up), its
    -- own balance bound, CDR and events. Returns status, SID, billsec.
    local function dial_ring_all(targets, opts)
        -- A free slot for every leg that will ring, before anything rings.
        local usage = limit_usage()
        if not usage or not C.max_concurrent then
            note_refused("concurrency", "limits_unavailable", "the concurrent-call counter is not available")
            return "failed"
        end
        local free = C.max_concurrent - usage
        local legs = {}
        for _, target in ipairs(targets) do
            if #legs >= free then
                note_refused("concurrency", "concurrency_limit",
                    string.format("the account is at its limit of %d concurrent calls", C.max_concurrent))
            else
                legs[#legs + 1] = { target = target }
            end
        end
        if #legs == 0 then return "failed" end
        if #legs == 1 then return dial_leg(legs[1].target, opts) end

        -- ignore_early_media=true: with several legs FreeSWITCH would otherwise
        -- pick the first leg that sends early media (a carrier's 183) and stop
        -- the others. The caller hears the ringback set by <Dial>.
        local shared = {
            string.format("call_timeout=%d", opts.timeout),
            "ignore_early_media=true",
            "product_type=api",
            string.format("customer_id=%d", C.customer_id),
            string.format("pv_customer_id=%d", C.customer_id),
            "pv_parent_call_sid=" .. C.call_sid,
            "pv_parent_uuid=" .. uuid,
            "pv_direction=outbound-dial",
            "force_process_cdr=true",
            string.format("execute_on_originate='limit hash pv pv_%d -1'", C.customer_id),
            "execute_on_ring='lua pv_leg.lua ringing'",
            "execute_on_answer_2='lua pv_leg.lua answered'",
            "origination_caller_id_number=" .. opts.caller_id,
            "origination_caller_id_name=" .. opts.caller_id,
            "sip_enable_soa=false",
            "sip_h_X-Carrier=primary",
            "sip_h_X-CID=" .. C.correlation_id,
        }
        local parts = {}
        for i, leg in ipairs(legs) do
            leg.uuid = new_uuid()
            leg.ids = { call_sid = pv_event.call_sid(leg.uuid), customer_id = C.customer_id }
            local seconds = math.min(leg.target.seconds or opts.time_limit, opts.time_limit)
            parts[i] = string.format(
                "[origination_uuid=%s,pv_call_sid=%s,execute_on_answer_1='sched_hangup +%d ALLOTTED_TIMEOUT']"
                .. "sofia/external/%s@%s:5060",
                leg.uuid, leg.ids.call_sid, seconds, leg.target.dial, SBC_PROXY_IP)
            emit("call.initiated", {
                direction = "outbound-dial", from = opts.caller_id,
                to = leg.target.e164, number_did = C.number_did,
                parent_call_sid = C.call_sid, node = NODE,
            }, leg.ids)
        end

        set_var("pv_dial_answered_ms", "")
        set_var("pv_dial_answered_uuid", "")
        set_var("originate_disposition", "")
        set_var("last_bridge_to", "")
        local started = now_ms()
        pcall(function()
            session:execute("bridge", "{" .. table.concat(shared, ",") .. "}" .. table.concat(parts, ","))
        end)
        local ended = now_ms()

        local disposition = get_var("originate_disposition") or ""
        local answered = disposition == "SUCCESS"
        local answered_ms = tonumber(get_var("pv_dial_answered_ms") or "")

        -- The leg that was bridged: FreeSWITCH's own record of the peer, else
        -- the leg that reported its answer, else the first leg.
        local winner
        if answered then
            for _, name in ipairs({ "last_bridge_to", "pv_dial_answered_uuid" }) do
                local peer = get_var(name)
                for _, leg in ipairs(legs) do
                    if not winner and peer == leg.uuid then winner = leg end
                end
            end
            winner = winner or legs[1]
        end

        -- How each leg ended: FreeSWITCH lists "<uuid>;<CAUSE>" per leg in
        -- originate_causes. A leg it does not name (or names with NONE) lost
        -- the race when another leg answered, and otherwise ended as the
        -- bridge as a whole did.
        local causes = get_var("originate_causes") or ""
        local fallback_cause = answered and "LOSE_RACE"
            or (disposition ~= "" and disposition or "NORMAL_TEMPORARY_FAILURE")
        local seen = {}
        for _, leg in ipairs(legs) do
            if leg == winner then
                leg.cause = get_var("bridge_hangup_cause") or "NORMAL_CLEARING"
                leg.status = "completed"
                leg.billsec = math.max(0, math.floor((ended - (answered_ms or started)) / 1000))
                leg.duration = math.max(0, math.floor((ended - started) / 1000))
            else
                local cause
                local at = causes:find(leg.uuid .. ";", 1, true)
                if at then cause = causes:match("^([A-Z_]+)", at + #leg.uuid + 1) end
                if not cause or cause == "NONE" then cause = fallback_cause end
                leg.cause = cause
                -- A leg stopped because another one answered was cancelled by
                -- the platform: it was never answered and bills nothing.
                leg.status = (cause == "LOSE_RACE") and "canceled" or final_status(false, cause)
                leg.billsec = 0
                leg.duration = math.max(0, math.floor((((answered and answered_ms) or ended) - started) / 1000))
            end
            seen[leg.status] = seen[leg.status] or leg
            emit("call.completed", {
                status = leg.status, hangup_cause = leg.cause,
                sip_code = (leg == winner) and sip_code_of(get_var("last_bridge_proto_specific_hangup_cause")) or nil,
                duration_seconds = leg.duration,
                billsec = leg.billsec,
                ended_by = (leg.cause == "ALLOTTED_TIMEOUT") and "limit" or nil,
            }, leg.ids)
        end

        if winner then return "completed", winner.ids.call_sid, winner.billsec end
        -- Nobody answered. One status for the whole dial, in this order: a
        -- phone rang out, a phone was busy, the caller gave up, anything else.
        -- The SID reported is the first leg (document order) with that status.
        for _, status in ipairs({ "no-answer", "busy", "canceled", "failed" }) do
            if seen[status] then return status, seen[status].ids.call_sid, 0 end
        end
        return "failed", legs[1].ids.call_sid, 0
    end

    local function execute_dial(verb)
        local a = verb.attrs
        for _, child in ipairs(verb.children or {}) do
            if child.verb == "Conference" then return execute_conference(child) end
            if child.verb == "Queue" then return execute_dial_queue(child, verb) end
        end

        local opts = {
            timeout = sanitize.bounded_int(a.timeout, 1, 600, DIAL_DEFAULT_TIMEOUT),
            time_limit = sanitize.bounded_int(a.timeLimit, 1, MAX_CALL_SECONDS, MAX_CALL_SECONDS),
        }

        -- ringAll: numbers only (any other kind of target: one after another,
        -- as without the attribute), and at most RING_ALL_MAX of them.
        local ring_all = is_true(a.ringAll)
        local numbers = (verb.text and verb.text ~= "") and 1 or 0
        for _, child in ipairs(verb.children or {}) do
            if child.verb == "Number" then
                if child.text and child.text ~= "" then numbers = numbers + 1 end
            elseif child.verb == "Sip" or child.verb == "Client" then
                ring_all = false
            end
        end
        local too_many = ring_all and numbers > RING_ALL_MAX
        if too_many then
            note_refused("limit", "too_many_targets",
                string.format("ringAll takes at most %d numbers", RING_ALL_MAX))
        end

        -- Targets in document order; each is validated before anything rings.
        local targets = {}
        local function add_number(text)
            if text and text ~= "" then targets[#targets + 1] = pstn_target(text, opts.time_limit) end
        end
        for _, child in ipairs(too_many and {} or verb.children or {}) do
            if child.verb == "Number" then
                add_number(child.text)
            elseif child.verb == "Sip" then
                targets[#targets + 1] = sip_target(child)
            elseif child.verb == "Client" then
                targets[#targets + 1] = client_target(child)
            end
        end
        if not too_many then add_number(verb.text) end
        if ring_all then
            -- The same number twice would ring one phone twice.
            local unique, seen = {}, {}
            for _, t in ipairs(targets) do
                if not seen[t.dial] then
                    seen[t.dial] = true
                    unique[#unique + 1] = t
                end
            end
            targets = unique
        end

        local status, leg_sid, billsec = "failed", nil, 0
        local recording_id, recording_seconds
        if #targets > 0 then
            opts.caller_id = dial_caller_id(a.callerId)
            local needs_caller_id = false
            for _, t in ipairs(targets) do
                if t.dial then needs_caller_id = true end
            end
            if needs_caller_id and not opts.caller_id then
                note_refused("destination", "caller_id_not_allowed", "no owned number to present")
                targets = {}
            end
        end

        if #targets > 0 then
            -- answerOnBridge: the caller keeps ringing until the far end answers.
            if not is_true(a.answerOnBridge) and not ensure_answered() then
                return "stop", "not_answered"
            end
            set_var("ringback", RINGBACK)
            set_var("transfer_ringback", RINGBACK)
            set_var("continue_on_fail", "true")
            set_var("hangup_after_bridge", "false")
            set_var("bridge_terminate_key", is_true(a.hangupOnStar) and "*" or "")

            local record = a.record and a.record ~= "" and a.record ~= "false" and a.record ~= "do-not-record"
            local channels = (record and a.record:find("dual", 1, true)) and 2 or 1
            local record_path, record_started
            if record then
                recording_id, record_path = start_recording(RECORD_MAX_SECONDS, channels)
                if recording_id then
                    pcall(function()
                        session:execute("set", "RECORD_STEREO=" .. (channels == 2 and "true" or "false"))
                    end)
                    set_var("record_ms", "")
                    record_started = now_ms()
                    pcall(function()
                        session:execute("record_session",
                            string.format("%s +%d", record_path, RECORD_MAX_SECONDS))
                    end)
                end
            end

            if ring_all and #targets > 1 then
                if session_ready() then status, leg_sid, billsec = dial_ring_all(targets, opts) end
            else
                for _, target in ipairs(targets) do
                    if not session_ready() then break end
                    status, leg_sid, billsec = dial_leg(target, opts)
                    if status == "completed" then break end
                end
            end

            if recording_id then
                pcall(function() session:execute("stop_record_session", record_path) end)
                recording_seconds = finish_recording(recording_id, record_started, channels, "dial")
            end
            -- With answerOnBridge the bridge answered this leg.
            local answered = false
            pcall(function() answered = session:answered() end)
            if answered and not get_var("pv_answered_ms") then
                set_var("pv_answered_ms", string.format("%d", now_ms()))
            end
        end

        if not session_ready() then return "stop", status end
        if not a.action or a.action == "" then return nil, status end
        local url = action_url(a.action)
        if not url then
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
            return "stop", "bad_action"
        end
        local extra = { DialCallStatus = status, DialCallDuration = billsec or 0 }
        if leg_sid then extra.DialCallSid = leg_sid end
        if recording_seconds then
            extra.RecordingSid = recording_id
            extra.RecordingDuration = recording_seconds
        end
        return follow("action", url, http_method(a.method), extra), status
    end

    local function execute_redirect(verb)
        local url = resolve_url(verb.text, C.doc_url)
        if not url then return nil, "no_url" end
        return follow("redirect", url, http_method(verb.attrs.method)), "redirected"
    end

    -- ----------------------------------------
    -- Media streams (mod_audio_stream)
    -- ----------------------------------------

    local function stream_start(raw_url)
        local url, why = sanitize.ws_url(raw_url or "")
        if not url then return false, "url_refused:" .. tostring(why) end
        -- The same host rule as a fetch (ws -> http, wss -> https): the platform
        -- API base, or a public host over TLS. mod_audio_stream opens the
        -- socket itself, so this connection is checked but not pinned.
        local target, refused_why, refused = net.check((url:gsub("^ws", "http", 1)), document_rule())
        if not target then
            if refused then note_refused("url", "url_not_allowed", refused_why) end
            return false, "url_refused:" .. tostring(refused_why)
        end
        if api_exec("module_exists mod_audio_stream"):gsub("%s+", "") ~= "true" then
            return false, "module_not_loaded"
        end
        -- The URL can carry a credential: it is never logged.
        api_exec(string.format("uuid_audio_stream %s start %s mono %s", uuid, url, STREAM_SAMPLE_RATE))
        return true
    end

    local function execute_stream(verb)
        if not ensure_answered() then return "stop", "not_answered" end
        local ok, why = stream_start(verb.attrs.url or verb.text)
        return nil, ok and "started" or why
    end

    -- <Connect><Stream>: the verb lasts as long as the WebSocket peer does.
    -- When the peer never connects, or goes away, the verb ends and the
    -- document continues; the call is never left open and silent.
    local function execute_connect(verb)
        local stream
        for _, child in ipairs(verb.children or {}) do
            if child.verb == "Stream" then stream = child break end
        end
        if not stream then return nil, "no_stream" end
        if not ensure_answered() then return "stop", "not_answered" end

        local ok_consumer, consumer = pcall(function()
            local c = freeswitch.EventConsumer("CUSTOM", "mod_audio_stream::connect")
            c:bind("CUSTOM", "mod_audio_stream::disconnect")
            c:bind("CUSTOM", "mod_audio_stream::error")
            return c
        end)
        if not ok_consumer or not consumer then return nil, "stream_events_unavailable" end

        local ok, why = stream_start(stream.attrs.url or stream.text)
        if not ok then return nil, why end

        local connected, result = false, "call_ended"
        local waited_ms = 0
        while session_ready() do
            pcall(function() session:execute("sleep", "500") end)
            waited_ms = waited_ms + 500
            local over = false
            while true do
                local e
                pcall(function() e = consumer:pop(0) end)
                if not e then break end
                if e:getHeader("Unique-ID") == uuid then
                    local kind = e:getHeader("Event-Subclass")
                    if kind == "mod_audio_stream::connect" then
                        connected = true
                    else
                        over = true
                    end
                end
            end
            if over then
                result = connected and "stream_ended" or "connect_failed"
                break
            end
            if not connected and waited_ms >= STREAM_CONNECT_SECONDS * 1000 then
                result = "connect_timeout"
                break
            end
        end
        api_exec("uuid_audio_stream " .. uuid .. " stop")
        if not session_ready() then return "stop", result end
        return nil, result
    end

    local VERBS = {
        Say = execute_say, Play = execute_play, Pause = execute_pause, Gather = execute_gather,
        Dial = execute_dial, Hangup = execute_hangup, Redirect = execute_redirect,
        Reject = execute_reject, Record = execute_record, Stream = execute_stream,
        Connect = execute_connect, Conference = execute_conference, Enqueue = execute_enqueue,
        Leave = function() return "stop", "ok" end,
    }

    execute_verbs = function(verbs)
        for _, verb in ipairs(verbs) do
            if not session_ready() then return end
            C.verb_index = C.verb_index + 1
            if C.verb_index > MAX_VERBS_PER_CALL then
                refuse("limit", "too_many_instructions",
                    "more than " .. MAX_VERBS_PER_CALL .. " instructions in one call", "NORMAL_TEMPORARY_FAILURE")
                return
            end
            local index = C.verb_index
            local handler = VERBS[verb.verb]
            emit("verb", { index = index, name = tostring(verb.verb):sub(1, 32), attrs = event_attrs(verb.attrs) })
            local flow, result
            if handler then
                local ok, a, b = pcall(handler, verb)
                if ok then
                    flow, result = a, b
                else
                    log("ERR", string.format("instruction %s failed: %s", tostring(verb.verb), tostring(a)))
                    result = "error"
                end
            else
                result = "unknown_instruction"
            end
            emit("verb.done", { index = index, result = tostring(result or "ok") })
            if flow == "stop" then return end
        end
    end

    -- ----------------------------------------
    -- Entry
    -- ----------------------------------------

    local function remember()
        set_var("product_type", "api")
        set_var("customer_id", string.format("%d", C.customer_id))
        set_var("pv_customer_id", string.format("%d", C.customer_id))
        set_var("pv_call_sid", C.call_sid)
        set_var("pv_account_sid", C.account_sid or "")
        set_var("pv_direction", C.direction)
        set_var("pv_from", C.from or "")
        set_var("pv_to", C.to or "")
        set_var("pv_number_did", C.number_did or "")
        set_var("pv_mode", C.mode)
        set_var("pv_started_ms", string.format("%d", now_ms()))
        -- Keys never end a <Say> or <Play>; <Gather> and <Record> opt in.
        pcall(function() session:execute("set", "playback_terminators=none") end)
    end

    -- The Call-ID of the leg, reduced to a plain token for sip_h_X-CID.
    local function correlation_id()
        local id = get_var("sip_call_id") or uuid
        id = id:gsub("[^%w%-%._@]", "")
        return id ~= "" and id or "unknown"
    end

    local function load_inbound(number)
        C.direction = "inbound"
        C.customer_id = number.customer_id
        C.account_sid = number.account_sid
        C.number_did = number.did
        C.voice_url, C.voice_method, C.fallback_url = number.voice_url, number.voice_method, number.fallback_url
        C.intl_enabled = number.international_enabled == true
        C.max_concurrent = number.max_concurrent_calls
    end

    local function load_rest(call)
        C.direction = "outbound-api"
        C.customer_id = call.customer_id
        C.account_sid = call.account_sid
        C.number_did = call.from_number
        C.voice_url, C.voice_method, C.fallback_url = call.voice_url, call.voice_method, call.fallback_url
        C.intl_enabled = call.international_enabled == true
        C.max_concurrent = call.max_concurrent_calls
    end

    local function same_number(a, b)
        local function norm(v)
            local d = tostring(v or ""):match("^%+?(%d+)") or ""
            return outbound_policy.to_nanp(d) or d
        end
        local x, y = norm(a), norm(b)
        return x ~= "" and x == y
    end

    local function enter_inbound()
        local number = entry.number
        C.call_sid = pv_event.call_sid(uuid)
        if type(number) ~= "table" or not outbound_policy.valid_customer_id(number.customer_id) or not C.call_sid then
            log("ERR", "inbound entry without a usable number row")
            end_now("NORMAL_TEMPORARY_FAILURE")
            return false
        end
        load_inbound(number)
        C.from = caller_number(entry.from)
        C.to = entry.to or number.did
        remember()
        emit("call.initiated", {
            direction = "inbound", from = C.from, to = C.to, number_did = C.number_did,
            voice_url = pv_event.safe_url(C.voice_url), node = NODE,
        })
        if number.enabled ~= true then
            refuse("destination", "number_disabled", "this number is disabled", "CALL_REJECTED")
            return false
        end
        if number.customer_active ~= true then
            refuse("destination", "account_not_active", "the account is not active", "CALL_REJECTED")
            return false
        end
        local ok, seconds, answered = pcall(db.pv_max_inbound_seconds, C.customer_id)
        if not ok or not answered or not seconds then
            refuse("limit", "limits_unavailable", "the balance could not be read", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        if seconds < 1 then
            refuse("balance", "insufficient_balance", "the balance does not cover an inbound call", "CALL_REJECTED")
            return false
        end
        if not take_slot() then return false end
        if type(C.voice_url) ~= "string" or C.voice_url == "" then
            refuse("url", "no_voice_url", "the number has no voice URL", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        -- Per-leg media settings and the duration limit take effect when the
        -- leg is answered, whoever answers it (an instruction or a bridge).
        set_var("rtp_timer_name", RTP_TIMER)
        set_var("jitterbuffer_msec", JITTER_BUFFER)
        set_var("execute_on_answer_1", string.format("sched_hangup +%d ALLOTTED_TIMEOUT",
            math.min(seconds, MAX_CALL_SECONDS)))
        set_var("execute_on_answer_2", "lua pv_leg.lua answered")
        pcall(function() session:execute("ring_ready") end)
        return true
    end

    local function enter_rest()
        local call = entry.call
        C.call_sid = pv_event.call_sid(uuid)
        if type(call) ~= "table" or not outbound_policy.valid_customer_id(call.customer_id) or not C.call_sid then
            log("ERR", "API-placed leg without a usable pv_fs_call row")
            end_now("CALL_REJECTED")
            return false
        end
        load_rest(call)
        C.from, C.to = call.from_number, call.to_number
        remember()
        set_var("pv_answered_ms", string.format("%d", now_ms()))

        if get_var("pv_origin") ~= "rest" or call.call_sid ~= C.call_sid
            or get_var("pv_call_sid") ~= call.call_sid
            or tonumber(entry.claimed_customer_id) ~= C.customer_id then
            refuse("destination", "call_mismatch", "the leg does not match the call the API placed", "CALL_REJECTED")
            return false
        end
        if call.customer_active ~= true then
            refuse("destination", "account_not_active", "the account is not active", "CALL_REJECTED")
            return false
        end
        local digits = sanitize.digits(call.to_number or "")
        local dest = digits and outbound_policy.check_destination(digits, {
            intl_enabled = C.intl_enabled, allow_non_nanp = true,
        }) or { ok = false, reason = "not_a_number" }
        if not dest.ok then
            if dest.reason == "emergency_number" then
                refuse("destination", "emergency_not_supported",
                    "emergency and service numbers cannot be called", "CALL_REJECTED")
            else
                refuse("destination", "destination_not_allowed", dest.reason, "CALL_REJECTED")
            end
            return false
        end
        if not same_number(entry.dialed, dest.dial) or not same_number(entry.presented, call.from_number) then
            refuse("destination", "call_mismatch",
                "the leg's numbers are not those of the call the API placed", "CALL_REJECTED")
            return false
        end
        local seconds = call.max_duration_seconds
        if not seconds or seconds < 1 then
            refuse("balance", "insufficient_balance", "the call has no time allowance", "CALL_REJECTED")
            return false
        end
        local scheduled = api_exec(string.format("sched_hangup +%d %s ALLOTTED_TIMEOUT",
            math.min(math.floor(seconds), MAX_CALL_SECONDS), uuid))
        if not scheduled:match("^%+OK") then
            refuse("limit", "limits_unavailable", "the duration limit could not be set", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        if not take_slot() then return false end
        if type(C.voice_url) ~= "string" or C.voice_url == "" then
            refuse("url", "no_voice_url", "the call has no voice URL", "NORMAL_TEMPORARY_FAILURE")
            return false
        end
        return true
    end

    -- A live command (contract K4): the channel was transferred to pv_control.
    -- Returns the document request to run, or nil after ending the call.
    local function enter_command()
        C.call_sid = get_var("pv_call_sid")
        C.customer_id = outbound_policy.valid_customer_id(get_var("pv_customer_id") or "")
        C.mode = get_var("pv_mode")
        if not C.customer_id or not C.call_sid or C.call_sid ~= pv_event.call_sid(uuid)
            or (C.mode ~= "inbound" and C.mode ~= "rest") then
            log("ERR", "pv_control entered by a channel that is not a Programmable Voice call")
            C.call_sid = nil
            end_now("CALL_REJECTED")
            return nil
        end
        C.direction = get_var("pv_direction")
        C.account_sid = get_var("pv_account_sid")
        C.from, C.to, C.number_did = get_var("pv_from"), get_var("pv_to"), get_var("pv_number_did")
        -- Limits and the fallback URL are read again; an unreadable row leaves
        -- the limits closed (no international, no further <Dial> legs).
        if C.mode == "inbound" then
            local ok, number, answered = pcall(db.lookup_pv_number, C.number_did)
            if ok and answered and type(number) == "table" and number.customer_id == C.customer_id then
                C.fallback_url = number.fallback_url
                C.intl_enabled = number.international_enabled == true
                C.max_concurrent = number.max_concurrent_calls
            end
        else
            local ok, call, answered = pcall(db.lookup_pv_call, uuid)
            if ok and answered and type(call) == "table" and call.customer_id == C.customer_id then
                C.fallback_url = call.fallback_url
                C.intl_enabled = call.international_enabled == true
                C.max_concurrent = call.max_concurrent_calls
            end
        end

        local ok, command, answered = pcall(db.pv_take_command, uuid)
        if not ok or not answered or type(command) ~= "table" then
            log("ERR", "no command to run for this call; ending it")
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
            return nil
        end
        local args = json.decode(command.args or "")
        if command.command ~= "redirect" or type(args) ~= "table" or type(args.url) ~= "string" then
            log("ERR", "unknown command " .. tostring(command.command) .. "; ending the call")
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
            return nil
        end
        return { purpose = "redirect", url = args.url, method = http_method(args.method) }
    end

    C.correlation_id = correlation_id()
    local first
    if C.mode == "inbound" then
        if enter_inbound() then
            first = { purpose = "voice", url = C.voice_url, method = http_method(C.voice_method) }
        end
    elseif C.mode == "rest" then
        if enter_rest() then
            first = { purpose = "voice", url = C.voice_url, method = http_method(C.voice_method) }
        end
    elseif C.mode == "reenter" then
        first = enter_command()
    else
        log("ERR", "unknown entry mode")
        end_now("NORMAL_TEMPORARY_FAILURE")
        return
    end
    if not C.customer_id or not C.call_sid then return end

    if first then
        local ok, err = pcall(function()
            local verbs, from_url = fetch_document(first.purpose, first.url, first.method)
            if verbs then
                set_document(from_url)
                execute_verbs(verbs)
            elseif not hung_up() and not taken_over() then
                log("ERR", "no instructions could be fetched; ending the call")
                end_call("NORMAL_TEMPORARY_FAILURE", "error")
            end
        end)
        if not ok then
            log("ERR", "engine error: " .. tostring(err))
            end_call("NORMAL_TEMPORARY_FAILURE", "error")
        end
    end
    complete()
end

return run
