# Products and their state

What the platform sells, what is switched on, and the product rules code must respect.

## Start here

**State of each product on `RCF-V1`**

| Product | State | How it is switched | Where the code is |
|---|---|---|---|
| Remote Call Forwarding (RCF) | LIVE, generally available | Account type `rcf` or `hybrid` | `docker/freeswitch/scripts/inbound_router.lua`, `docker/api/src/routers/rcf.py`, portal `/rcf` |
| SIP Trunking | Early access. The call path is live; the customer `/trunks` page is a placeholder. | Account type `trunk` or `hybrid` | Kamailio `route[TRUNK_AUTH]`, `docker/freeswitch/scripts/trunk_outbound.lua`, `docker/api/src/routers/trunks.py` |
| Encrypted Visual Voicemail | Early access, merged 2026-10-23 | `customers.voicemail_enabled`; mailboxes are created by admins | `docker/freeswitch/scripts/lib/vm_box.lua`, `docker/api/src/routers/voicemail.py`, `docker/api/src/services/voicemail/` |
| Voicemail transcription | Built; off unless enabled | `VOICEMAIL_TRANSCRIPTION_ENABLED=true` on the services VM, plus a per-mailbox admin opt-in, plus a daily cap | `docker/api/src/services/voicemail/transcription/` |
| Visual IVR | Built 2026-10-25. It takes calls in a zone only when `IVR_ENABLED=true` in that media VM's `.env`. Check before calling it live. | `IVR_ENABLED` per media VM; `customers.ivr_enabled` per customer | `docker/freeswitch/scripts/lib/ivr_engine.lua`, `docker/api/src/routers/ivr.py`, `docker/api/src/services/ivr/`, portal `/ivr` |
| IVR Flow assistant | Built, off by default | `IVR_ASSIST_ENABLED=true` on the services VM, plus `customers.ivr_assist_enabled` | `docker/api/src/services/ivr/assist/` |
| API Calling | Switched off 2026-09-23. Code kept. | `API_CALLING_ENABLED` must be exactly `true` in the API env, the FreeSWITCH env, and `docker/ui/app/src/config/features.ts` | `docker/api/src/routers/calls.py`, `docker/freeswitch/scripts/api_outbound.lua` |
| Toll-free numbers | Not a product. Sinch toll-free origination works on test numbers only. | | |
| UCaaS (softphone, conferencing, chat) | Not on this branch. It lives on `unified`. | | |
| AI voice agents | No code exists. | | |

Do not describe anything as available unless this table says LIVE.

**Rules**

| Rule | Where it is enforced |
|---|---|
| A customer never sees rates, costs, billable seconds, exact call durations, routing internals or `traffic_grade`. | `docker/api/src/services/tenant_redaction.py` |
| An RCF customer never sees UCaaS features. | Portal routing and the API's account-type checks |
| "A customer's numbers" has one definition: the `number_routing` view, read through one helper. Never union the product tables by hand. | `docker/api/src/services/customer_numbers.py` |
| A change to what the billing export contains ships behind an opt-in flag, default off, with the off state byte-identical. | `docker/api/src/services/cdr_export/` |
| Voicemail audio exists in plaintext only in RAM. Any key or config problem fails closed with 503. | `docker/api/src/services/voicemail/` |
| Public and marketing copy never names the cloud provider or the carriers, and quotes the 99.999% design target only as a design target. | Landing page copy in `docker/ui/app/src/pages/` |

**Read next**

| Task | Read |
|---|---|
| Add a product, or make a new product's numbers appear everywhere | `docker/api/src/CLAUDE.md`, the product enrollment checklist under "Customer numbers" |
| Change how a product routes calls | `docker/freeswitch/scripts/CLAUDE.md` |
| Change what a customer can see | `docker/api/src/CLAUDE.md`, "Tenant redaction" |
| Anything about billing records | `docs/CDR_LEG_SPLIT_CONTRACT.md`, `docker/api/CLAUDE.md` (CDR export contract) |

## Account types

| Type | Meaning |
|---|---|
| `rcf` | Remote Call Forwarding only. The portal lands on `/dashboard`; `/rcf` manages numbers. |
| `trunk` | SIP Trunking. IP-authenticated trunks only; REGISTER is declined. |
| `hybrid` | RCF and SIP Trunking. Granite Telephony is hybrid. |
| `api` | API Calling. Creating one is rejected while the product is off. |
| `ucaas` | Exists only for the `unified` branch. |

Voicemail and IVR are per-customer flags, not account types. Any account type can have them.

## How a number reaches a product

