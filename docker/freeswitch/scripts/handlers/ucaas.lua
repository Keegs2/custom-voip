-- handlers/ucaas.lua — UCaaS extension inbound handler (unified)
--
-- An inbound DID that resolves (only) to a UCaaS extension
-- (extensions.assigned_did) is handled here. Two modes:
--
--   1. NO ring plan (extensions.ring_plan is NULL)  -> LEGACY single bridge to
--      the extension's softphone (verto.rtc/<ext>@<domain>), and on bridge
--      failure/no-answer a self-contained voicemail recording flow. This path is
--      byte-for-byte behavior-preserving and pinned by tests/lua/spec/
--      ucaas_inbound_spec.lua. A SUCCESSFULLY answered call does NOT record
--      voicemail (originate_disposition is the authoritative bridge result;
--      bridge_result is NOT a real channel var).
--
--   2. RING PLAN present (extensions.ring_plan JSONB, parsed by
--      db_client.lookup_extension_did into routing.ring_plan) -> FIND-ME /
--      FOLLOW-ME multi-leg ring:
--        { strategy = "sequential"|"parallel",
--          ring_timeout = <int s>,                  -- per-leg (seq) / overall (par)
--          legs = { { to=<E.164 or ext>, timeout?=<int> }, ... },
--          fallback = { type="voicemail"|"forward"|"hangup", to?=<E.164> } }
--      On all legs failing/no-answer the fallback runs. The backend owns the
--      ring_plan column; this handler only READS it.
--
-- ctx fields consumed:
--   session, get_var, set_var, hangup
--   uuid, normalized_did, customer_id, routing (extension, display_name, ring_plan)
--   original_caller_number, original_caller_name
--   get_domain, to_10digit, normalize_did
--   external_sip_ip, sbc_proxy_ip
--   dialstring, caller_id, session_timer        (shared lib modules)
--   sanitize, outbound_policy                   (contract C4: ring-plan leg targets)
--   db                                          (international-calling flag)
--
-- `freeswitch` is the mod_lua global.

-- POSIX shell single-quote escape: wrap in '...' and turn each ' into '\''.
-- Same helper used by lib/vm_notify.lua / lib/rec_notify.lua. Defense-in-depth
-- for the one os.execute() shell-out below (the vm_dir components are already
-- int customer_id / digit-validated extension, but never hand un-quoted
-- interpolation to a shell).
local function shq(s)
    return "'" .. tostring(s or ""):gsub("'", "'\\''") .. "'"
end

