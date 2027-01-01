# Granite CRAG voice platform: agent guide

This is the entry point for every coding agent. `AGENTS.md` and `GEMINI.md` are symlinks to this file. Read this page fully, then the guides it points to for your task. A human overview is in `README.md`, and a first-day walkthrough in `CONTRIBUTING.md`.

## What this is

- A production, carrier-grade voice platform for Granite Telecommunications. The core product is Remote Call Forwarding (RCF).
- It runs in Google Cloud in three zones (East, West, Central), all live. Each zone handles its own calls end to end.
- `RCF-V1` is the production branch and the default branch. The repository is public.
- One owner builds, deploys and operates it. Agents write code, docs and command lists; the owner runs everything that touches production.

## Rules that are never broken

| # | Rule | Why |
|---|---|---|
| 1 | Never run `gcloud`, `tofu`, `terraform` or `ssh`, and never change GCP or a VM. Deliver repo files plus complete, single-line, paste-ready commands per VM, in order, with the expected output. | The owner runs every production command. The GCP project is shared with other teams. |
| 2 | Never propose deleting or reconfiguring a shared GCP resource (IAM, the default service account, firewall rules, buckets, networks) without the owner's explicit OK for that change. | Other teams' systems live in the same project. |
| 3 | Do not push, merge or deploy until the owner says so. Open every PR against `RCF-V1`, never stacked on another branch. | The owner tests first and deploys by hand. |
| 4 | Never commit a secret, and never name another team's internal hostnames or vendors. | The repository is public. Secrets live only in each VM's `/opt/revup/.env` and `/opt/revup/secrets/`. |
| 5 | A new feature ships behind a flag that defaults off, and off behaves exactly as before. | There is no staging. Off-by-default is the safety net. |
| 6 | Any change to the billing export (new columns, new `product_type` values, changed hangup causes) is opt-in, default off, byte-identical when off, and flagged to the owner. | The billing system reads that file. |
| 7 | A customer never sees rates, costs, exact durations or routing internals. | Product rule, enforced in `docker/api/src/services/tenant_redaction.py`. |
| 8 | Tests must actually run. A skipped test did not run. | Database and Lua tests skip silently when a tool is missing. |
| 9 | Never rewrite files in the main checkout. Work in a worktree under `.claude/worktrees/`. | The main checkout holds the owner's uncommitted work. |
| 10 | Never pass `--remove-orphans` to any `docker compose` command, on any VM. | On the services VM it deletes the container that serves our STIR/SHAKEN certificate, or the whole services stack. Carriers then cannot verify our signed calls. Gotcha 19 in `docs/agents/GOTCHAS.md`. |
| 11 | Say what is live, dark, planned or retired exactly. Never claim "100% signed" or quote the design target as a measured number. | Statements from these docs reach customers. |

## Find your guide

Read the guide for your task before you change anything. Each one opens with a short "Start here" block.

| Your task | Read |
|---|---|
| Understand the system | `docs/agents/ARCHITECTURE.md` |
| Know what each product is and whether it is live | `docs/agents/PRODUCTS.md` |
| Anything about SIP, call routing, carriers, STIR, failover | `docs/agents/TELEPHONY.md` |
| Run the system or one part of it on your machine | `docs/agents/LOCAL_DEV.md` |
| Run the tests, or understand CI | `docs/agents/TESTING.md` |
| Branch, commit, open a PR | `docs/agents/GIT.md` |
| Write code in any component | `docs/agents/CODING.md` |
| Schema, migrations, replication | `docs/agents/DATABASE.md` |
| VMs, IPs, load balancers, infrastructure code | `docs/agents/GCP.md` |
| Prepare a deploy or a maintenance plan | `docs/agents/DEPLOY.md` |
| An environment variable | `docs/agents/ENVIRONMENT.md` |
| Metrics, alerts, SIP capture | `docs/agents/OBSERVABILITY.md` |
| Avoid a mistake that has already happened | `docs/agents/GOTCHAS.md` |
| Find a design doc, contract or runbook | `docs/README.md` |
| Write or edit one of these guides | `docs/agents/STYLE.md` |

## Repository map

