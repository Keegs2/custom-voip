# Documentation index

Every document in this repository outside the per-directory guides, with what it is and its status. Index last checked 2026-12-22 against `RCF-V1` @ `a12ae9a`.

## Start here

**What it does**

- Lists every file under `docs/`, the root-level `*.md` files and the three `infra/*.md` plans.
- Says, for each, whether it is a current reference, a binding contract, a historical record, or a plan and how far that plan got.
- Flags the documents whose own status line is out of date, so you do not trust it.

**How to read a status**

| Status | Meaning |
|---|---|
| current | Describes how the system works now. Keep it up to date with the code. |
| binding | An interface contract. Code must match it; change both in the same PR. |
| delivered | A plan that was built. Read it for the reasons, not for the current state. |
| in progress | Partly built or partly executed. The entry says what is left. |
| parked | Decided, not being worked on. |
| superseded | Replaced by another document. Kept for history. |
| historical | A dated record of one maintenance or one build. Never re-run its commands as written. |

**Rules**

- Code and migrations win over any document. If a document disagrees with `docker/postgres/init/`, the compose files or the source, the document is wrong.
- Every plan and design document opens with a `> **Status (2026-12-22):** ...` line checked against the code. Older status lines further down a document are its design-time state; the top line wins.
- A maintenance record is pinned to one commit. Use `docs/agents/DEPLOY.md` for how to deploy today.
- When you add, finish or retire a document, update its line here in the same PR.

**Read next**

- Working on the system → the agent guides (section 1), starting from the root `CLAUDE.md`.
- Changing an interface between components → the contracts (section 2).
- Running an operation on production → the runbooks (section 4). The owner runs every command; see `docs/agents/GCP.md`.

## 1. Agent guides

`docs/agents/` holds one guide per topic that spans components. The root `CLAUDE.md` is the entry point and each code directory has its own `CLAUDE.md`. The set below was written in the 2026-12 documentation pass.

| File | What it covers |
|---|---|
| `CLAUDE.md` (root; `AGENTS.md` and `GEMINI.md` are symlinks to it) | Entry point: rules, repo map, which guide to read for each task. |
| `README.md` (root) | The same picture for a human engineer. |
| `docs/agents/STYLE.md` | How guides are written. Read before editing any guide. |
| `docs/agents/ARCHITECTURE.md` | The platform end to end: zones, layers, call flow. |
| `docs/agents/PRODUCTS.md` | Account types and products, and the state of each. |
| `docs/agents/TELEPHONY.md` | SIP and media lessons: carriers, failover, STIR, session timers. |
| `docs/agents/GCP.md` | Production topology, IPs, load balancers, and the rules for GCP. |
| `docs/agents/DEPLOY.md` | How a change reaches production, per component, and rollback. |
| `docs/agents/ENVIRONMENT.md` | Every environment variable per VM role. |
| `docs/agents/DATABASE.md` | Schema, migrations, replication. |
| `docs/agents/LOCAL_DEV.md` | Running the stack on one machine. |
| `docs/agents/TESTING.md` | Test suites, CI, live test numbers. |
| `docs/agents/GIT.md` | Branches, PRs, merge rules. |
| `docs/agents/CODING.md` | Conventions per language. |
| `docs/agents/GOTCHAS.md` | The numbered critical gotchas. Numbers are stable anchors. |
| `docs/agents/OBSERVABILITY.md` | Metrics, logs, SIP capture, alerting. |

## 2. Interface contracts (binding)

