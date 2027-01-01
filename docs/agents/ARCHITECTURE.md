# Architecture

The whole platform on one page: what the parts are, where they run, and how a call and a piece of data move through them.

## Start here

**What it is**

- A carrier-grade voice platform built for Granite Telecommunications. Its core product is Remote Call Forwarding (RCF): a call to one of our numbers is forwarded to the customer's destination.
- It runs in Google Cloud in three zones: East (`us-east1-b`), West (`us-west1-b`) and Central (`us-central1-b`). All three carry live traffic.
- Each zone is a complete SIP and RTP stack. A call never crosses zones.
- The API, the web portal, SIP capture and the database primary exist only in East.

**The parts**

| Part | Software | Job | Code | Guide |
|---|---|---|---|---|
| SBC | Kamailio | Faces the carriers. Trust, rate limits, topology hiding, STIR signing, routing to FreeSWITCH and to carriers. | `docker/kamailio/` | `docker/kamailio/CLAUDE.md` |
| Media server | FreeSWITCH | Answers and bridges calls, relays audio, runs the call logic in Lua. | `docker/freeswitch/` | `docker/freeswitch/CLAUDE.md`, `docker/freeswitch/scripts/CLAUDE.md`, `docker/freeswitch/conf/CLAUDE.md` |
| API | FastAPI (Python) | Provisioning, CDR ingest, reporting, voicemail, IVR. Every write to the database goes through it. | `docker/api/` | `docker/api/CLAUDE.md`, `docker/api/src/CLAUDE.md` |
| Portal | React | Customer and staff web app. | `docker/ui/` | `docker/ui/CLAUDE.md` |
| Database | PostgreSQL + TimescaleDB + PgBouncer | Numbers, customers, trunks, CDRs. One primary, one replica per zone. | `docker/postgres/` | `docker/postgres/CLAUDE.md`, `docs/agents/DATABASE.md` |
| SIP capture | Homer 10 (heplify, ClickHouse, qryn, Grafana) | Stores every SIP message for troubleshooting. | `docker/homer/` | `docker/homer/CLAUDE.md` |
| Ops agent | Python sidecar on every VM | Carrier health, read-only NOC commands, maintenance verbs. | `docker/carrier-monitor/` | `docker/carrier-monitor/CLAUDE.md` |
| Metrics | VictoriaMetrics, vmagent, vmalert | Metrics and alert rules. | `docker/vmagent/`, `docker/vmalert/` | `docs/agents/OBSERVABILITY.md` |
| Infrastructure code | OpenTofu | Monitoring, backups and voicemail storage. The VM fleet itself is still managed by hand. | `infra/` | `infra/CLAUDE.md`, `docs/agents/GCP.md` |

**Read next**

| To understand | Read |
|---|---|
| How a call is routed, and every SIP lesson learned the hard way | `docs/agents/TELEPHONY.md` |
| The VMs, IPs and load balancers | `docs/agents/GCP.md` |
| What each product is and whether it is live | `docs/agents/PRODUCTS.md` |
| How a change is deployed | `docs/agents/DEPLOY.md` |

## One zone

```
Carriers (Bandwidth, Sinch)
        |   each carrier spreads calls across the three zone VIPs itself
        v
External load balancer (zone VIP, UDP/TCP 5060)
        |
   +----+----+
   |         |
 SBC-1     SBC-2        Kamailio. One is active, one is standby.
   |         |
   +----+----+
        |
   +----+----+
   |         |
  FS-1      FS-2        FreeSWITCH. FS-1 takes calls; FS-2 is a hot standby.
   |
   +--> zone PostgreSQL replica (number lookups, through a local PgBouncer)
   +--> East API (CDRs, voicemail deposits)
   +--> back out through the SBC to a carrier (the forwarded leg)
```

- **Inbound**: carrier → zone VIP → active SBC → FS-1 → Lua looks the number up → the product's handler runs.
- **Outbound leg**: FreeSWITCH picks a carrier trunk from the `carrier_trunks` table and sends the call back through the SBC, which signs it (STIR/SHAKEN) and relays it to the carrier.
- **On-net**: if the forward destination is another number we own, the call is delivered internally and never leaves through a carrier.

## High availability

| Layer | Design | Failover |
|---|---|---|
| Zones | Three independent zones. | A zone whose media layer is down fails its health check and answers SIP OPTIONS with 503; the carriers send calls to the other zones. |
| SBC | Active/standby pair per zone behind load-balancer failover groups. | About 10 to 12 seconds, decided only by health checks. Established calls are designed to survive; calls being set up during the flip are lost. |
| FreeSWITCH | FS-1 active, FS-2 hot standby, chosen by the SBC's dispatcher. | FS-1 is marked down after 3 failed probes at 5 second intervals. Calls on the dead node drop; new calls go to FS-2. |
| Database | East primary with a hot standby in another East zone, plus a replica per zone. | Zones keep routing from their local replica if East is unreachable. Writes need East. |

The design target is 99.999% availability. The alerting objective in `infra/monitoring/SLOS.md` is 99.95% monthly inbound-call availability. They are different numbers for different purposes: never present one as the other.

The SBC and FreeSWITCH failover drills were run but never logged, so treat the timings above as design behaviour until a logged drill records them (`PRODUCTION_ARCHITECTURE.md` §12).

## Where data lives

| Data | Written by | Stored in | Read by |
|---|---|---|---|
| Customers, numbers, trunks, flows | API (East) | PostgreSQL primary, replicated to every zone | FreeSWITCH and Kamailio from the zone replica; the portal through the API |
| Call records (CDRs) | FreeSWITCH posts to the API after each call | `cdrs` hypertable on the primary | Portal, reporting, the billing export |
| SIP messages | Every SBC and FreeSWITCH sends HEP to East | ClickHouse | Troubleshooting tools |
| Voicemail audio | FreeSWITCH deposits to the API | Encrypted objects in Cloud Storage, one KMS key per customer | Portal playback |
| Metrics | vmagent on each VM | VictoriaMetrics (East) | Grafana, alert rules |

What crosses zones: database replication, HEP capture, CDR and voicemail posts to the East API, and metrics. SIP and audio never do.

## Networking rules that shape the code

- Kamailio and FreeSWITCH run with host networking. The API, portal and Homer run on a Docker bridge network.
- PgBouncer runs on the host, not in Docker. The API reaches it as `host.docker.internal:6432`.
- FreeSWITCH never sends to the external load-balancer VIP. It sends to the zone's internal signaling VIP, which always leads to the active SBC.
- Every VM that sends or receives SIP or RTP must be outside Cloud NAT (its own subnet or the `bypass-vpn` tag). Cloud NAT rewrites the source address and carriers drop the traffic.

The reasons, and the implementation of each rule, are in `docs/agents/TELEPHONY.md` and `docs/agents/GCP.md`.

## Other reference documents

| Document | Use it for |
|---|---|
| `PRODUCTION_ARCHITECTURE.md` | The long-form master reference: inventory, per-layer design, the drift register (§12). Check its "last verified" date. |
| `GCP_DEPLOYMENT_PLAN.md` | How a zone was brought up. Historical procedure plus per-VM values. |
| `docs/README.md` | Index of every design doc, contract, runbook and plan with its status. |