| Path | What it holds | Guide |
|---|---|---|
| `docker/kamailio/` | SBC: SIP edge, carrier routing, STIR signing | `docker/kamailio/CLAUDE.md` |
| `docker/freeswitch/` | Media server image, entrypoint, patches | `docker/freeswitch/CLAUDE.md` |
| `docker/freeswitch/conf/` | FreeSWITCH XML config | `docker/freeswitch/conf/CLAUDE.md` |
| `docker/freeswitch/scripts/` | Call logic in Lua | `docker/freeswitch/scripts/CLAUDE.md` |
| `docker/api/` | FastAPI service | `docker/api/CLAUDE.md` |
| `docker/api/src/` | API source | `docker/api/src/CLAUDE.md` |
| `docker/ui/` | React portal and its nginx | `docker/ui/CLAUDE.md` |
| `docker/postgres/` | Schema, migrations, PgBouncer | `docker/postgres/CLAUDE.md` |
| `docker/redis/` | Redis config and scripts | `docker/redis/CLAUDE.md` |
| `docker/homer/` | SIP capture | `docker/homer/CLAUDE.md` |
| `docker/carrier-monitor/` | Ops agent sidecar on every VM | `docker/carrier-monitor/CLAUDE.md` |
| `docker/tts/` | Text-to-speech sidecar for IVR prompts | `docker/tts/CLAUDE.md` |
| `docker/vm-forwarder/` | Voicemail spool forwarder | `docker/vm-forwarder/CLAUDE.md` |
| `docker/vmagent/`, `docker/vmalert/`, `docker/blackbox/` | Metrics scraping and alert rules | `docs/agents/OBSERVABILITY.md` |
| `infra/` | OpenTofu roots, STIR tooling | `infra/CLAUDE.md` |
| `scripts/` | Operational scripts | `scripts/CLAUDE.md` |
| `tests/` | API tests (pytest) and Lua harnesses | `tests/CLAUDE.md` |
| `docs/` | Design docs, contracts, runbooks | `docs/README.md` |
| `docker-compose.yml` | Local all-in-one stack | `docs/agents/LOCAL_DEV.md` |
| `docker-compose.sbc.yml`, `.media.yml`, `.services.yml`, `.db.yml`, `.x5u.yml`, `.stir-cafile.yml` | Production, one per VM role | `docs/agents/DEPLOY.md` |
| `.github/workflows/ci.yml` | CI | `docs/agents/TESTING.md` |

Every directory guide is `CLAUDE.md` with an `AGENTS.md` symlink beside it.

## The system in ten lines

1. A carrier (Bandwidth or Sinch) sends a call to one of three zone load-balancer addresses.
2. The zone's active SBC (Kamailio) checks trust and rate, hides topology and passes the call to FreeSWITCH.
3. FreeSWITCH runs `docker/freeswitch/scripts/inbound_router.lua`, which looks the number up in the zone's PostgreSQL replica.
4. The number's product handles the call: forward it (RCF), deliver it to a customer PBX (trunk), take a message (voicemail) or run a flow (IVR).
5. A forward to a number we own is delivered internally. Anything else goes out through the SBC to a carrier chosen from the `carrier_trunks` table.
6. The SBC signs the outbound call (STIR/SHAKEN) and relays it.
7. When the call ends FreeSWITCH posts a call record to the API in East. Every database write goes through that API.
8. Every SIP message is copied to Homer in East for troubleshooting.
9. Each zone has two SBCs and two FreeSWITCH nodes, one active and one standby.
10. Deploying is: merge to `RCF-V1`, then the owner pulls on each VM at `/opt/revup` and rebuilds what changed.

## Commands you will use

| To | Run |
|---|---|
| Check the portal compiles | `cd docker/ui/app && npm run build` (never `tsc --noEmit`) |
| Run the API tests | `TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx` and read the skip summary |
| Run a Lua harness | `lua tests/lua/<name>_harness.lua` from the repository root |
| Start the local API and portal | `cp .env.example .env && docker compose up -d --build postgres redis api ui` (`docs/agents/LOCAL_DEV.md`) |

Exact prerequisites and everything CI runs are in `docs/agents/TESTING.md`.

## How the owner works

- Maintenance windows allow restarts. Do not wrap a night deploy in call-preservation steps, but flag anything that would drop live calls during the day.
- There is no lab or staging gate. Changes are verified on the real VMs with real test calls.
- Call quality is shown on dashboards only. Nothing pages on it.
- The owner runs commands one at a time and reads the output back before the next one. Give the expected output with each command.
- For a diagnosis: verify the key claims against the source yourself, present a ranked plan, and ask before building.
