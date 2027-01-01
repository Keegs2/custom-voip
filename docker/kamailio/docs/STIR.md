# Kamailio STIR/SHAKEN reference (§8.13, §8.14)

How the SBC handles the SIP `Identity` header: what it removes, what it signs, and how it tells FreeSWITCH what really went on the wire.

These are sections §8.13 and §8.14 of `docker/kamailio/CLAUDE.md`. Code comments and other guides cite them by those numbers. Do not renumber.

## Start here

**What it covers**

- §8.13: who owns the `Identity` header, which PASSporT each kind of call gets, and how telephone numbers are canonicalised.
- §8.14: the `X-Stir-Outcome` reply header that reports the composed Identity set back to FreeSWITCH for the CDR.

**State**

| Part | State |
|---|---|
| Identity ownership (strip FreeSWITCH copies, re-emit the inbound chain once) | In code since 2026-09-10; runs with signing on or off. |
| Signing (`STIR_SHAKEN_SIGN`) | Default off in code. Production sets it on in each SBC `.env` (owner record). Fails open. |
| Masked-forward re-origination (`STIR_MASKED_REORIG`) | Default on. |
| `X-Stir-Outcome` hand-back | In code since PR #122 (2026-09). |
| Own-crypto inbound verify (`STIR_SHAKEN_VERIFY`) | Built, dark (default off; canary pending). |

**Where**

| What | Where in `docker/kamailio/kamailio.cfg` |
|---|---|
| Carrier-leg composition and signing | `route[TO_CARRIER]` Step 8.5 |
| PBX-leg composition | `X-PBX-Dest` branch of `request_route` |
| Re-INVITE strip | `route[WITHINDIALOG]`, internal-source block |
| Helpers | `route[STIR_TN_CANON]`, `route[STIR_EMIT_CHAIN]`, `route[STIR_BASE_ORIG]` |
| Inbound capture | carrier-ingress branch of `request_route`, `route[CARRIER_TRUST]`, `route[TRUNK_AUTH]` |
| Hand-back append | `onreply_route[REPLY_HANDLER]`, `onreply_route[PBX_REPLY_HANDLER]` |
| Hand-back strip | `reply_route` (replies); every ingress cluster and `route[TO_CARRIER]` (requests) |
| FreeSWITCH side | `stir_outcome_reset()` / `stir_outcome_capture()` in `docker/freeswitch/scripts/inbound_router.lua`, `trunk_outbound.lua`, `api_outbound.lua` |
| Tooling, certificate, trust bundle | `infra/stir/`, `docker-compose.stir-key.yml` (untracked), `docker-compose.stir-cafile.yml` |

**Rules**

| Rule | Why |
|---|---|
| Kamailio removes every FreeSWITCH `Identity` before composing its own set, at every off-platform egress. | mod_sofia emits the A-leg Identity twice on a bridged B-leg; carriers received three identical copies. |
| The inbound chain is re-emitted once, in order, byte for byte. Never rewrite an upstream PASSporT. | RFC 8224 §5. |
| Every number in a PASSporT we sign goes through `route[STIR_TN_CANON]`. Never sign an empty or non-NANP claim. | libsecsipid embeds the strings verbatim; a `+` or a user parameter makes the claim unverifiable. |
| A `div` is signed only on a pass-through retarget. A masked forward re-originates at A. | A `div` whose orig differs from the base orig can never verify (RFC 8946 §5). |
| Signing fails open: any failure relays the call unsigned. Never claim "100% signed". | Design decision; a signing fault must not drop calls. |
| The `X-Stir-Outcome` name and format are a contract with the CDR ingest. Do not change them. | `docker/api` parses it into `cdrs.stir_outcome` / `stir_eff_actual`. |
| `X-Stir-Outcome` is stripped from every received reply in the core `reply_route`, and from requests at every ingress. | A forged copy would land in the CDR; FreeSWITCH would also re-emit it toward the originating carrier. |
| Recreate Kamailio with the key overlay (`docker-compose.stir-key.yml`). | Without the key, signing fails open silently (2026-10-15 → 10-23). |
| `STIR_MASKED_REORIG` (and every STIR variable) must be listed under `environment:` in `docker-compose.sbc.yml`. | A value only in `.env` never reaches the container. |