| File | What it is | Status |
|---|---|---|
| `docs/CDR_LEG_SPLIT_CONTRACT.md` | Row model for A-leg and B-leg CDRs. Wins over the remediation plan where they differ. | binding; LIVE since 2026-09-23 (migrations 48/49) |
| `docs/CALL_QUALITY_ACCURACY_PLAN.md` | Plan and contract for the platform's own MOS and quality grading: names, units, NULL rules. | binding; delivered 2026-09-24 (migrations 50/51, re-apply 55 after 50) |
| `docs/CUSTOMER_REPORTING_DESIGN.md` | Design and API contract for the customer Reporting page, incl. the redaction rules. | binding; LIVE, last changed 2026-10-27 |
| `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` | As-built contract between FS, API, UI and GCP for encrypted voicemail v1. | binding; merged 2026-10-23 (migration 54) |
| `docs/IVR_INTERFACES.md` | Contract for Visual IVR and voicemail outage resilience. Deviations are logged in its "Changes" section. | binding; built 2026-10-25 (migrations 58/59/60), last changed 2026-10-27 |
| `docs/IVR_ASSIST_INTERFACES.md` | Contract for the Flow assistant between this platform and TED. | binding; built 2026-10-25 (migration 61), feature off by default |
| `docs/ivr_assist/alias_graph.schema.json` | JSON Schema: the aliased flow graph. Normative, copied byte-for-byte into TED. | binding; 2026-10-25 |
| `docs/ivr_assist/assist_request.schema.json` | JSON Schema: the request this platform sends to TED. | binding; 2026-10-25 |
| `docs/ivr_assist/assist_response.schema.json` | JSON Schema: the proposal TED returns. | binding; 2026-10-25 |
| `docs/CALLS_ACTIVE_API.md` | Reference for `GET /v1/metrics/calls-active` (code `docker/api/src/routers/metrics.py`). | current; merged 2026-11-25 (#178). Deployed state not verifiable from the repo |

## 3. Design and reference documents

| File | What it is | Status |
|---|---|---|
| `PRODUCTION_ARCHITECTURE.md` | Master reference for the live platform: inventory, per-layer design, carriers, data, drift register (§12). | current; last verified against production 2026-09-04, edited 2026-11-03 |
| `docs/ONNET_ROUTING_DESIGN.md` | Design of on-net (internal) routing through the `number_routing` view. | delivered (migrations 22/23) |
| `docs/VOICEMAIL_OUTAGE_RESILIENCE.md` | Design and threat model for voicemail surviving an East outage (sealed spool, `vm-forwarder`). | delivered; built 2026-10-25 (migration 58) |
| `docs/SERVICES_VM_32GB_TUNING.md` | Memory budget and tuning for the 32 GB services VM. | delivered 2026-09-01; still the reference for the limits in `docker-compose.services.yml` |
| `docs/LOCAL_RCF_TESTING.md` | Local RCF test with softphones against `docker-compose.yml`. | current per the doc itself; body dates from the initial commit, last touched 2026-11-03. Not re-tested in this pass |
| `docs/INFOBLOX_DTC_CRAG_DNS_ASK.md` | The request to Granite's DNS team for geo steering of `crag.granitevoip.com`. | in progress: request outstanding since 2026-08-15. DNS steering is planned, not built |

## 4. Runbooks (current)

The owner runs every command in these. Commands are single-line and hostname-guarded.

| File | What it is | Status |
|---|---|---|
| `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` | Operate the per-zone SBC pair: verification, drills, drain, rollback, failure modes. | current; pairs LIVE 2026-08-27. Drill log (§8) is empty |
| `docs/FS_MEDIA_HA_RUNBOOK.md` | Build and operate the FS-1/FS-2 pair per zone. | current; LIVE 2026-08-31. Build phases are historical; drill log (§9) is empty |
| `docs/STIR_TRUST_BUNDLE_RUNBOOK.md` | Lifecycle of the STI-PA trusted-CA list used for inbound verification. | current; pipeline proven 2026-08-28. Verification itself is dark |
| `docs/runbooks/DB_FAILOVER_RUNBOOK.md` | Promote `east-db-standby` when the primary is lost. | current; written 2026-07-22. No failover drill is recorded in it |
| `docs/runbooks/DB_RESTORE_RUNBOOK.md` | Restore the primary from pgBackRest, pg_dump or snapshots. | current; drilled 2026-07-22 and used in a real incident the same day (log at the end) |
| `docs/runbooks/VERIZON_GATEWAY_RUNBOOK.md` | Bring-up, drills, failover and patching of the six Verizon IPsec gateways. | current; gateways built 2026-10-30 and dark (no tunnels) |
| `docs/runbooks/SINCH_TF_ORIGINATION_RUNBOOK.md` | Deploy of Sinch toll-free origination, and how to retire the test TNs. | delivered (deployed 2026-10-15, migration 52); the test-TN cleanup step is still open |
| `docs/runbooks/VOICEMAIL_GCP_SETUP.md` | GCP side of encrypted voicemail: KMS, bucket, identity, audit logs (`infra/voicemail/`). | delivered 2026-10-23; reference for adding per-customer keys |
| `docs/runbooks/VOICEMAIL_DEPLOY_RUNBOOK.md` | App deploy and first live test of encrypted voicemail v1. | delivered 2026-10-23; live end-to-end test pending per the root guide |
| `docs/runbooks/VOICEMAIL_TRANSCRIPTION_DEPLOY.md` | Deploy and live test of transcription v1.1 (migration 56). | delivered 2026-10-23; every mailbox off by default |
| `docs/runbooks/VOICEMAIL_OUTAGE_RESILIENCE_DEPLOY.md` | Deploy of the outage path, and rotation of the spool key. | delivered 2026-10-25; the key-rotation part stays current |
| `docs/runbooks/IVR_DEPLOY_RUNBOOK.md` | Deploy of Visual IVR (#157–#161) and the owner's live-test checklist. | built 2026-10-25. Deployed state and `IVR_ENABLED` per zone are not verifiable from the repo |
| `docs/runbooks/IVR_ASSIST_DEPLOY_RUNBOOK.md` | Turn on the Flow assistant on the services VM and opt a customer in. | built 2026-10-25; feature off by default. Deployed state not verifiable from the repo |
| `docs/runbooks/PHASE0_SAFETY_NET_RUNBOOK.md` | Arm backups, monitoring and paging; first restore drill. | delivered 2026-07-22; historical activation steps |

## 5. Dated maintenance records (historical)

Each is pinned to one commit and one window. Do not reuse the commands without re-checking them.

| File | What it is | Status |
|---|---|---|
| `docs/runbooks/MAINTENANCE_2026-09-23.md` | Redaction, API Calling retirement, Reporting, CDR A/B split. | historical; executed 2026-09-23 |
| `docs/runbooks/PR_COMPLETION_RUNBOOK_2026-10.md` | Merge and deploy of #136–#138, plus the optional From pass-through canary (§5). | historical; #136–#138 deployed 2026-10-15. §5 not done: `RCF_FROM_PASSTHROUGH` is still off by default |
| `docs/runbooks/MAINTENANCE_2026-10_ALL_OPEN_PRS.md` | #144, #145, #147, #148 and voicemail in one window. | historical; executed 2026-10-23 |
| `docs/runbooks/MAINTENANCE_2026-11-03.md` | Verizon platform (dark), admin redesign, indexed SIP number search (#168–#174), pinned to `c7f21a2`. | historical; prepared 2026-11-03. Execution date is not recorded in the repo |

## 6. Plans

| File | What it is | Status |
|---|---|---|
| `GCP_DEPLOYMENT_PLAN.md` | Multi-zone GCP architecture and zone bring-up procedure. | delivered (3 zones LIVE 2026-07-23); partly historical per its own header of 2026-10-24 |
| `docs/NATIONWIDE_PRODUCTION_ROLLOUT_PLAN.md` | Phased rollout from one zone to three with HA/DR. | partly delivered: Phases 0–3 (2026-07-23) and Phase 6 media HA (2026-08-31) done. Open: Phase 4 DR testing, Phase 5 IaC import, Phase 7 gate |
| `infra/OPENTOFU_PLAN.md` | Blueprint for bringing the fleet under OpenTofu and Ansible; §18/§19 describe the SBC and FS pairs. | in progress: live roots are `infra/monitoring`, `infra/backups`, `infra/voicemail`. Fleet import and Ansible not built. Last changed 2026-11-03 |
| `infra/INFRASTRUCTURE_PLAN.md` | Early short version of the OpenTofu + Ansible plan. | superseded by `infra/OPENTOFU_PLAN.md`; the directory layout it describes does not exist. 2026-07-28 |
| `infra/WEST_ZONE_BUILDOUT.md` | Step record of the West zone build with the import map. | historical record (West LIVE 2026-07-23). Its checklist stopped at 2026-06-10; the Geo LB steps were never done. Do not run its commands |
| `docs/OBSERVABILITY_METRICS_PLAN.md` | Design of the metrics plane (VictoriaMetrics + per-zone vmagent). | delivered (`docker/vmagent/`, `docker/vmalert/rules/`). Use `docs/agents/OBSERVABILITY.md` |
| `docs/STIR_SHAKEN_IMPLEMENTATION_PLAN.md` | Plan for signing and verifying at Kamailio. | in progress: signing LIVE; own-crypto verify dark, canary pending. Status block dated 2026-08-19 |
| `docs/STIR_X5U_HOSTING_PLAN.md` | Hosting the public STIR certificate. | delivered with a changed approach (2026-08-05): Caddy on the services VM, not a public bucket. The bucket URLs in the body are obsolete; see `infra/stir/README-x5u.md` |
| `docs/CDR_BILLING_REMEDIATION_PLAN.md` | Plan to make ring time unbillable and split CDR legs. | delivered 2026-09-23 through `docs/CDR_LEG_SPLIT_CONTRACT.md` |
| `docs/CUSTOMER_NUMBERS_HOLISTIC_PLAN.md` | Plan for one product-agnostic list of a customer's numbers. | delivered 2026-10-23 (#152, `docker/api/src/services/customer_numbers.py`, migration 57) |
| `docs/ENCRYPTED_VOICEMAIL_BUILD_PLAN.md` | Plan of record for encrypted voicemail v1, decisions D1–D8. | delivered; merged 2026-10-23 |
| `ENCRYPTED_VOICEMAIL_PLAN.md` | First voicemail plan (HSM keys). | superseded 2026-10-20 by `docs/ENCRYPTED_VOICEMAIL_BUILD_PLAN.md` |
| `docs/VISUAL_VOICEMAIL_PORT_PLAN.md` | Survey for porting voicemail from the `unified` branch. | superseded 2026-10-20 by `docs/ENCRYPTED_VOICEMAIL_BUILD_PLAN.md` |
| `docs/VOICEMAIL_TRANSCRIPTION_PLAN.md` | Design of transcription v1.1. | delivered 2026-10-23 (#151, migration 56) |
| `docs/IVR_PRODUCT_PLAN.md` | Plan of record for Visual IVR, decisions D1–D11. | delivered; built 2026-10-25 (migrations 59/60). Pricing and the owner's live test are open per the root guide |
| `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` | Design, as-built inventory (§4.1) and remaining steps for Verizon trunks over IPsec. | partly delivered: gateways and repo side built 2026-10-30 (migration 62, `infra/vz-ipsec/`, `infra/vz-ipsec-gcp/`), all dark. Tunnels, routes and traffic are still to do |
| `docs/FS_LUASOCKET_PRECHECK_GAP.md` | Why the FreeSWITCH to SBC TCP pre-check has never run in production, and the plan to fix it. | open: found 2026-11-06, nothing built |
| `docs/UCAAS_PLAN.md` | Plan for WebRTC, conferencing, chat. | parked for this branch; not on `RCF-V1`. 2026-04-10 |

## 7. Other files

| File | What it is |
|---|---|
| `MVP_Voice_Platform_Full_Spec.docx` (root) | The original MVP specification. Historical; not Markdown and not maintained. |
| `infra/*/README.md`, `scripts/backup/README.md`, `secrets/README.md` | Component READMEs. Indexed from `infra/CLAUDE.md` and `scripts/CLAUDE.md`. |

## For people

| File | What it is |
|---|---|
| `README.md` | The platform for a human engineer. |
| `CONTRIBUTING.md` | First day: clone, run, test, make a change, what never to do. |

## Component deep references

Long sections split out of a directory guide. Start from the directory's `CLAUDE.md`; its numbered stubs link here.

| File | Holds |
|---|---|
| `docker/kamailio/docs/INDIALOG.md` | Carrier-side in-dialog routing, post-failover teardown, peer reply hand-off (Kamailio guide §8.10, §8.11, §8.12) |
| `docker/kamailio/docs/STIR.md` | STIR/SHAKEN Identity handling and the `X-Stir-Outcome` hand-back (Kamailio guide §8.13, §8.14) |
| `docker/kamailio/docs/VERIZON.md` | Verizon mode (Kamailio guide §8.15). Dark. |
| `docker/ui/docs/PAGES.md` | Per-page reference, product scope, Voicemail and Visual IVR pages (portal guide §7, §12, §16, §17, §19) |
| `docker/ui/docs/COMPONENTS.md` | Sidebar, UI primitives, `Select`, customer pickers (§8) |
| `docker/ui/docs/DATA.md` | API client, types, auth and query conventions (§5, §6, §9, §10) |
| `docker/ui/docs/THEMING.md` | Colour tokens and the light/dark theming rulebook (§15, §18) |
| `docker/ui/docs/LAYOUT.md` | Compact layout kit and rules (§20) |
