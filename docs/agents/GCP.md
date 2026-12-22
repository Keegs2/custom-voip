# GCP production topology

Where every production VM, IP and load balancer lives in GCP, and the rules for working near them.

## Start here

**What it is**

- Project `rugged-night-193017`, one VPC (`default`), three zones: East `us-east1-b`, West `us-west1-b`, Central `us-central1-b`. All three LIVE since 2026-07-23.
- Each zone is a full call stack: 2 SBCs (active/standby), 2 FreeSWITCH (FS-1 active, FS-2 hot standby), 1 local PostgreSQL replica. Calls never cross zones.
- East also holds the only PostgreSQL primary, the API, the UI, Homer and the metrics store (VM `services`).
- 16 production VMs (6 East, 5 West, 5 Central), plus 6 Verizon IPsec gateways (dark) and the banked `west-loadtest`.
- The project is **shared** with other teams. Their resources sit beside ours.
- The fleet is hand-built with `gcloud`. Only four small OpenTofu roots exist (see [Infrastructure as code](#infrastructure-as-code)).

**Key files**

| Path | What it is |
|---|---|
| `PRODUCTION_ARCHITECTURE.md` | Long-form reference. §2 inventory, §3 network. Last verified against production 2026-09-04. |
| `GCP_DEPLOYMENT_PLAN.md` | Zone bring-up record and `.env` matrices. Partly historical. |
| `infra/CLAUDE.md` | Guide to `infra/`: OpenTofu roots, STIR tooling, Verizon gateway stack. |
| `infra/vz-ipsec-gcp/locals.tf` | As-built names and IPs of the Verizon IPsec objects. |
| `infra/monitoring/variables.tf` | VM names and load-balancer names the alert policies use. |
| `docker/homer/scripts/ip-alias.lua` | IP → node name map for SIP ladders. Must match this guide. |
| `docs/SBC_ACTIVE_STANDBY_RUNBOOK.md` | Operating the SBC failover pair (drills, rollback). |
| `docs/FS_MEDIA_HA_RUNBOOK.md` | Operating the FS-1/FS-2 pair. |
| `docs/VERIZON_IPSEC_TRUNKS_PLAN.md` | Verizon IPsec design and as-built record (§4.1). |

**Commands**

Agents run none. The owner runs every `gcloud`, `tofu` and `ssh` command. Read-only checks the owner uses (workstation, one line each):

- SBC pair health, East: `gcloud compute backend-services get-health sbc-backend --region=us-east1 --project=rugged-night-193017`
- West / Central: same with `west-sbc-backend --region=us-west1` / `central-sbc-backend --region=us-central1`.
- Signaling ILB, East: `gcloud compute backend-services get-health sbc-signaling-backend --region=us-east1 --project=rugged-night-193017`

**Rules**

- **Never run `gcloud`, `tofu`, `terraform` or `ssh`, and never change anything in GCP.** The owner does all of it.
- **Never change a shared resource** without the owner's explicit OK: IAM, the default compute service account, firewall rules, buckets, networks, the Cloud NAT router. Other teams depend on them.
- **Deliver files plus commands.** Hand the owner repo files and a complete list of single-line, paste-ready commands, per VM, in order, each with its expected output.
- **Every VM that sends or receives SIP or RTP must bypass Cloud NAT**: a subnet excluded from the NAT router, or the `bypass-vpn` tag. Otherwise carriers drop the traffic ([why](#cloud-nat-breaks-voip)).
- **Never run `tofu destroy`.** VMs, static IPs, KMS keys and buckets cannot be recreated with the same identity.
- **Secrets are never in GCP config, OpenTofu or git.** They live in each VM's `/opt/revup/.env` and `/opt/revup/secrets/` ([ENVIRONMENT.md](ENVIRONMENT.md)).
- **There is no staging and no lab.** The owner validates on these VMs in a maintenance window.
- **When an IP or VM changes, update this guide, `docker/homer/scripts/ip-alias.lua` and `infra/monitoring/variables.tf` in the same PR.**

**Read next**

- Deploying to these VMs → [DEPLOY.md](DEPLOY.md)
- Per-VM environment variables → [ENVIRONMENT.md](ENVIRONMENT.md)
- Alerts and dashboards → [OBSERVABILITY.md](OBSERVABILITY.md)
- Adding a VM or a zone → [Placement rules](#placement-rules-for-any-new-vm), then `GCP_DEPLOYMENT_PLAN.md`
- OpenTofu work → `infra/CLAUDE.md`

---

## Inventory

Source: `PRODUCTION_ARCHITECTURE.md` §2 (last verified against production 2026-09-04) plus the Verizon as-built record of 2026-10-30 (`infra/vz-ipsec-gcp/locals.tf`). Nothing in this repo can confirm live GCP state; treat a mismatch with GCP as a doc bug and report it.

East VM names are legacy (`poc-custom-voip`, `kam-g2`, `fs-media-v2`). West and Central follow `{zone}-sbc-N`, `{zone}-fs[-2]`, `{zone}-db`.

### East: us-east1-b

| VM | Role | Machine type | Internal IP | External IP | Subnet | Tags |
|---|---|---|---|---|---|---|
| `poc-custom-voip` | SBC-1 (primary) | n2-standard-4 | 10.142.0.100 | 34.74.71.32 | default | bypass-vpn, custom-voip, lb-health-check, voip-sbc, vz-east |
| `kam-g2` | SBC-2 (standby) | e2-standard-4 | 10.142.0.101 | 35.243.136.35 | default | bypass-vpn, lb-health-check, voip-sbc, vz-east |
| `fs-media-v2` | FS-1 (active) + Redis | e2-standard-8 | 192.168.10.2 | 34.139.119.135 | voip-media | bypass-vpn, voip-media, vz-east |
| `east-fs-2` | FS-2 (hot standby) + Redis | e2-standard-8 | 192.168.10.3 | 35.196.226.123 | voip-media | bypass-vpn, voip-media, vz-east |
| `services` | PG primary, PgBouncer, API, UI, Homer, VictoriaMetrics, x5u | e2-highmem-4 (32 GB, since 2026-09-02) | 10.142.0.103 | 34.26.57.37 | default | lb-health-check, voip-services |
| `east-db-standby` | PG hot standby (zone us-east1-**c**) | e2-standard-4 | 10.142.0.87 | none | default | bypass-vpn, voip-db-standby |
| `east-vz-gw-a` | Verizon IPsec gateway A (dark) | n2-standard-2 | 192.168.11.2 | none (IKE 35.231.206.85) | vz-ipsec-east | bypass-vpn, vz-ipsec |
| `east-vz-gw-b` | Verizon IPsec gateway B (dark, us-east1-**c**) | n2-standard-2 | 192.168.11.3 | none (IKE 34.26.69.151) | vz-ipsec-east | bypass-vpn, vz-ipsec |

### West: us-west1-b

| VM | Role | Machine type | Internal IP | External IP | Subnet | Tags |
|---|---|---|---|---|---|---|
| `west-sbc-1` | SBC-1 (primary) | e2-standard-4 | 10.138.0.100 | 8.229.41.59 | default | bypass-vpn, lb-health-check, voip-sbc, vz-west |
| `west-sbc-2` | SBC-2 (standby) | e2-standard-4 | 10.138.0.101 | 136.117.230.166 | default | bypass-vpn, lb-health-check, voip-sbc, vz-west |
| `west-fs` | FS-1 (active) + Redis | e2-standard-8 | 192.168.20.2 | 8.229.177.165 | voip-media-west | bypass-vpn, voip-media, vz-west |
| `west-fs-2` | FS-2 (hot standby) + Redis | e2-standard-8 | 192.168.20.3 | 35.197.95.171 | voip-media-west | bypass-vpn, voip-media, vz-west |
| `west-db` | PG replica + PgBouncer | e2-standard-4 | 10.138.0.2 | 136.118.180.103 | default | bypass-vpn, voip-db-standby |
| `west-vz-gw-a` | Verizon IPsec gateway A (dark) | n2-standard-2 | 192.168.21.2 | none (IKE 8.231.131.118) | vz-ipsec-west | bypass-vpn, vz-ipsec |
| `west-vz-gw-b` | Verizon IPsec gateway B (dark, us-west1-**c**) | n2-standard-2 | 192.168.21.3 | none (IKE 136.66.170.29) | vz-ipsec-west | bypass-vpn, vz-ipsec |
| `west-loadtest` | SIPp load generator. Banked, not production, not monitored. | e2-standard-4 | 10.138.0.3 | 104.198.3.25 | default | bypass-vpn, voip-loadtest |

### Central: us-central1-b

| VM | Role | Machine type | Internal IP | External IP | Subnet | Tags |
|---|---|---|---|---|---|---|
| `central-sbc-1` | SBC-1 (primary) | e2-standard-4 | 10.128.0.100 | 34.41.188.100 | default | bypass-vpn, lb-health-check, voip-sbc, vz-central |
| `central-sbc-2` | SBC-2 (standby) | e2-standard-4 | 10.128.0.101 | 35.184.151.64 | default | bypass-vpn, lb-health-check, voip-sbc, vz-central |
| `central-fs` | FS-1 (active) + Redis | e2-standard-8 | 192.168.30.2 | 35.253.103.114 | voip-media-central | bypass-vpn, voip-media, vz-central |
| `central-fs-2` | FS-2 (hot standby) + Redis | e2-standard-8 | 192.168.30.3 | 34.63.100.161 | voip-media-central | bypass-vpn, voip-media, vz-central |
| `central-db` | PG replica + PgBouncer | e2-standard-4 | 10.128.0.2 | 34.69.170.41 (ephemeral) | default | bypass-vpn, voip-db-standby |
| `central-vz-gw-a` | Verizon IPsec gateway A (dark, us-central1-**a**) | n2-standard-2 | 192.168.31.4 | none (IKE 34.68.252.50) | vz-ipsec-central | bypass-vpn, vz-ipsec |
| `central-vz-gw-b` | Verizon IPsec gateway B (dark, us-central1-**f**) | n2-standard-2 | 192.168.31.5 | none (IKE 34.171.191.175) | vz-ipsec-central | bypass-vpn, vz-ipsec |

Notes on the tables:

- FS-2 VMs are machine-image clones of their FS-1.
- `central-db`: its reserved external IP `136.112.210.141` detached in a 2026-09-01 stop/start. The VM runs on an ephemeral IP. Open item (`PRODUCTION_ARCHITECTURE.md` §12 #1).
- The `vz-{zone}` tags on SBCs and FS were added 2026-10-30. They scope the future Verizon routes to one zone (`infra/vz-ipsec-gcp/README.md`). `PRODUCTION_ARCHITECTURE.md` §2 predates them.
- "Primary" and "active" describe the normal state. Which SBC or FS is serving right now is decided by health checks, not by config.

## Subnets

| Subnet | CIDR | Region | Holds | Cloud NAT |
|---|---|---|---|---|
| `default` | 10.142.0.0/20 | us-east1 | East SBCs, `services`, `east-db-standby` | in the NAT router; VoIP VMs escape with `bypass-vpn` |
| `default` | 10.138.0.0/20 | us-west1 | West SBCs, `west-db`, `west-loadtest` | same |
| `default` | 10.128.0.0/20 | us-central1 | Central SBCs, `central-db` | same |
| `voip-media` | 192.168.10.0/24 | us-east1 | East FS-1, FS-2 | excluded |
| `voip-media-west` | 192.168.20.0/24 | us-west1 | West FS-1, FS-2 | excluded |
| `voip-media-central` | 192.168.30.0/24 | us-central1 | Central FS-1, FS-2 | excluded |
| `vz-ipsec-east` | 192.168.11.0/28 | us-east1 | Verizon gateways + next-hop ILB | excluded; Private Google Access on |
| `vz-ipsec-west` | 192.168.21.0/28 | us-west1 | same | excluded |
| `vz-ipsec-central` | 192.168.31.0/28 | us-central1 | same | excluded |

## Load balancers and VIPs

Each zone has two passthrough load balancers over the same two SBC groups. They share one health check and one failover policy, so both flip together.

| | East | West | Central |
|---|---|---|---|
| External NLB VIP (carrier inbound, :5060 UDP+TCP) | 34.24.133.82 | 35.252.214.40 | 35.253.133.230 |
| Forwarding rules | `sbc-vip-udp`, `sbc-vip-tcp` | `west-sbc-vip-udp`, `-tcp` | `central-sbc-vip-udp`, `-tcp` |
| Backend service | `sbc-backend` | `west-sbc-backend` | `central-sbc-backend` |
| Primary group (SBC-1) | `sbc-group` | `west-sbc-group` | `central-sbc-group` |
| Standby group (SBC-2) | `sbc-standby-group` | `west-sbc-standby-group` | `central-sbc-standby-group` |
| Health check (HTTP :8080 `/healthz`, 5 s, threshold 2) | `east-sbc-fs-aware-hc` | `west-sbc-healthz-hc` | `central-sbc-fs-aware-hc` |
| Internal signaling ILB VIP (FS → active SBC) | 10.142.0.250 | 10.138.0.250 | 10.128.0.250 |
| Signaling backend / forwarding rule | `sbc-signaling-backend` / `sbc-signaling-fwd` | `west-sbc-signaling-backend` / `-fwd` | `central-sbc-signaling-backend` / `-fwd` |
| SBC Verizon VIP (dark) | 10.142.0.251, `sbc-verizon-fwd` | 10.138.0.251, `west-sbc-verizon-fwd` | 10.128.0.251, `central-sbc-verizon-fwd` |

Names are from `infra/monitoring/variables.tf` and `infra/OPENTOFU_PLAN.md` §18 (as-built 2026-08-27).

- **Failover policy** (all planes): `failover-ratio=0`, `drop-traffic-if-unhealthy`, `no-connection-drain-on-failover`. Detection takes about 10 to 12 s. Failback is automatic.
- **Health probes are addressed to the VIP**, not the VM. Kamailio therefore binds :8080 on the external VIP and the signaling VIP. Before those binds (before 2026-08-26) the checks never passed and the zones ran fail-open unnoticed.
- **The external VIP is inbound only.** FreeSWITCH must never send to it: a passthrough NLB replies from the SBC's own IP, and FS rejects the reply. FS targets the signaling ILB VIP (`SBC_PROXY_IP`), with SBC-1's direct IP as fallback.
- **No global load balancer.** GCP has no global passthrough NLB for UDP. Carriers hold all three VIPs and spread calls themselves.
- **No DNS steering.** It is planned, not built (`docs/INFOBLOX_DTC_CRAG_DNS_ASK.md`). There is no SIP-facing DNS record or policy in this repo. The only DNS name the platform serves is `fs-cert.granitevoip.com` → 34.26.57.37 (STIR certificate endpoint).

What the SBC does with these VIPs (Record-Route, drain, in-dialog routing) is in `docker/kamailio/CLAUDE.md`.

## Static IPs

- One reserved external IP per VM, named `{node}-ip` (for example `west-fs-2-ip`).
- FS-2 internal IPs are reserved as `{zone}-fs-2-internal` (192.168.x.3).
- External VIPs: `sbc-vip`, `west-sbc-vip`, `central-sbc-vip`. Internal signaling VIPs: the `.250` address per zone.
- Verizon (reserved 2026-10-30): `{zone}-vz-ike-a`, `{zone}-vz-ike-b`, `{zone}-vz-sip`. The `-sip` addresses are **never attached** to anything.
- Carriers whitelist the three VIPs and the six SBC public IPs. Changing any of them needs a carrier change first.

## Firewall

Rules are VPC-wide and select VMs by tag. This table is from `PRODUCTION_ARCHITECTURE.md` §3.6 (audited 2026-08) plus `infra/vz-ipsec-gcp/main.tf`. The live rules are in GCP only; the owner must confirm before any change.

| Rule | Source | Ports | Target tag |
|---|---|---|---|
| `voip-sip-inbound` | Bandwidth ranges 67.231.0.0/16, 216.82.224.0/19 | udp/tcp 5060 | voip-sbc |
| `allow-sinch-sip` | Sinch origination and termination IPs | udp/tcp 5060 | voip-sbc |
| `allow-hc-sbc-healthz` | 209.85.152.0/22, 209.85.204.0/22, 35.191.0.0/16 | tcp 8080 | voip-sbc |
| `voip-rtp` | 0.0.0.0/0 | udp 16384-49151 | voip-media |
| `voip-internal` | zone and media subnets | tcp/udp/icmp | all voip tags |
| `voip-pg-replication` | replica VM IPs | tcp 5432 | voip-services |
| `allow-vmagent-remote-write` | West and Central subnets | tcp 8428 | voip-services |
| `allow-ops-agent` | CRAG backend and console hosts | tcp 8710 | all voip tags |
| UI and API (`voip-web-admin` and the public portal rule) | internet and office ranges | tcp 8080, 8443, 8088 | voip-services |
| x5u public | 0.0.0.0/0 | tcp 80, 443 | voip-services |
| `voip-uptime-sip`, `voip-uptime-web` | Google uptime prober IPs | probed ports only | managed by `infra/monitoring/main.tf` |
| `allow-ssh-iap` | 35.235.240.0/20 | tcp 22 | all |
| `vz-ipsec-allow-iap-ssh` | 35.235.240.0/20 | tcp 22 | vz-ipsec |
| `vz-ipsec-allow-hc` | 35.191.0.0/16, 130.211.0.0/22 | tcp 8081 | vz-ipsec |
| `vz-ipsec-allow-internal-fwd` | zone, media and vz-ipsec subnets | all | vz-ipsec |

Not built yet (need Verizon's addresses): `vz-ipsec-allow-ike`, `vz-allow-verizon-sip`, `vz-allow-verizon-rtp`.

What each tag does:

| Tag | Effect |
|---|---|
| `bypass-vpn` | Routing, not firewall. The VM reaches the internet from its own external IP instead of the VPN tunnel and Cloud NAT. |
| `voip-sbc`, `voip-media`, `voip-services`, `voip-db-standby` | Select the firewall rules above. |
| `lb-health-check` | Admits load-balancer health probes. Also used by another team's resources: scoping is an open item (`PRODUCTION_ARCHITECTURE.md` §12 #11). |
| `vz-east`, `vz-west`, `vz-central` | Scope the planned Verizon routes to one zone's SBCs and FS. |
| `vz-ipsec` | Verizon gateways. |
| `voip-loadtest` | `west-loadtest` only. |

SSH reaches VMs through IAP only. The Verizon gateways have no public IP at all.

## Placement rules for any new VM

### Cloud NAT breaks VoIP

- **What breaks:** Cloud NAT on the `default` subnet replaces a VM's own external IP with a NAT pool IP. The carrier sees a source IP that differs from the one in the SDP and drops all SIP and RTP.
- **How it was found (2026-04):** the shared Cloud NAT router `ted-auto-dialer-nat` rewrote the East media VM's 34.139.119.135 to a pool IP.
- **The rule:** every VM that sends or receives SIP or RTP sits on a subnet that is not in the NAT router's list, or carries `bypass-vpn`. FS VMs do both. SBCs use `bypass-vpn`.
- **Never add** a `voip-media*` or `vz-ipsec-*` subnet to Cloud NAT. The NAT router belongs to another team: do not edit it at all.

### Hairpin to own public IP

- **What breaks:** GCE cannot route a VM to its own public IP.
- **SBCs:** `docker/kamailio/entrypoint.sh` adds the NLB VIP, the signaling VIP and (Verizon mode) the `.251` VIP to `lo`, so Kamailio can listen on them and answer VIP-addressed health probes. Needs the `NET_ADMIN` capability.
- **FreeSWITCH: not active in the image.** `docker/freeswitch/entrypoint.sh` would add the VM's public IP to `lo`, but `docker/freeswitch/Dockerfile:382` starts the `freeswitch` binary directly (since commit `4cfccc8`, 2026-04-23) and no compose file overrides the entrypoint. The script is copied into the image and never run. Older docs say it runs. Whether any media VM has the address on `lo` by other means is unverified; ask the owner before relying on it.

### UDP idle timeout

- **What breaks:** GCE closes an idle UDP pinhole after 30 s.
- **What we do:** Kamailio probes carriers with OPTIONS every 5 s (`docker/kamailio/dispatcher.list`). FreeSWITCH sends RTP keepalives every 15 s (`rtp-keepalive-sec`).

### Checklist for a new SIP or RTP VM

1. Reserved static external and internal IP.
2. Subnet excluded from Cloud NAT, or the `bypass-vpn` tag.
3. The role tag (`voip-sbc` or `voip-media`) and, for SBCs, `lb-health-check`.
4. Its IPs added to `docker/homer/scripts/ip-alias.lua` and its name to `infra/monitoring/variables.tf` (`instances`).
5. The carriers told about any new public IP before traffic is sent from it.

## Database replication

| VM | Role | Stream source | Slot |
|---|---|---|---|
| `services` 10.142.0.103 | primary (PostgreSQL 16 + TimescaleDB, bare on the host) | | |
| `east-db-standby` 10.142.0.87 | hot standby for failover | `services` | `east_standby` |
| `west-db` 10.138.0.2 | West read replica | `services` | `west_standby` |
| `central-db` 10.128.0.2 | Central read replica | `services` | `central_standby` |

- Each zone's SBCs and FS read from the zone-local replica through a local PgBouncer on :6432. East reads the primary.
- **All writes go to the East primary through the API.**
- The old `sandbox_replica` slot is absent from the primary (verified 2026-09-04).
- After any incident on the primary, check `pg_replication_slots` for every standby. The `central_standby` slot was lost in the 2026-10-23 disk-full incident and `central-db` was re-cloned.
- Backups run on the primary to `gs://revup-db-backups` (`scripts/backup/README.md`).
- Detail: `docker/postgres/CLAUDE.md`, `docs/runbooks/DB_FAILOVER_RUNBOOK.md`, `docs/runbooks/DB_RESTORE_RUNBOOK.md`.

## Cross-zone traffic

Only these flows leave a zone. SIP and RTP never do.

| Flow | From | To |
|---|---|---|
| PostgreSQL streaming replication | replicas | `services` :5432 |
| SIP capture (HEP, UDP, fire-and-forget) | every SBC and FS | `services` 10.142.0.103:9060 |
| CDR and voicemail POSTs | every FS | East API on `services` |
| Metrics remote-write | every VM's vmagent | `services` :8428 |

Homer detail: `docker/homer/CLAUDE.md`. Metrics detail: [OBSERVABILITY.md](OBSERVABILITY.md).

## Verizon IPsec gateways

State: **dark**. Built by hand 2026-10-30. No tunnels, no routes, no traffic. The SBC side (Verizon mode in Kamailio) is deployed and switched off.

| | East | West | Central |
|---|---|---|---|
| Gateways | `east-vz-gw-a`, `-b` | `west-vz-gw-a`, `-b` | `central-vz-gw-a`, `-b` |
| Next-hop ILB `{zone}-vz-gw-ilb` (UDP, all ports, HTTP :8081 check) | 192.168.11.4 | 192.168.21.4 | 192.168.31.2 |
| In-tunnel SIP source IP `{zone}-vz-sip` (reserved, never attached) | 34.148.100.185 | 136.86.242.57 | 35.184.132.124 |
| SBC Verizon VIP | 10.142.0.251 | 10.138.0.251 | 10.128.0.251 |

- A gateway has no external IP. It owns its IKE address through a protocol-forwarding rule (`{zone}-vz-gw-{a,b}-fwd`).
- Gateways run strongSwan on plain Debian 12. **No Docker and no conntrack** on them: either would break the stateless NAT.
- The IPsec pre-shared key lives only in `/etc/swanctl/conf.d/secrets.conf` on each gateway.
- Still to build, once Verizon sends its addresses: the tagged routes and three firewall rules.
- On-box stack: `infra/vz-ipsec/README.md`. GCP objects: `infra/vz-ipsec-gcp/README.md`. Operations: `docs/runbooks/VERIZON_GATEWAY_RUNBOOK.md`.

## Infrastructure as code

| OpenTofu root | State prefix in `gs://revup-tofu-state` | State |
|---|---|---|
| `infra/monitoring` | `voip-monitoring` | LIVE |
| `infra/backups` | `voip-backups` | LIVE |
| `infra/voicemail` | `voip-voicemail` | LIVE |
| `infra/vz-ipsec-gcp` | `voip-vz-ipsec` | Written, not applied. Import-only, waiting for Verizon acceptance. |

- **Not under OpenTofu:** every VM, load balancer, static IP, subnet and firewall rule in the tables above (except the uptime-prober rules). They are `gcloud`-built.
- **Planned, not built:** the `voip-region`, `firewall` and `global-lb` modules and the import of the fleet (`infra/OPENTOFU_PLAN.md`). The Ansible layer in that plan does not exist either.
- Detail and safety rules: `infra/CLAUDE.md`.

## History

- 2026-04: Cloud NAT lesson; media VM moved to `voip-media`.
- 2026-07-23: West and Central go live.
- 2026-08-26/27: SBC active/standby and signaling ILBs, all zones.
- 2026-08-31: FS-2 hot standby, all zones. `allow-sinch-sip` added.
- 2026-09-01: `central-db` loses its reserved external IP.
- 2026-09-02: `services` resized to e2-highmem-4.
- 2026-10-30: Verizon IPsec gateways, subnets, ILBs and `.251` VIPs built dark.
