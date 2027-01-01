# infra/

OpenTofu roots for a few self-contained GCP pieces, the STIR/SHAKEN tooling, the Verizon IPsec gateway stack, and the infrastructure plan documents.

## Start here

**What it does**

- Holds four OpenTofu roots. Three are LIVE (`monitoring`, `backups`, `voicemail`). One is written but not applied (`vz-ipsec-gcp`).
- Holds host tooling that is not OpenTofu: `stir/` (certificate endpoint, signing and verify deploy scripts) and `vz-ipsec/` (on-box gateway config).
- Holds three plan documents. Only parts of them describe what exists.
- **Does not manage the VoIP fleet.** VMs, load balancers, static IPs, subnets and almost all firewall rules were built by hand with `gcloud`. The inventory is in `docs/agents/GCP.md`.

**Key files**

| Path | What it is | State |
|---|---|---|
| `infra/monitoring/` | Uptime checks, alert policies, notification channels, uptime-prober firewall rules. `infra/monitoring/SLOS.md` holds the alerting SLOs. | LIVE. State prefix `voip-monitoring`. |
| `infra/backups/` | Bucket `gs://revup-db-backups` and the daily disk-snapshot schedule for `services`. | LIVE. Prefix `voip-backups`. |
| `infra/voicemail/` | KMS key rings, bucket `gs://voip-voicemail`, service account `vm-api`, audit logs. | LIVE. Prefix `voip-voicemail`. |
| `infra/vz-ipsec-gcp/` | OpenTofu definition of the Verizon IPsec objects built by hand 2026-10-30. 54 `import` blocks. | Written, **not applied**. Prefix `voip-vz-ipsec`. Import waits for Verizon acceptance. |
| `infra/vz-ipsec/` | strongSwan gateway stack for the six `{zone}-vz-gw-{a,b}` VMs, installed by `install.sh`. Not OpenTofu, not Docker. | Built; gateways are dark. |
| `infra/stir/` | STIR/SHAKEN: Caddy config and public certificate chain for the x5u endpoint, SBC signing and verify deploy scripts, trust-bundle refresh scripts, self-tests. | LIVE (signing, x5u, trust bundle). Verify is dark. |
| `infra/replica/` | 2026-06 procedure for a sandbox read replica. | Historical. Do not run on production. |
| `infra/OPENTOFU_PLAN.md` | Blueprint for bringing the fleet under OpenTofu. | Mixed: §18, §19, §20 record what exists; the rest is a plan. |
| `infra/INFRASTRUCTURE_PLAN.md` | Earlier, shorter OpenTofu + Ansible plan. | Superseded by `OPENTOFU_PLAN.md`. |
| `infra/WEST_ZONE_BUILDOUT.md` | Record of the West zone build with `gcloud` (2026-06/07). | Historical. Its pending steps were completed; West is LIVE. |

**Commands**

Agents run none of these. The owner runs them from a workstation, one line each.