**Read next**

| Task | Go to |
|---|---|
| What a given call should carry on the wire | [Call type → Identity set](#call-type--identity-set) |
| Change signing or canonicalisation | [The five invariants](#the-five-invariants) |
| Change the hand-back header or its guards | §8.14 below |
| Enable signing or verify on an SBC | `infra/stir/deploy-sbc-signing.sh`, `infra/stir/deploy-sbc-verify.sh`, `docs/STIR_TRUST_BUNDLE_RUNBOOK.md` |
| Environment variables | `docker/kamailio/CLAUDE.md` §6 |
| Plan and policy | `docs/STIR_SHAKEN_IMPLEMENTATION_PLAN.md`, `PRODUCTION_ARCHITECTURE.md` §7 |

Checked against this repo on 2026-12-22: the routes and strip sites in `kamailio.cfg`, the `eff`/`mode` values, the guard expression, and the Lua call sites. Source-line citations into upstream Kamailio, tm, libsecsipid and mod_sofia source are carried over from the original text and were **not re-checked** (that source is not in this repo).

## 8.13 STIR/SHAKEN Identity handling — Kamailio owns Identity at every egress (2026-09-10)

### Call type → Identity set

With signing on. `eff` and `mode` are the values in the `STIR egress:` log line and in `X-Stir-Outcome` (§8.14).

| Call | Attestation | Identity set on the wire | `eff` | `mode` |
|---|---|---|---|---|
| RCF pass-through forward of a signed inbound call | — (div) | inbound chain ×1, original order + our `ppt=div` ×1 | `div` | `passthrough-div` |
| RCF forward of an unsigned inbound call | C | our base ×1 | `C` | `gateway-C` |
| RCF masked forward (`pass_caller_id=false`) of a signed call | A | our base ×1; the chain is dropped | `A` | `reorig` |
| Same, with `STIR_MASKED_REORIG` off | — (div) | chain ×1 + div ×1 | `div` | `passthrough-div` |
| API origination | A if ownership is verified, else B | our base ×1 | `A` / `B` | `base` |
| Trunk origination, no PBX Identity | A / B | our base ×1 | `A` / `B` | `base` |
| Trunk origination with a PBX-supplied Identity | A / B | PBX chain ×1 + our base ×1 | `A` / `B` | `base` |
| Inbound DID delivered to a trunk PBX (`X-PBX-Dest`), direct (`hops == 0`) | — | inbound chain ×1, no div | `base-only` (`unsigned` with no chain) | `pbx` |
| RCF forward landing on-net on a trunk DID (`ctx.hops > 0`), pass-through | — (div) | inbound chain ×1 + our div ×1 | `div` | `pbx` |
| Same, masked somewhere in the chain | — | inbound chain ×1 only | `base-only` | `pbx-chainonly` |
| Any leg where our signing step failed | — | whatever chain was relayed | `base-only` or `unsigned` | as chosen |
| Signing off | — | FreeSWITCH copies stripped; inbound chain ×1 | `unsigned` (hand-back: `base-only` when a chain went out) | `relay` |

Notes on the on-net trunk rows:

- `terminate_trunk` in `inbound_router.lua` marks the leg `X-Attestation: div` + `Diversion: <last forwarding RCF DID>` when the call came through at least one RCF hop.
- The PBX leg runs the same `route[STIR_BASE_ORIG]` check as the carrier leg (under `STIR_MASKED_REORIG`). Base `orig.tn` different from the presented From user ⇒ a div could never verify, so none is signed.
- An undecodable base ⇒ conservative chain + div, with a WARN.
- The carrier leg re-originates at A in the masked case. A PBX delivery is not an origination, so chain-only is the honest set.

### The five invariants

Enforced in `kamailio.cfg`. The Lua side is belt and braces.

**1. Kamailio owns Identity at every egress**

- What broke: a carrier-bound RCF forward carried three byte-identical upstream `ppt=shaken` headers plus our div (capture 2026-09-10; see History).
- Why: mod_sofia emits the A-leg's `sip_h_identity` twice on the bridged B-leg (the dedicated `SIPTAG_IDENTITY_STR` path, `sofia_glue.c` ~1143/~1695, plus the generic `sip_h_*` loop, ~908-945/~1697). The old Step 8.5 re-emitted the preserved chain on top and never removed `Identity`.
- The rule: every route that forwards a FreeSWITCH-originated INVITE off-platform runs `remove_hf("Identity")` before composing the wire set. textops `ki_remove_hf` deletes every match.
- Where: `route[TO_CARRIER]` Step 8.5; the `X-PBX-Dest` leg; FreeSWITCH-originated re-INVITEs in `route[WITHINDIALOG]`.
- Lua side: `session:setVariable("sip_h_identity", "")` before every bridge (`inbound_router.lua` terminate_rcf / terminate_trunk, `trunk_outbound.lua`, `api_outbound.lua`, `outbound_api.lua`, `voice_webhook.lua`), so FreeSWITCH emits zero copies. `sip_copy_custom_headers` is untouched.

**2. The inbound chain is re-emitted exactly once, from `X-In-Identity`**

- Capture: at ingress, up to 4 `Identity` headers joined with `|` (static carrier branch, `route[CARRIER_TRUST]`, and `route[TRUNK_AUTH]` for a PBX-supplied Identity).
- Re-emit: `route[STIR_EMIT_CHAIN]`, original order, byte for byte. We never rewrite an upstream PASSporT (RFC 8224 §5).
- Runs with `STIR_SHAKEN_SIGN` off too: ownership is independent of signing.
- Known and accepted: `|` cannot occur in a well-formed Identity value. A PBX-supplied single header containing a literal pipe (`Identity: a|b`) is re-emitted as two headers. Both were already invalid, so nothing verifiable is lost.

**3. Claims are digits-only**

- The rule: every number in a PASSporT we sign goes through `route[STIR_TN_CANON]`: strip user parameters, strip one leading `+`, NANP → `1NXXNXXXXXX`, anything else → `""` so the caller's gate refuses to sign.
- Why: RFC 8224 §8.3, RFC 8225 §5.2.1, ATIS-1000074. libsecsipid embeds `origTN`/`destTN` verbatim (`secsipidx secsipid.go getIdentityPrvKey`), and `secsipid_mod.c` passes the cfg strings straight through.
- Both `orig` and `dest` are gated (never sign `""`, `"+"` or `"0"`). The guards are anchored regex tests on real strings.
- Wire headers (From, PAI, Diversion, R-URI) are a different thing: they stay +E.164 under `E164_EGRESS`, or the Verizon format.
- What broke before: the div branch used `{re.subst,/^\+?/+/}`, which fails on input without a `+` (empty match → `core/re.c:456` "Matched string is empty" → assignment failed → integer 0 → the `!= ""` guard was false). The call went out base-only while the counter and log said `div`.

**4. `div` only on pass-through retargets; masked forwards re-originate**

- Why: RFC 8946 §5 requires div orig == base orig, and RFC 8224 §6.2 makes the verifier match orig to From/PAI. A masked RCF forward (`pass_caller_id=false`, `X-Original-CID` = the RCF DID) can never verify as a chain.
- The rule (under `STIR_MASKED_REORIG`, default on; `off`/`false`/`0` disables):
  1. `route[STIR_BASE_ORIG]` decodes the first chain element's payload (`{s.select,0,|}{s.select,1,.}` → `{s.decode.base64urlt}` → `re.subst` backref → canon).
  2. If it differs from the presented number, Step 8.5 drops the chain and signs one fresh base PASSporT at A (we own the DID).
  3. Undecodable base → conservative pass-through (chain + div) with a WARN.
- Unsigned inbound + div still signs base C (Granite policy 2026-08-05), including the masked-unsigned case. Promoting that to A is an operator decision.

**5. Observability reports the outcome, not the intent**

- `$var(stir_eff)` is set only after a successful sign. Values: `div`, `A`, `B`, `C`, `base-only` (chain on the wire, our PASSporT not), `unsigned`.
- It labels the counter `kamailio_stir_attest_signed{attestation}`. `base-only` counts as signed in the NOC share (`attestation!="unsigned"`): an upstream SHAKEN Identity is on the wire.
- Every egress ends with one NOTICE line. Grep it for the truth:
  ```
  STIR egress: identities=N (base=B, div=D) chain=.. own_base=.. mode=relay|passthrough-div|reorig|gateway-C|base eff=.. fs_copies_stripped=..
  STIR egress (pbx <ip>): ...
  ```
- The FreeSWITCH/CDR/UI badge is outcome-based (§8.14). FreeSWITCH intent (`stir_attest_intent`, `stir_inbound_signed`) is only the fallback when no hand-back arrived.

### Lump-order rules

| Site | Where the strips and appends sit |
|---|---|
| `route[TO_CARRIER]` | Plain lumps **after** `msg_apply_changes()` and `record_route_preset()`, at the same position as the `X-CID` re-add. §8.2 and §8.4 are unaffected. |
| `X-PBX-Dest` leg | Next to the existing `remove_hf_re("^[Xx]-")`, **before** `record_route()`. There is no `msg_apply_changes()` on that path. |
| `route[WITHINDIALOG]` | The strip follows the existing Contact re-add. |

### RFC and ATIS map

| Reference | Used for |
|---|---|
| RFC 8224 §4 | Identity syntax, multiple headers |
| RFC 8224 §5.1 | Authentication service on INVITE |
| RFC 8224 §6.2 | orig versus From/PAI |
| RFC 8224 §8.3, RFC 8225 §5.2.1 | Number canonicalisation, `tn` claims |
| RFC 8946 §4, §5 | div chained onto a base with equal orig, never bare |
| ATIS-1000074 §5.2.3 | A / B / C |
| ATIS-1000085 | div profile |
| RFC 9060, ATIS-1000092 | Delegate certificates: why a PBX-supplied Identity is kept on trunk origination |

## 8.14 STIR outcome hand-back — `X-Stir-Outcome` (Kamailio → FreeSWITCH, replies only)

- **What broke:** the CDR's STIR fields were FreeSWITCH's intent, set before the bridge. A call logged as `div` could have gone out `base-only` or `unsigned`.
- **Why:** Kamailio composes the real Identity set at egress and can fail open at several points (`secsipid_sign` error, undecodable base PASSporT, non-NANP claim, `STIR_SHAKEN_SIGN=off`).
- **The rule:** Kamailio hands the composed set back on every non-100 reply from the carrier or PBX. FreeSWITCH stores it; the CDR ingest prefers it over intent.

### The contract

Do not change the name or the format. The CDR ingest parses it.

```
X-Stir-Outcome: eff=<div|A|B|C|base-only|unsigned>;mode=<relay|passthrough-div|reorig|gateway-C|base|pbx|pbx-chainonly>;identities=<n>;base=<n>;div=<0|1>;stripped=<n>
```

- FreeSWITCH lands the verbatim value in the A-leg channel variable **`stir_outcome`**.
- The ingest stores it in `cdrs.stir_outcome` / `stir_eff_actual` (migration 47) and renders the badge from it (`stir_badge_source=actual`).
- `eff` has one meaning on both legs: `unsigned` = nothing on the wire; `base-only` = only a relayed upstream chain; `div` / `A` / `B` / `C` = a PASSporT of ours.
- The carrier leg normalises `unsigned` → `base-only` when `base > 0`, only in the hand-back string. The counter label and the `STIR egress:` line keep the raw `$var(stir_eff)`.

### Where it is composed and appended

| Egress | Composed at | Armed with |
|---|---|---|
| Carrier B-leg | `route[TO_CARRIER]` Step 8.5, just before `t_relay()` | `t_on_reply("REPLY_HANDLER")` |
| `X-PBX-Dest` trunk delivery | the PBX branch of `request_route`, just before `t_relay()` | `t_on_reply("PBX_REPLY_HANDLER")` |

Both store the string in the transaction-scoped `$avp(stir_outcome)`. Each composes it after its Identity set is final.

**Why an AVP, and why it reaches the reply route**

- `$var()` is per-process scratch and is not visible in a reply route.
- `build_cell()` moves the current AVP lists into the new transaction (`tm/h_table.c:354-371`). A write made before `t_relay()` is inherited; later writes land in the cell.
- `reply_received()` swaps those lists back in (`tm/t_reply.c:2538-2552`) before it runs the onreply route (2577) and restores them after (2607-2615).
- A bare `$avp(x)` defaults to `AVP_CLASS_URI | AVP_TRACK_FROM` (`core/usr_avp.c:253-256`), one of the moved lists.
- The `failure_route[CARRIER_FAILURE]` re-relays run in the same transaction and keep the value. That is correct: they reuse the Identity set composed on that message.

**The guard: `defined $avp(stir_outcome) && $rs != "100" && $var(reply_internal) == 0`**

| Part | Why it is written that way |
|---|---|
| `defined`, not `!= $null` | An AVP holding `""` or integer `0` compares equal to `$null` (`core/rvalue.c:1290-1292`, `1054-1058`). `!= $null` is a value test, not an existence test. |
| `$rs != "100"` | tm runs the named onreply route for a 100 too (no status guard at `t_reply.c:2527-2528`); 100s are dropped only later at relay time (`t_reply.c:1633`, `relay_100=0`). |
| `$var(reply_internal) == 0` | Only replies from the carrier or PBX get the header. `route[REPLY_SRC]` sets it, so a reply handed off by the peer SBC still counts as external (`docker/kamailio/CLAUDE.md` §8.12). Replies from FreeSWITCH never get the header, and those transactions have no AVP anyway. |

`append_hf()` is legal in an onreply route (`textops.c:212-215`), and the lump reaches the wire because tm builds the relayed reply from the same `sip_msg` (`t_reply.c:1977` → `2058` → `msg_translator.c:2446-2458`).

### Spoof-strip and leak-strip

`X-Stir-Outcome` is internal and one-directional (Kamailio → FreeSWITCH). It must never reach a carrier or a PBX.

| Direction | Where it is stripped |
|---|---|
| Requests | The carrier-source branch of `request_route`, `route[TRUNK_AUTH]`, `route[CARRIER_TRUST]`, and the pre-relay cleanup of `route[TO_CARRIER]`. The PBX delivery path's `remove_hf_re("^[Xx]-")` covers it. |
| Replies | The **core** `reply_route`, on every received reply, every source, stateful or not. |

Why the reply strip must be in the core `reply_route`:

1. A carrier reply with a forged copy would be exported by mod_sofia as `sip_rh_X-Stir-Outcome` and land in the CDR.
2. mod_sofia re-emits `sip_rh_*` / `sip_ph_*` channel variables as real headers on the responses that channel sends (`mod_sofia.c:960` 200 OK, `:2473` 180, `:2656` 183, `:570` errors). The value handed to FreeSWITCH on the B-leg therefore rides the A-leg's own 18x/200 back toward the **originating carrier**. That reply is emitted during the bridge, before any script can act. Only the core reply route sees it.

Why the strip and the append do not cancel out: the core route runs before tm (`core/receive.c:582-607`, then `forward_reply()` → tm's `reply_received`). No clone happens in between, so the remove lump and the named route's append lump are on the same `msg->add_rm` and both apply.

### FreeSWITCH side

- `inbound_router.lua`, `trunk_outbound.lua` and `api_outbound.lua` call `stir_outcome_reset()` before and `stir_outcome_capture()` after **every** bridge attempt, including every attempt of the RCF failover loop.
- The reset clears only the raw `sip_rh_` / `sip_ph_` capture slots, so a header left from attempt N is never read as N+1's.
- The CDR variable `stir_outcome` **keeps the last non-empty outcome**. It is overwritten only by a newer non-empty one. `stir_outcome_attempt` records which attempt it came from.
- Why keep it: an empty field would make the ingest silently fall back to intent.
- The capture consumes the raw variables so they cannot be re-emitted later or reach the CDR.
- No `import` variable is involved. mod_sofia exports the reply header on the B-leg (`sofia.c:6775-6784` → `sofia_glue.c:959-965`) and copies it to the partner with `switch_ivr_transfer_variable(…, "~sip_rh_"/"~sip_ph_")` (`sofia.c:6787-6798`). This works while the originate is failing, because the B-leg's `signal_bond` is set at creation (`switch_core_session.c:711`).

### Blind spots

| Case | Hand-back? | Result in the CDR |
|---|---|---|
| Locally generated finals: tm's `fr_inv_timer` 408 (dead SBC or silent carrier) and every `failure_route` `send_reply()` (for example the 503 in `CARRIER_FAILURE`) | No. They are built by tm, not received, so no onreply route runs. | Keeps the last real outcome, or stays empty and the ingest uses intent. |
| Replies handed off by the peer SBC (§8.12) | Yes since 2026-10-30 (`route[REPLY_SRC]`). | Same as a direct reply. |
| `voice_webhook.lua` `<Dial>` legs and the legacy `outbound_api.lua` | Not captured. | `stir_outcome` empty; the ingest uses intent. |

Fail-soft by design. It never affects the call.

### Deploy order for `X-From-Name` (hard requirement)

- **What breaks:** PR #122 added the `X-From-Name` header (FreeSWITCH → Kamailio, the From display name for `RCF_FROM_PASSTHROUGH`). An SBC on a build older than #122 has no strip for it and forwards the **original caller's display name** to the carrier in an internal header.
- **Why order matters:** the Lua is bind-mounted and re-read per call, so a media-VM `git pull` takes effect at once.
- **The rule, per zone:**
  1. Rebuild and recreate **both** SBCs of the zone first (standby, then active, with the container's compose files). Confirm with a forwarded test call that the carrier-facing INVITE in Homer carries no `X-From-Name`, `X-Original-CID-Name` or `X-Stir-Outcome`.
  2. Only then `git pull` the zone's media VMs. `RCF_FROM_PASSTHROUGH` ships dark (only `on`/`true`/`1` enables), so this step changes no From header.
  3. Only then, per carrier PoP (Bandwidth Dallas and LA), place one live canary RCF call with `RCF_FROM_PASSTHROUGH=on` on a single media VM. Confirm the carrier accepts a non-account number in From (no 403/603, the call completes, Homer shows `From: "<caller name>" <sip:+1<caller>@VIP>` and `Diversion` = the RCF DID). Then enable it in that zone's media-VM `.env` and recreate.
- Never set `RCF_FROM_PASSTHROUGH=on` on a media VM whose zone still has an SBC on the older build.
- Rollback at any step: remove the variable and recreate the FreeSWITCH container. From reverts to the RCF DID; no SBC change.
- State: `RCF_FROM_PASSTHROUGH` is off by default and the per-PoP canary (step 3) is pending (root guide). Which build each SBC runs is not visible in the repo.

## Verification record

Carried over, not re-run on 2026-12-22.

- Render gate: `kamailio -c` exit 0 in four renders: STIR on / E164 on / VIP on / dedicated; STIR on / E164 off / legacy; STIR off; STIR on / `STIR_MASKED_REORIG=off`.
- The transformation chain of `route[STIR_BASE_ORIG]` was executed at runtime on Kamailio 5.8.8 with synthetic PASSporTs before shipping.

## History

| Date | Event |
|---|---|
| 2026-08-05 | Granite policy: an unsigned inbound call that we forward is signed at C. |
| 2026-09-10 | Production capture of a carrier-bound RCF forward: three byte-identical upstream (T-Mobile) `ppt=shaken` Identity headers plus one `ppt=div` of ours whose claims carried a `+` (`"+15087282017"` / `["+18004444444"]`) while the upstream base carried digits only. Led to invariants 1 to 3. |
| 2026-09 (#120, #121, #122) | Identity ownership, CDR ingest of the outcome, `X-Stir-Outcome` hand-back, `X-From-Name`. |
| 2026-10-15 → 10-23 | SBCs recreated without the key overlay; signing failed open and calls left unsigned. Fixed by recreating with the overlay. |
| 2026-10-30 | Hand-back blind spot for peer-handed-off replies closed (`route[REPLY_SRC]`). |
