# Lua unit / characterization tests (Phase 0)

Headless tests for the FreeSWITCH `mod_lua` routing scripts. They load the
**real** production scripts (`docker/freeswitch/scripts/*.lua`) inside a mocked
`freeswitch` / `session` / DB sandbox and assert their exact behavior — a
regression baseline of CURRENT behavior before later phases change anything.

## Layout

```
tests/lua/
  mocks/
    freeswitch_mock.lua   -- mocks the `freeswitch` global (consoleLog, API,
                             get/setGlobalVariable)
    session_mock.lua      -- mocks the `session` object (getVariable, setVariable,
                             execute, bridge/export capture, hangup, ready, ...)
    db_mock.lua           -- mocks lib/db_client.lua (+ redis_client/redis_cps)
  helpers.lua             -- sandbox loader: runs the real scripts headless;
                             extract() returns real local helpers byte-for-byte
  spec/
    normalization_spec.lua    -- E.164 normalize_did / to_10digit / normalize_destination
    inbound_router_spec.lua   -- RCF dial strings, CID/Diversion/RPID headers,
                                 session-timer exports, 4-attempt failover ORDER
    trunk_outbound_spec.lua   -- trunk dial string, X-Carrier failover, CID, timers
    sanitize_spec.lua         -- lib/sanitize: the customer-text sanitizer (contract C4)
    internal_url_spec.lua     -- lib/internal_url: the internal-URL rule (contract C3)
    outbound_policy_spec.lua  -- lib/outbound_policy: destination policy, caller-ID rule
                                 (contract C1), default_outbound decision helper, meeting-room
                                 join decision; plus default_outbound.lua end to end
    remediation_spec.lua      -- script-level: ucaas.lua (no proxy_media,
                                 ring-plan targets), lookup_user_did.lua, conference_join.lua,
                                 emergency.lua (SANDBOX_BLOCK_911), A-leg session timer
    pv_sign_spec.lua          -- lib/pv_sign against tests/fixtures/pv_signature_vectors.json (K5)
    pv_net_spec.lua           -- lib/pv_net: URL rule, resolve-and-pin, the curl configuration
    pv_lib_spec.lua           -- lib/json encode, lib/pv_event, lib/pv_rec (queue, claim, expiry)
    pv_engine_spec.lua        -- handlers/api_voice.lua through inbound_router.lua /
                                 outbound_api.lua / pv_reenter.lua (contract K9 items 1-15)
  pv_harness.lua          -- drives the Programmable Voice engine: scripted curl / getent /
                             stat answers, in-memory files, decoded pv::event list
  busted_shim.lua         -- minimal busted API so specs run under plain `lua`
  run.lua                 -- standalone runner (used when busted isn't installed)
  .busted                 -- config for real busted
```

## Running

Preferred (real busted):

```
luarocks install busted   # once
make test-lua             # or: busted tests/lua/spec
```

Fallback (no busted; uses the bundled shim + plain `lua` 5.3/5.4):

```
make test-lua             # auto-detects: falls back to `lua tests/lua/run.lua`
```

Both run the identical spec files. The specs use only the assertion surface the
shim implements (`assert.are.equal`, `assert.are.same`, `assert.is_true/false`,
`assert.matches`, ...); if you add a spec needing more of luassert, install busted.

## How the harness loads real code

`helpers.run_script(path, opts)` builds a sandbox `_ENV` (inheriting stdlib),
injects the `freeswitch` and `session` mocks, a controlled `os.getenv`, and a
`loadfile` override so the scripts' `load_module("db_client")` returns the mock.
`require("socket")` is forced to fail so the SBC TCP pre-check fails open
deterministically (all bridge attempts run). The script executes top-to-bottom;
tests then assert on the recorder (`rec.bridges`, `rec.set_map`, `rec.exports`,
`rec.hangups`).

`opts.globals` adds or replaces globals for one run and `opts.os` replaces
individual `os` functions. `pv_harness.lua` uses both to give the Programmable
Voice engine an `io` and `os.remove` / `os.rename` over in-memory files, so its
`curl` and `getent` calls are answered by the spec (no network, no file system).

A new spec file must be added to the list in `run.lua` (the fallback runner
does not glob).

`helpers.extract(path, marker, names, opts)` loads the script **truncated** just
before the routing logic and returns the named local functions — byte-for-byte
the shipped `normalize_did` / `to_10digit` / `normalize_destination`, so the
normalization table tests exercise the actual code, not a copy.