return function(ctx)
    local session = ctx.session
    local get_var = ctx.get_var
    local set_var = ctx.set_var
    local hangup = ctx.hangup
    local uuid = ctx.uuid
    local normalized_did = ctx.normalized_did
    local customer_id = ctx.customer_id
    local routing = ctx.routing
    local original_caller_number = ctx.original_caller_number
    local original_caller_name = ctx.original_caller_name
    -- Shared multi-leg ring / failover primitives (bridged_ok, sequential,
    -- parallel) — same runners the trunk multi-endpoint path uses.
    local multileg = ctx.multileg

    -- UCaaS Extension DID - Route inbound call to user's extension
    local ext = routing.extension
    local display = routing.display_name or ("Extension " .. ext)
    local ring_plan = routing.ring_plan

    -- Multi-tenant: build customer-specific domain from customer_id.
    -- Extensions register under customer_{id}.voiceplatform.local (e.g.,
    -- 100@customer_13.voiceplatform.local). The global domain (voiceplatform.local)
    -- will NOT resolve the user because mod_xml_curl scopes lookups by the
    -- customer domain extracted from the SIP request.
    local base_domain = ctx.get_domain()
    local customer_domain = string.format("customer_%s.%s", tostring(customer_id), base_domain)

    -- Real SIP Call-ID for Homer A/B-leg correlation on carrier (PSTN) legs
    -- (mirrors handlers/rcf.lua). Falls back to the FS session uuid.
    local sip_call_id = session:getVariable("sip_call_id") or uuid
    -- The Call-ID is supplied by the far end and is placed inside a dial string
    -- (sip_h_X-CID=...). Keep it only as a plain token: a value carrying a dial-string
    -- metacharacter is reduced to its safe characters (Homer correlation for that
    -- one call is lost; the call is not).
    if sip_call_id:find("[%s,%$%{%}`|%[%]]") then
        sip_call_id = (sip_call_id:gsub("[^%w%-%._@]", ""))
        if sip_call_id == "" then sip_call_id = "unknown" end
    end

    freeswitch.consoleLog("INFO", string.format(
        "[%s] UCaaS inbound: DID %s -> ext %s (%s) @ %s%s\n",
        uuid, normalized_did, ext, display, customer_domain,
        ring_plan and " [ring_plan present]" or ""
    ))

    -- Common A-leg setup shared by BOTH paths (ring tone, teardown, caller ID).
    -- MEDIA: default media mode on every path here — proxy_media is never set.
    -- The A-leg is a carrier leg (plain RTP, G.711) and the B-leg is usually a
    -- WebRTC softphone (DTLS-SRTP, Opus): FreeSWITCH has to terminate SRTP and
    -- transcode, which proxy_media (packet pass-through) cannot do. Default
    -- media is also what lets the no-answer fallback answer the A-leg and
    -- record a voicemail on it as an ordinary media channel.
    set_var("ringback", "%(2000,4000,440,480)")
    set_var("transfer_ringback", "%(2000,4000,440,480)")
    set_var("hangup_after_bridge", "true")
    set_var("continue_on_fail", "true")

    -- Preserve original caller ID for the called party to see. For PSTN legs the
    -- carrier From is overridden to the UCaaS DID by setup_pstn_caller_id()
    -- below, but the *presented* identity (effective_caller_id) stays the real
    -- caller (find-me passes the caller's CID through).
    set_var("effective_caller_id_number", original_caller_number)
    set_var("effective_caller_id_name", original_caller_name)

    -- Mark as lua-routed so the dialplan fallback doesn't return 404
    set_var("lua_routed", "true")

    -- Authoritative bridge-result check (CLAUDE.md): a leg connected iff
    -- originate_disposition == "SUCCESS". bridge_result is NOT a real channel
    -- variable (reading it always returns "") — using it would wrongly drop an
    -- ANSWERED call into voicemail. Delegates to the shared lib/multileg primitive.
    local function bridged_ok()
        return multileg.bridged_ok(get_var)
    end

    -- ========================================================================
    -- Voicemail recorder (factored verbatim from the legacy inline flow so its
    -- effects are byte-for-byte identical). Used by the legacy no-answer path
    -- AND by the ring-plan fallback type "voicemail".
    -- ========================================================================
    -- Voicemail recorder. Delegates to the shared lib/vm_record (the tones/beep/
    -- record flow is byte-for-byte the prior inline copy).
    --
    -- ATTACHED-MODEL GATE (task §5): if a mailbox is bound to this extension's
    -- DID (voicemail_box_bindings binding_type='attached', attach_product=
    -- 'ucaas'), record to tmpfs and upload it ENCRYPTED (the API encrypts on
    -- write). When NO mailbox is bound the behavior is BYTE-FOR-BYTE the legacy
    -- spool deposit (same /var/lib/freeswitch/voicemail/<domain>/<ext> path so
    -- *97 retrieval works, same record args, same notify meta incl. duration_ms,
    -- NO shred). The attached lookup runs ONLY on this no-answer fallback.
    local function record_voicemail()
        local last_bridge_hangup = get_var("last_bridge_hangup_cause", "")
        freeswitch.consoleLog("INFO", string.format(
            "[%s] UCaaS bridge failed (cause=%s), recording voicemail for ext %s@%s\n",
            uuid, last_bridge_hangup, ext, customer_domain
        ))

        local vmr = ctx.vm_record
        if not vmr or not vmr.record then
            freeswitch.consoleLog("ERR",
                "[" .. uuid .. "] vm_record unavailable — skipping voicemail\n")
            return
        end

        local mailbox = nil
        if ctx.db and ctx.db.lookup_attached_mailbox then
            local okq, m = pcall(ctx.db.lookup_attached_mailbox, "ucaas", normalized_did)
            if okq and type(m) == "table" and m.mailbox_id then mailbox = m end
        end

        if mailbox then
            -- ENCRYPTED deposit (attached mailbox) — tmpfs + shred.
            vmr.record({
                session = session, uuid = uuid, get_var = ctx.get_var,
                storage = "tmpfs",
                log_prefix = "[" .. uuid .. "] [ucaas-vm] ",
                notify_duration = true,
                notify = {
                    to_did         = normalized_did,
                    mailbox_id     = mailbox.mailbox_id,
                    attach_product = "ucaas",
                    attach_ref     = normalized_did,
                    customer_id    = customer_id,
                    caller_id      = original_caller_number,
                    caller_name    = original_caller_name,
                    source_model   = "ucaas",
                },
            })
        else
            -- LEGACY spool deposit (no mailbox bound) — byte-for-byte unchanged.
            -- Record to mod_voicemail's storage dir so *97 retrieval works:
            -- /var/lib/freeswitch/voicemail/<domain>/<ext>/msg_<uuid>.wav.
            vmr.record({
                session = session, uuid = uuid, get_var = ctx.get_var,
                storage = "spool",
                vm_dir = string.format("/var/lib/freeswitch/voicemail/%s/%s",
                    customer_domain, ext),
                log_prefix = "[" .. uuid .. "] [ucaas-vm] ",
                notify_duration = true,
                notify = {
                    extension   = ext,
                    customer_id = customer_id,
                    caller_id   = original_caller_number,
                    caller_name = original_caller_name,
                },
            })
        end
    end

    -- ========================================================================
    -- PATH 1 — LEGACY single-extension bridge (no ring plan).  UNCHANGED.
    -- ========================================================================
    if type(ring_plan) ~= "table"
        or type(ring_plan.legs) ~= "table"
        or #ring_plan.legs == 0 then

        -- (No proxy_media: see the MEDIA note above.)
        -- The extension number comes from the extensions table; it is still
        -- checked to be digits before it becomes part of a dial string.
        if not tostring(ext):match("^%d+$") then
            freeswitch.consoleLog("ERR", string.format(
                "[%s] UCaaS extension value is not numeric — refusing to bridge\n", uuid))
            hangup("NORMAL_TEMPORARY_FAILURE")
            return
        end

        -- A softphone is a mod_verto endpoint: "verto.rtc/<ext>@<domain>" finds
        -- it by its authenticated login (no directory dial-string is involved).
        -- There is no "user/" leg: this stack has no SIP-registered extensions
        -- (FreeSWITCH accepts SIP from the SBC only), and the directory the API
        -- serves carries no dial-string for one.
        local dial_string = string.format(
            "{ignore_early_media=false,call_timeout=30}verto.rtc/%s@%s",
            ext, customer_domain
        )

        freeswitch.consoleLog("INFO", string.format(
            "[%s] UCaaS Bridge: %s -> verto.rtc/%s@%s\n",
            uuid, normalized_did, ext, customer_domain
        ))

        pcall(function()
            session:execute("bridge", dial_string)
        end)

        if not bridged_ok() then
            -- Extension unavailable (not registered, busy, rejected, etc.)
            record_voicemail()
        end
        return
    end

    -- ========================================================================
    -- PATH 2 — FIND-ME / FOLLOW-ME ring plan.
    -- ========================================================================
    local sanitize = ctx.sanitize
    local policy = ctx.outbound_policy
    local function bounded(v, default)
        if sanitize then return sanitize.bounded_int(v, 1, 600, default) end
        local n = tonumber(v)
        if not n then return default end
        n = math.floor(n)
        if n < 1 then return 1 end
        if n > 600 then return 600 end
        return n
    end

    local strategy = ring_plan.strategy
    if strategy ~= "parallel" then strategy = "sequential" end   -- default sequential
    local plan_timeout = bounded(ring_plan.ring_timeout, 30)
    local legs = ring_plan.legs
    local fb = (type(ring_plan.fallback) == "table") and ring_plan.fallback or {}
    local fb_type = fb.type or "voicemail"

    -- The customer's international-calling flag, read once and only when a
    -- PSTN leg needs it. Unreadable -> false (fail closed).
    local intl_cached = nil
    local function intl_enabled()
        if intl_cached ~= nil then return intl_cached end
        intl_cached = false
        if ctx.db and ctx.db.get_customer_fraud_policy then
            local ok, p = pcall(ctx.db.get_customer_fraud_policy, customer_id)
            if ok and type(p) == "table" and p.intl_enabled == true then intl_cached = true end
        end
        return intl_cached
    end

    -- Classify + validate a leg target (contract C4). A ring plan is customer
    -- data, so a target is never copied into a dial string as written:
    --   * 1-6 digits, nothing else           -> ("extension", <ext>)
    --   * a phone number, nothing else, that passes the destination policy
    --     (NANP, not premium rate, US/Canada unless the customer has
    --     international calling; non-NANP only with that flag)
    --                                         -> ("pstn", <digits to dial>)
    --   * anything else                       -> nil, reason  (the leg is skipped)
    local function classify_leg(to)
        if not (sanitize and policy) then return nil, "policy_unavailable" end
        if to == nil or to == "" then return nil, "empty" end
        local ext = sanitize.extension(to)
        if ext then return "extension", ext end
        local digits, why = sanitize.digits(to)
        if not digits then return nil, why end
        local dest = policy.check_destination(digits, {
            intl_enabled = intl_enabled(), allow_non_nanp = true,
        })
        if not dest.ok then return nil, dest.reason end
        return "pstn", dest.dial
    end

    -- Extension leg dial string (single sequential bridge): the softphone's
    -- mod_verto endpoint, as on the legacy path. call_timeout caps this leg's
    -- total ring time so a no-answer advances to the next leg.
    local function ext_dialstring(ext_no, leg_timeout)
        return string.format(
            "{ignore_early_media=false,call_timeout=%d}verto.rtc/%s@%s",
            leg_timeout, ext_no, customer_domain
        )
    end

    -- PSTN/carrier leg dial string (single sequential bridge) via the SBC proxy,
    -- using lib/dialstring + lib/session_timer exactly like handlers/rcf.lua.
    -- IMPORTANT: we use call_timeout (NOT progress_timeout) here. For find-me we
    -- WANT to bound total time-to-answer per leg and then advance — i.e. ring
    -- the cell for N seconds, then move on. (The RCF carrier loop deliberately
    -- avoids originate/call_timeout because there a still-ringing forwarded call
    -- must not be cancelled; find-me is the opposite requirement.)
    local function pstn_dialstring(dial_digits, leg_timeout)
        local inner = string.format(
            "ignore_early_media=false,call_timeout=%d,sip_h_X-Carrier=primary,sip_h_X-CID=%s,%s",
            leg_timeout, sip_call_id, ctx.session_timer.BRIDGE_OPTS
        )
        return ctx.dialstring.bridge(inner, dial_digits, ctx.sbc_proxy_ip)
    end

    -- build_leg(to, timeout) -> dial_string, kind | nil, reason
    local function build_leg(to, leg_timeout)
        local kind, value = classify_leg(to)
        if kind == "extension" then
            return ext_dialstring(value, leg_timeout), kind
        elseif kind == "pstn" then
            return pstn_dialstring(value, leg_timeout), kind
        end
        return nil, value
    end

    -- One-time carrier caller-ID/identity setup for PSTN legs, mirroring the
    -- handlers/rcf.lua pass_caller_id=true policy. From/auth = the UCaaS DID
    -- (10-digit, Bandwidth requires); presented identity = the original caller.
    local function setup_pstn_caller_id()
        local outbound_did = ctx.to_10digit(normalized_did)
        local e164_original = ctx.normalize_did(original_caller_number)
        -- SIP From / carrier termination auth = the forwarding (UCaaS) DID.
        session:setVariable("outbound_caller_id_number", outbound_did)
        session:setVariable("outbound_caller_id_name", outbound_did)
        -- Diversion: call was forwarded from the UCaaS DID.
        session:setVariable("sip_h_Diversion",
            ctx.caller_id.diversion(outbound_did, ctx.external_sip_ip))
        -- X-Original-CID -> Kamailio builds P-Asserted-Identity (E.164 caller).
        session:setVariable("sip_h_X-Original-CID", e164_original)
        -- Remote-Party-ID: backup CID for carriers without PAI support.
        session:setVariable("sip_h_Remote-Party-ID",
            ctx.caller_id.remote_party_id(e164_original, ctx.external_sip_ip))
        -- Export From auth to the B-legs + RFC 4028 session timers.
        pcall(function() session:execute("export", "origination_caller_id_number=" .. outbound_did) end)
        pcall(function() session:execute("export", "origination_caller_id_name=" .. outbound_did) end)
        ctx.session_timer.export(session)
    end

    -- SEQUENTIAL: ring each leg in order, each for up to its own timeout (or the
    -- plan ring_timeout), advancing on no-answer/busy/decline. One bridge per
    -- leg so the per-leg call_timeout is honored exactly; continue_on_fail=true
    -- returns control here after a failed leg, hangup_after_bridge=true tears the
    -- call down cleanly once a leg answers. The loop itself is the shared
    -- lib/multileg.sequential runner — the per-leg dial-string/log stays here.
    local function ring_sequential()
        multileg.sequential(session, get_var, legs, function(leg, idx)
            local to = leg and leg.to
            if to == nil or to == "" then return nil end   -- skip empty leg
            local leg_timeout = bounded(leg.timeout, plan_timeout)
            local ds, kind = build_leg(to, leg_timeout)
            if not ds then
                freeswitch.consoleLog("WARNING", string.format(
                    "[%s] FMFM sequential leg %d/%d refused (%s) — skipping\n",
                    uuid, idx, #legs, tostring(kind)))
                return nil
            end
            freeswitch.consoleLog("INFO", string.format(
                "[%s] FMFM sequential leg %d/%d (timeout=%ds, %s)\n",
                uuid, idx, #legs, leg_timeout, kind
            ))
            return ds
        end)
    end

    -- PARALLEL: ring all legs simultaneously up to the overall ring_timeout via
    -- a single comma-separated dial string. An extension contributes one
    -- verto.rtc channel; the dial string never mixes "," and "|" (that mixing
    -- has ambiguous grouping in FreeSWITCH). A PSTN leg contributes one
    -- carrier channel with its X-Carrier/X-CID/session-timer vars in a per-leg
    -- [..] block. Optional per-leg timeout becomes a per-channel [leg_timeout=N].
    -- Every target is validated by classify_leg first; a refused leg is dropped
    -- from the simring.
    local function ring_parallel()
        local endpoints = {}
        for idx, leg in ipairs(legs) do
            local to = leg and leg.to
            if to ~= nil and to ~= "" then
                local lt = (leg.timeout ~= nil) and bounded(leg.timeout, plan_timeout) or nil
                local kind, value = classify_leg(to)
                if kind == "extension" then
                    local pfx = lt and string.format("[leg_timeout=%d]", lt) or ""
                    endpoints[#endpoints + 1] = pfx .. string.format("verto.rtc/%s@%s", value, customer_domain)
                elseif kind == "pstn" then
                    local lv = {}
                    if lt then lv[#lv + 1] = string.format("leg_timeout=%d", lt) end
                    lv[#lv + 1] = "sip_h_X-Carrier=primary"
                    lv[#lv + 1] = "sip_h_X-CID=" .. sip_call_id
                    lv[#lv + 1] = ctx.session_timer.BRIDGE_OPTS
                    endpoints[#endpoints + 1] = "[" .. table.concat(lv, ",") .. "]" ..
                        string.format("sofia/external/%s@%s:5060", value, ctx.sbc_proxy_ip)
                else
                    freeswitch.consoleLog("WARNING", string.format(
                        "[%s] FMFM parallel leg %d/%d refused (%s) — dropped\n",
                        uuid, idx, #legs, tostring(value)))
                end
            end
        end
        if #endpoints == 0 then return end
        freeswitch.consoleLog("INFO", string.format(
            "[%s] FMFM parallel ringing %d endpoint(s), overall timeout=%ds\n",
            uuid, #endpoints, plan_timeout
        ))
        -- Shared lib/multileg.parallel runner: one comma-joined simring bridge.
        local prefix = string.format("{ignore_early_media=false,call_timeout=%d}", plan_timeout)
        multileg.parallel(session, get_var, prefix, endpoints)
    end

    -- FALLBACK once all legs fail / no-answer.
    local function execute_fallback()
        if fb_type == "hangup" then
            freeswitch.consoleLog("INFO", string.format(
                "[%s] FMFM all legs failed -> fallback=hangup\n", uuid))
            hangup("NO_ANSWER",
                "[" .. uuid .. "] FMFM ring plan exhausted, fallback=hangup")
            return
        elseif fb_type == "forward" then
            local to = fb.to
            if to ~= nil and to ~= "" then
                local t = bounded(fb.timeout, plan_timeout)
                local ds, kind = build_leg(to, t)
                if not ds then
                    -- A forward target that is not a valid extension / allowed
                    -- number is not dialed; the caller still gets voicemail.
                    freeswitch.consoleLog("WARNING", string.format(
                        "[%s] FMFM fallback=forward target refused (%s) -> recording voicemail\n",
                        uuid, tostring(kind)))
                    record_voicemail()
                    return
                end
                freeswitch.consoleLog("INFO", string.format(
                    "[%s] FMFM all legs failed -> fallback=forward (%s, timeout=%ds)\n",
                    uuid, kind, t))
                -- If the forward target is PSTN and no earlier leg already set
                -- up carrier CID, do it now (idempotent — safe to call again).
                if kind == "pstn" then setup_pstn_caller_id() end
                pcall(function() session:execute("bridge", ds) end)
                if bridged_ok() then return end
                freeswitch.consoleLog("WARNING", string.format(
                    "[%s] FMFM forward fallback also failed (disposition=%s)\n",
                    uuid, get_var("originate_disposition", "")))
                hangup("NORMAL_TEMPORARY_FAILURE",
                    "[" .. uuid .. "] FMFM forward fallback failed, returning 503")
                return
            end
            -- forward configured with no target -> degrade to voicemail.
            freeswitch.consoleLog("WARNING", string.format(
                "[%s] FMFM fallback=forward but no target -> recording voicemail\n", uuid))
            record_voicemail()
            return
        end
        -- "voicemail" (and any unknown type) -> record a message (legacy UX).
        freeswitch.consoleLog("INFO", string.format(
            "[%s] FMFM all legs failed -> fallback=voicemail\n", uuid))
        record_voicemail()
    end

    -- Pre-arm carrier caller-ID once if any leg (or a PSTN forward fallback)
    -- terminates to the carrier. Harmless for all-extension plans (skipped).
    local needs_pstn = false
    for _, leg in ipairs(legs) do
        if leg and leg.to ~= nil and leg.to ~= "" and classify_leg(leg.to) == "pstn" then
            needs_pstn = true
            break
        end
    end
    if not needs_pstn and fb_type == "forward" and fb.to ~= nil and fb.to ~= ""
        and classify_leg(fb.to) == "pstn" then
        needs_pstn = true
    end
    if needs_pstn then setup_pstn_caller_id() end

    freeswitch.consoleLog("INFO", string.format(
        "[%s] FMFM ring plan: strategy=%s legs=%d ring_timeout=%ds fallback=%s\n",
        uuid, strategy, #legs, plan_timeout, fb_type
    ))

    if strategy == "parallel" then
        ring_parallel()
    else
        ring_sequential()
    end

    -- A leg answered: hangup_after_bridge already tore the call down. Done.
    if bridged_ok() then return end

    -- No leg answered -> run the configured fallback.
    execute_fallback()
end
