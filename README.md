# Granite CRAG voice platform

A carrier-grade voice platform built for Granite Telecommunications. Its core product is **Remote Call Forwarding (RCF)**: a call to one of our numbers is forwarded to wherever the customer wants it.

You are on `RCF-V1`, the production branch. It runs live calls in three Google Cloud zones.

> New to the repository? Start with [`CONTRIBUTING.md`](CONTRIBUTING.md).
>
> Using a coding agent? It should start at [`CLAUDE.md`](CLAUDE.md) (also reachable as `AGENTS.md`). This page is the same picture for people.

## Contents

1. [What is live](#what-is-live)
2. [How it works](#how-it-works)
3. [Where it runs](#where-it-runs)
4. [What is in this repository](#what-is-in-this-repository)
5. [Run it on your machine](#run-it-on-your-machine)
6. [Run the tests](#run-the-tests)
7. [Make a change](#make-a-change)
8. [Deploy](#deploy)
9. [Rules](#rules)
10. [Where to read more](#where-to-read-more)

## What is live

| Product | State |
|---|---|
| Remote Call Forwarding | Live, generally available |
| SIP Trunking | Early access. Calls work; the customer page is a placeholder. |
| Encrypted Visual Voicemail | Early access |
| Visual IVR | Built. Switched on per zone with `IVR_ENABLED`. |
| API Calling | Switched off (code kept behind `API_CALLING_ENABLED`) |
| Softphone, conferencing, chat (UCaaS) | Not on this branch. See the `unified` branch. |

Details and the switch for each: [`docs/agents/PRODUCTS.md`](docs/agents/PRODUCTS.md).

## How it works

```
Carriers (Bandwidth, Sinch)
        |
        v
Zone load balancer  ──►  SBC (Kamailio)  ──►  Media server (FreeSWITCH)
                          active + standby      active + standby
                                                     |
                               number lookup ◄───────┤  zone database replica
                               call record   ────────┤► API (East) ──► database primary
                               forwarded leg ────────┘► back out through the SBC to a carrier
```

1. A carrier sends a call to one of three zone addresses.
2. The **SBC** (Kamailio) checks the source, applies rate limits, hides our internal addresses and hands the call to FreeSWITCH.
3. **FreeSWITCH** runs a Lua script that looks the number up and runs its product: forward the call, deliver it to a customer PBX, take a voicemail or run an IVR flow.
4. A forwarded call goes back out through the SBC, which signs it (STIR/SHAKEN) and sends it to a carrier. If the destination is another number we own, the call is delivered internally instead.
5. When the call ends, FreeSWITCH posts a call record to the **API**. Every database write goes through it.
6. Every SIP message is copied to **Homer** so calls can be traced afterwards.

| Part | Built with | Code |
|---|---|---|
| SBC | Kamailio | [`docker/kamailio/`](docker/kamailio/) |
| Media server and call logic | FreeSWITCH, Lua | [`docker/freeswitch/`](docker/freeswitch/) |
| API | Python, FastAPI | [`docker/api/`](docker/api/) |
| Customer and staff portal | React, TypeScript | [`docker/ui/`](docker/ui/) |
| Database | PostgreSQL, TimescaleDB, PgBouncer | [`docker/postgres/`](docker/postgres/) |
| SIP capture | Homer 10 (ClickHouse, qryn, Grafana) | [`docker/homer/`](docker/homer/) |
| Ops agent on every VM | Python | [`docker/carrier-monitor/`](docker/carrier-monitor/) |

More: [`docs/agents/ARCHITECTURE.md`](docs/agents/ARCHITECTURE.md) and [`docs/agents/TELEPHONY.md`](docs/agents/TELEPHONY.md).

## Where it runs

Three zones in Google Cloud. Each is a complete stack, and a call never crosses zones.

| Zone | Region | Holds |
|---|---|---|
| East | `us-east1` | 2 SBCs, 2 FreeSWITCH, plus the API, portal, Homer and the database primary |
| West | `us-west1` | 2 SBCs, 2 FreeSWITCH, a database replica |
| Central | `us-central1` | 2 SBCs, 2 FreeSWITCH, a database replica |

- In each pair one node is active and one is a standby. Failover is automatic.
- Carriers spread calls across the three zones themselves. A zone that is unhealthy stops answering and the carriers use the others.
- The design target is 99.999% availability. The alerting objective is 99.95% monthly. They are not the same number.

VM names, addresses and load balancers: [`docs/agents/GCP.md`](docs/agents/GCP.md).

## What is in this repository

| Path | What |
|---|---|
| `docker/` | One directory per service, each with its own guide (`CLAUDE.md`) |
| `docker-compose.yml` | The whole system on one machine, for development |
| `docker-compose.sbc.yml`, `.media.yml`, `.services.yml`, `.db.yml` | Production, one file per VM role |
| `tests/` | API tests (pytest) and Lua call-logic harnesses |
| `infra/` | Infrastructure as code (OpenTofu) and STIR/SHAKEN tooling |
| `scripts/` | Operational scripts |
| `docs/` | Design documents, interface contracts and runbooks. Index: [`docs/README.md`](docs/README.md) |
| `docs/agents/` | Topic guides: architecture, telephony, deploy, testing and more |
| `.github/workflows/ci.yml` | CI |

## Run it on your machine

You need Docker.

```bash
git clone https://github.com/Keegs2/custom-voip.git
cd custom-voip
cp .env.example .env
docker compose up -d --build postgres redis api ui   # API, database and portal
```

Then open `http://localhost:8080`. This is enough for most work. New here? Follow [`CONTRIBUTING.md`](CONTRIBUTING.md) step by step.

The local stack is for development only and differs from production in several ways. Running FreeSWITCH and Kamailio locally, ports, and the development login: [`docs/agents/LOCAL_DEV.md`](docs/agents/LOCAL_DEV.md).

## Run the tests

| What | Command |
|---|---|
| Portal compiles | `cd docker/ui/app && npm ci && npm run build` |
| API tests | `pip install -r tests/requirements.txt` then `TEST_PG_BIN=<path to PostgreSQL 16 bin> python3 -m pytest tests -q -rs` |
| Call-logic tests | `lua tests/lua/<name>_harness.lua` |

Two things catch people out:

- Use `npm run build`, not `tsc --noEmit`. The second checks nothing in this project.
- Without PostgreSQL 16 binaries or a `lua` interpreter, tests skip silently. Read the skip summary. CI fails on any skip.

More: [`docs/agents/TESTING.md`](docs/agents/TESTING.md).

## Make a change

1. Branch from `RCF-V1`: `git worktree add .claude/worktrees/<name> -b <type>/<name> origin/RCF-V1`.
2. Read the guide in the directory you are changing.
3. Put a new feature behind a flag that defaults off.
4. Add tests. Update the guide.
5. Open a pull request against `RCF-V1`. Say why, what changed, how it was tested and what the deploy needs.
6. CI must pass. The owner merges with a merge commit.

More: [`docs/agents/GIT.md`](docs/agents/GIT.md) and [`docs/agents/CODING.md`](docs/agents/CODING.md).

## Deploy

Merging deploys nothing. The owner deploys by hand in a maintenance window:

1. On each VM that needs the change: `cd /opt/revup && sudo git pull`.
2. Rebuild or restart only what changed.
3. Verify with a real test call.

| What changed | Effect of deploying it |
|---|---|
| Lua call logic or FreeSWITCH config | Takes effect on the next call. No restart. |
| API or portal | Rebuild on the services VM. Calls are not affected. |
| Kamailio | Rebuild each SBC, standby first. Each active SBC causes one failover of about 10 seconds. |
| FreeSWITCH image | About 5 minutes per node. Drops that node's calls. |
| Database | Migrations are applied by hand on the East primary. |

There is no staging environment. The exact command for each case, and the traps: [`docs/agents/DEPLOY.md`](docs/agents/DEPLOY.md) and [`docs/agents/GOTCHAS.md`](docs/agents/GOTCHAS.md).

## Rules

- **Never use `--remove-orphans` with `docker compose`.** On a production VM it deletes the container that serves our STIR/SHAKEN certificate, or the whole services stack. Ignore Compose's "orphan containers" warning; it is harmless. See [Gotcha 19](docs/agents/GOTCHAS.md).
- **Only the owner touches production.** Nobody else runs `gcloud`, `tofu` or `ssh` against it. The cloud project is shared with other teams.
- **No secrets in git.** This repository is public. Secrets live in each VM's `/opt/revup/.env`.
- **Customers never see** rates, costs, exact call durations or how calls are routed.
- **Changes to the billing export** are opt-in and default off, because the billing system reads that file.
- **Say exactly what is live.** Do not describe a built-but-off feature as available.

## Where to read more

| I want to | Read |
|---|---|
| Understand the whole system | [`docs/agents/ARCHITECTURE.md`](docs/agents/ARCHITECTURE.md) |
| Understand call routing and SIP | [`docs/agents/TELEPHONY.md`](docs/agents/TELEPHONY.md) |
| Work on one service | the `CLAUDE.md` in its directory under `docker/` |
| Look up an environment variable | [`docs/agents/ENVIRONMENT.md`](docs/agents/ENVIRONMENT.md) |
| Work with the database | [`docs/agents/DATABASE.md`](docs/agents/DATABASE.md) |
| See metrics, alerts and SIP traces | [`docs/agents/OBSERVABILITY.md`](docs/agents/OBSERVABILITY.md) |
| Find a design doc, contract or runbook | [`docs/README.md`](docs/README.md) |
| See the long-form reference | [`PRODUCTION_ARCHITECTURE.md`](PRODUCTION_ARCHITECTURE.md) |