- Plan a root: `cd infra/<root> && tofu init && tofu plan`
- Apply: `tofu apply` (only after the plan shows what the root's README says to expect)
- Offline checks an agent may run locally (no cloud calls):
  - `python3 infra/monitoring/test_revup_alert_extractors.py`
  - `python3 infra/vz-ipsec-gcp/check_ids.py`
  - `bash infra/vz-ipsec/check.sh --local`
  - `bash infra/stir/trust_bundle_selftest.sh`

**Rules**

- **Agents never run `tofu`, `terraform` or `gcloud`.** Deliver the `.tf` change plus the exact commands and the plan summary the owner should see.
- **Never run `tofu destroy`**, in any root. Buckets, KMS keys, static IPs and gateway VMs cannot be recreated as they were. `prevent_destroy` is set on them; do not remove it.
- **A plan that shows a change or destroy you did not intend means the code and GCP disagree.** Fix the code to match GCP. Never let OpenTofu "fix" a live resource.
- **The project is shared with other teams.** Do not add IAM bindings, touch the default compute service account, or manage a network, subnet, NAT router or firewall rule that these roots do not already own, without the owner's explicit OK.
- **No secrets in `.tf`, state or `terraform.tfvars.example`.** Real `*.tfvars` files are git-ignored. Secrets live in each VM's `/opt/revup/.env` and `/opt/revup/secrets/`.
- **`infra/monitoring`: set `pubsub_notification_channel_ids` before every apply.** Left empty, the apply detaches the shared Pub/Sub channel from every policy.
- **Each root has its own state prefix.** Do not move resources between roots without `tofu state mv`.
- **Keep the certificate files in `infra/stir/` public-only.** The STI private key is never in git.

**Read next**

- What exists in GCP → `docs/agents/GCP.md`
- What each alert policy does → `docs/agents/OBSERVABILITY.md`, `infra/monitoring/README.md`
- Voicemail GCP setup → `docs/runbooks/VOICEMAIL_GCP_SETUP.md`
- Verizon gateways → `infra/vz-ipsec/README.md`, `docs/runbooks/VERIZON_GATEWAY_RUNBOOK.md`
- STIR operations → [STIR tooling](#stir-tooling) below, `docs/STIR_TRUST_BUNDLE_RUNBOOK.md`

---

## OpenTofu roots

All state is in the bucket `gs://revup-tofu-state` (GCS, versioned), one prefix per root (`backend.tf` in each).

| Root | Owns | Does not own | Operator doc |
|---|---|---|---|
| `monitoring` | 3 uptime checks (SIP VIP tcp/5060, API `/health`, UI https), VM-down, disk, memory, CPU policies over `var.instances` (22 VMs), 6 SBC failover log policies (`sbc_failover.tf`), the `revup-alert` log-match policy, email/PagerDuty/SMS channels, firewall rules `voip-uptime-sip` and `voip-uptime-web` | The Slack and Pub/Sub channels (attached by id), every other firewall rule | `infra/monitoring/README.md` |
| `backups` | `gs://revup-db-backups`, bucket IAM for the services VM's service account, snapshot schedule `revup-services-daily-snapshot` | The backup jobs themselves (`scripts/backup/`) | `infra/backups/README.md`, `docs/runbooks/DB_RESTORE_RUNBOOK.md` |
| `voicemail` | Key rings `voicemail-prod` and `voicemail-bucket`, bucket `gs://voip-voicemail`, service account `vm-api`, custom role `voicemailKeyLifecycle`, KMS and GCS data-access audit logs | The per-customer keys `vm-cust-<id>`: the API creates them at runtime | `infra/voicemail/README.md`, `docs/runbooks/VOICEMAIL_GCP_SETUP.md` |
| `vz-ipsec-gcp` | 9 reserved IPs, 3 `/28` subnets, 6 gateway VMs with their forwarding rules and groups, 3 next-hop ILBs, 3 SBC `.251` backends and rules, 3 firewall rules | The `vz-{zone}` tags on SBC and FS VMs, the existing SBC groups and health checks (data sources only), the Verizon-prefix routes and firewall rules (commented stubs in `verizon_prefixes.tf`) | `infra/vz-ipsec-gcp/README.md` |

Things to know before editing a root:

- **`monitoring`**: `var.instances` and `var.sbc_failover_pairs` in `variables.tf` carry VM and load-balancer names. Keep them equal to `docs/agents/GCP.md`. Add a new VM to `instances` only after the VM exists, or VM-down pages falsely.
- **`monitoring`**: the SBC failover policies match health-check transition logs. They see nothing unless health-check logging is enabled on each zone's check (commands in the `sbc_failover.tf` header).
- **`voicemail`**: `google_project_iam_audit_config` is authoritative per service. Another root that manages audit config for `cloudkms` or `storage` would fight it.
- **`voicemail`**: KMS key rings and keys can never be deleted in GCP. Destroying the bucket key would make every stored voicemail unreadable.
- **`backups`**: do not point `backup_writer_service_account` at `vm-api`. The `voicemail` root already grants that binding.
- **`vz-ipsec-gcp`**: the only acceptable first plan is `54 to import, 0 to add, 0 to change, 0 to destroy`. Anything else: stop, do not apply.

Whether each root's latest code has been applied cannot be seen from the repo. As of the 2026-11-03 window the `monitoring` change that adds the six gateways to `var.instances` and the `vz-ipsec-gcp` import were both still owner to-dos (`docs/runbooks/MAINTENANCE_2026-11-03.md`, "What does not change").

## Planned, not built

`infra/OPENTOFU_PLAN.md` describes these. None of the code exists in the tree.

| Item | Plan section |
|---|---|
| Root module plus `voip-region` module (per-region VMs, NLB, ILB) | §4, §5 |
| `firewall` module (VPC-wide rules) | §6 |
| `global-lb` module | §14. Will not be built as written: GCP has no global passthrough NLB for UDP. |
| Import of the existing fleet (East, West, Central) | §7 |
| Ansible layer (`.env` templating, deploys) | §12 |
| OpenTofu in CI | §9. CI must not hold cloud credentials (`CLAUDE.md`, CI rules). |

## Which document to trust

| Document | Use it for | Do not use it for |
|---|---|---|
| `docs/agents/GCP.md` | Current inventory, IPs, load balancers, rules | |
| `infra/OPENTOFU_PLAN.md` §18 | As-built names of the SBC failover groups, backends and signaling ILBs (2026-08-27) | |
| `infra/OPENTOFU_PLAN.md` §19 | As-built record of the FS-2 hot standby (2026-08-31) | |
| `infra/OPENTOFU_PLAN.md` §20 | The four standalone roots | |
| `infra/OPENTOFU_PLAN.md` §1 to §17 | The intended module design | The directory layout (it shows a workstation path and files that do not exist), the `global-lb` section, any statement that Ansible or the modules exist |
| `infra/INFRASTRUCTURE_PLAN.md` | History only | Anything current. Last changed 2026-07-28. |
| `infra/WEST_ZONE_BUILDOUT.md` | The `gcloud` commands used for West, as a pattern for a new zone | Current state. It still lists the replica, validation and cutover as pending, and its load balancer has a TCP :5060 health check that was replaced by HTTP :8080 `/healthz` with failover backends on 2026-08-26. |
| `infra/replica/README.md` | History only | Production. See the status note at its top. |
| `infra/monitoring/SLOS.md` | The alerting SLOs (99.95% monthly inbound-call availability) | The availability design target (99.999%). They are different numbers with different meanings. |

## STIR tooling

`infra/stir/`. Background: `docker/kamailio/CLAUDE.md` §8.13 and §8.14, `docs/STIR_SHAKEN_IMPLEMENTATION_PLAN.md`.

| File | What it does | Runs on | Changes state? |
|---|---|---|---|
| `Caddyfile` | Serves exactly three certificate paths on `fs-cert.granitevoip.com`: `/stir/8052-2026.pem` (our chain), `/stir/sti-pa-trust-bundle.pem` and `/stir/sti-pa-crl.pem` (STI-PA list and CRL for our own SBCs), plus `/healthz`. Everything else is 404. | `services` (container `x5u-caddy`, `docker-compose.x5u.yml`) | |
| `granite-shaken-8052-x5u.pem` | Public certificate chain (leaf SPC 8052 + intermediate). No private key. Expires 2027-05-08. | served by Caddy | |
| `.env.x5u.example` | The two variables the x5u compose reads (`X5U_DOMAIN`, `X5U_ACME_EMAIL`). | `services` | |
| `README-x5u.md` | How the endpoint is deployed, trusted and rotated. | | |
| `deploy-sbc-signing.sh` | Wires the signing key mount and sets `STIR_SHAKEN_SIGN` on one SBC. `--enable`, `--disable`, `--status`. Refuses to enable unless the key matches the served certificate. | each SBC, as root | **Yes.** Recreates Kamailio. `--status` is read-only. |
| `deploy-sbc-verify.sh` | Wires the trust-bundle mount and sets inbound verify on one SBC. Verify never rejects a call. | each SBC, as root | **Yes.** Recreates Kamailio. |
| `refresh-stir-trust-bundle.sh` | Fetches the STI-PA trusted-CA list, validates it, publishes it to `/var/lib/stir/`. | `services`, cron | Yes: replaces the published bundle atomically. |
| `refresh-sbc-trust-bundle.sh` | Pulls the published bundle onto an SBC into `/opt/revup/secrets/stir-ca/`. `--fetch`, `--check` and `--status` change nothing. | each SBC, cron | Yes with `--install`. |
| `stir-trust-lib.sh` | Validation gates shared by the two refresh scripts. Sourced, never executed. | | |
| `sti-pa-calist-signer.crt`, `sti-pa-crl-signer.crt` | Pinned public STI-PA signer certificates the gates verify against. | | |
| `trust_bundle_selftest.sh` | Synthetic end-to-end test of the refresh scripts. Local, no root, no network beyond loopback. | local | No. |
| `verify_selftest.sh`, `secsipid_verify_driver.c`, `make_passport.py` | Self-test of the inbound verify engine against a synthetic certificate authority. | local (Docker) | No. |

- A Kamailio recreate must keep the key overlay (`docker-compose.stir-key.yml`) and, when verify is wired, `docker-compose.stir-cafile.yml` (Gotcha 15, `docs/agents/DEPLOY.md`).
- The trust bundle is mounted as a **directory**. A single-file mount would pin the old file after each refresh (`docker-compose.stir-cafile.yml` header).
- Signing fails open: a missing key means calls go out unsigned, not rejected.
- Certificate renewal is due about 2027-04-01. Rotation steps are in the `docker-compose.x5u.yml` header.

## Verizon gateway stack

`infra/vz-ipsec/`. State: code complete; no tunnel is configured anywhere. Whether `install.sh` has been run on each gateway is not recorded in the repo (the 2026-11-03 runbook left it for later).

| File | What it is |
|---|---|
| `install.sh` | Idempotent installer, run as root on a gateway after `git pull`. `--render-only` renders without installing. |
| `check.sh` | Static checks anywhere (`--local`); full checks on a gateway. |
| `env.example`, `examples/central-vz-gw-a.env` | The per-gateway `.env` contract. It holds no secret. |
| `templates/` | swanctl, charon, nftables, systemd-networkd and chrony templates. |
| `vz-routes.sh`, `vz-healthd.py`, `vz-status.sh`, `vz-drain.sh` | Routes, the `:8081/healthz` service, status screen, drain. |
| `systemd/`, `sysctl.d/`, `modprobe.d/` | Units and kernel settings. `modprobe.d` blocks conntrack on purpose. |

- **No Docker and no conntrack on a gateway.** Either breaks the stateless NAT.
- The pre-shared key is typed on the gateway into `/etc/swanctl/conf.d/secrets.conf`. It never enters git, `.env` or OpenTofu.

## History

- 2026-06/07: West and Central built by hand (`WEST_ZONE_BUILDOUT.md`).
- 2026-08-27, 2026-08-31: SBC and FS HA built by hand; recorded in `OPENTOFU_PLAN.md` §18 and §19.
- 2026-10-23: encrypted voicemail merged; `infra/voicemail` is its GCP root.
- 2026-10-30: Verizon objects built by hand; `infra/vz-ipsec-gcp` written for a later import.
- 2026-12-22: READMEs corrected (workstation paths, VM count, heplify port note, sandbox replica marked historical).