1. A call arrives for a number.
2. FreeSWITCH looks it up in the zone replica. The order is rcf, api, trunk, voicemail, ivr; the first match wins.
3. The matching handler in `docker/freeswitch/scripts/inbound_router.lua` runs: `terminate_rcf`, `terminate_api`, `terminate_trunk`, `terminate_vvm`, `terminate_ivr`.
4. If an RCF number forwards to another number we own, the chain is resolved in memory and the call is delivered into that number's handler with no carrier leg (on-net routing, `docs/ONNET_ROUTING_DESIGN.md`).

A disabled or suspended number is rejected with 603. A forwarding loop, or more than 5 hops, is rejected with 483. Neither falls back to a carrier.

## Product notes

### Encrypted voicemail

- Contract: `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md`. Runbooks: `docs/runbooks/VOICEMAIL_DEPLOY_RUNBOOK.md`, `docs/runbooks/VOICEMAIL_GCP_SETUP.md`.
- A mailbox lives on its own number. It is reached by a direct call or an on-net RCF forward.
- FreeSWITCH records to a RAM disk, posts the audio to the East API, then deletes it. The API encrypts it (AES-256-GCM, one Cloud KMS key per customer) and stores only ciphertext.
- If East is unreachable, the message is sealed to a certificate and spooled on the media VM; a forwarder delivers it when East returns (`docs/VOICEMAIL_OUTAGE_RESILIENCE.md`).
- Retrieval is web only. Voicemail calls are rated at $0. Retention defaults to 90 days.
- Open items: the prompts in `docker/freeswitch/scripts/sounds/vm/` are placeholders; the billing consumer must skip `product_type=voicemail`.

### Visual IVR

- Contract: `docs/IVR_INTERFACES.md`. Plan: `docs/IVR_PRODUCT_PLAN.md`. Runbook: `docs/runbooks/IVR_DEPLOY_RUNBOOK.md`.
- A customer draws a call flow in the portal. The server compiles it (`docker/api/src/services/ivr/compiler.py` is the only writer of a call plan) and publishes an immutable version.
- A call runs entirely in its zone: the plan and the prompt audio come from the zone replica, so an IVR call never needs East.
- A transfer out of an IVR uses the same egress code as an RCF forward, so failover, signing and call records behave the same.
- No customer text ever reaches a FreeSWITCH application argument.
- The Flow assistant lets a customer describe a flow in plain English. Another Granite system owns the single AI step; this platform never calls a model, and no phone number or customer identity leaves it (`docs/IVR_ASSIST_INTERFACES.md`).

### API Calling

- Off. `/v1/calls` is not mounted, new `api` accounts and number assignments are rejected, and a call to an API number is rejected with 603.
- To restore: set `API_CALLING_ENABLED=true` on the services VM and the media VMs, set the constant in `docker/ui/app/src/config/features.ts`, and restart.

## History

Where to look for what changed and when.

| When | What | Where |
|---|---|---|
| 2026-07-23 | All three zones live. | `docs/NATIONWIDE_PRODUCTION_ROLLOUT_PLAN.md` |
| 2026-08-27 | SBC active/standby live in all zones. | `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` |
| 2026-08-31 | FreeSWITCH active/standby live in all zones. | `docs/FS_MEDIA_HA_RUNBOOK.md` |
| 2026-09-22 to 09-25 | CDR A/B leg split, tenant redaction, customer Reporting, call quality, linked SIP ladders, session-timer fix, API Calling switched off. | `docs/CDR_LEG_SPLIT_CONTRACT.md`, `docs/CUSTOMER_REPORTING_DESIGN.md`, `docs/CALL_QUALITY_ACCURACY_PLAN.md` |
| 2026-10-15 | Sinch toll-free origination; portal refresh. | `docs/runbooks/SINCH_TF_ORIGINATION_RUNBOOK.md` |
| 2026-10-15 to 10-23 | STIR signing outage: an SBC recreate without the key overlay sent calls unsigned. | Gotcha 15 in `docs/agents/GOTCHAS.md` |
| 2026-10-23 | Redundant Sinch termination trunks; encrypted voicemail and transcription; database disk-full outage and its fix (migration 55); numbers from `number_routing` everywhere. | `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md`, `docs/CUSTOMER_NUMBERS_HOLISTIC_PLAN.md` |
| 2026-10-24 to 10-25 | Landing redesign, light and dark themes, Visual IVR, voicemail outage resilience. | `docs/IVR_INTERFACES.md`, `docs/VOICEMAIL_OUTAGE_RESILIENCE.md` |
| 2026-10-30 | Verizon IPsec gateways built, dark. | `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` |
| 2026-11-03 | Indexed SIP number search. | `docker/homer/CLAUDE.md` |
