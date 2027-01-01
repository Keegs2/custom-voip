# Coding rules

What good code looks like in this repository, by language, and where each kind of change goes.

## Start here

**Before you write anything**

1. Read the guide for the directory you are changing (table below). Each opens with a "Start here" block.
2. Find the contract. If the change crosses components (API and FreeSWITCH, API and portal, this platform and another system), a file in `docs/` named `*_INTERFACES.md` or `*_CONTRACT.md` defines the names both sides use. Change the contract first.
3. Decide how it is switched. A new feature ships behind a flag that defaults off, and the off state must behave exactly as before. For Kamailio that means the rendered config is byte-identical.

**Which guide for which code**

| You are changing | Directory | Guide |
|---|---|---|
| SIP routing at the edge, carriers, STIR | `docker/kamailio/` | `docker/kamailio/CLAUDE.md` |
| Call logic (routing, forwarding, voicemail, IVR) | `docker/freeswitch/scripts/` | `docker/freeswitch/scripts/CLAUDE.md` |
| FreeSWITCH XML config, sofia profiles, dialplan | `docker/freeswitch/conf/` | `docker/freeswitch/conf/CLAUDE.md` |
| FreeSWITCH image, entrypoint, patches | `docker/freeswitch/` | `docker/freeswitch/CLAUDE.md` |
| API endpoints, CDR ingest, services | `docker/api/src/` | `docker/api/src/CLAUDE.md`, `docker/api/CLAUDE.md` |
| Schema and migrations | `docker/postgres/init/` | `docker/postgres/CLAUDE.md`, `docs/agents/DATABASE.md` |
| Portal | `docker/ui/app/src/` | `docker/ui/CLAUDE.md` |
| SIP capture | `docker/homer/` | `docker/homer/CLAUDE.md` |
| Ops agent, carrier monitor | `docker/carrier-monitor/` | `docker/carrier-monitor/CLAUDE.md` |
| Tests | `tests/` | `tests/CLAUDE.md`, `docs/agents/TESTING.md` |
| GCP resources as code | `infra/` | `infra/CLAUDE.md` |
| Operational scripts | `scripts/` | `scripts/CLAUDE.md` |

**Rules for every language**

| Rule | Why |
|---|---|
| Carrier-grade, no shortcuts. Handle the failure path of everything you add. | This carries live calls for a utility customer. |
| Fail closed on security and billing; fail open only where a comment says why. | Existing examples: STIR signing fails open by design; 8YY routing fails closed. |
| Never trust a value from the network in a command, a SQL string or a FreeSWITCH application argument. Validate it to a strict shape first. | Header injection has been a real defect here. |
| An internal SIP header is stripped at every ingress and before every egress. | A forged copy from outside must never be believed, and none may leak to a carrier. |
| Comments explain why, not what. Keep the reason next to the code that depends on it. | The hard-won lessons live in these comments. |
| A change comes with its test, and the test must run in CI without skipping. | A skipped test proves nothing. |
| Update the guide in the same change. | These guides are how the next agent learns the system. |

## Kamailio (`docker/kamailio/kamailio.cfg`)

- The file is a template. `docker/kamailio/entrypoint.sh` renders it from environment variables at container start.
- An optional feature lives inside `#!ifdef NAME` blocks, enabled by an env var. With the variable unset, the rendered file must be byte-identical to the file before the feature. Prove it with a render diff.
- Header changes in `route[TO_CARRIER]` follow a fixed order: add Contact, then `msg_apply_changes()`, then `record_route()`. The reverse silently drops every header change.
- Use `remove_hf` and `append_hf`. `subst()` cannot repair headers there.
- Carrier in-dialog requests never go through `loose_route()`.
- A rebuild restarts the SBC: standby first, and reuse the container's own compose files (Gotcha 15).

## FreeSWITCH Lua (`docker/freeswitch/scripts/`)

- Scripts are bind-mounted. A change takes effect on the next call after `git pull`, with no restart, so a syntax error breaks calls immediately. Run the harnesses first.
- Load local modules with `loadfile()` and prepend the luarocks paths (Gotcha 10).
- No Redis in `inbound_router.lua`. Number lookups go to the zone PostgreSQL replica.
- Per-leg variables go in the dial string. A variable exported to the other leg without `nolocal:` leaks into the wrong call record.
- Media settings (RTP timer, jitter buffer) are set per leg that terminates media, through `docker/freeswitch/scripts/lib/media_leg.lua`. Never fleet-wide.
- Tests are the harnesses in `tests/lua/`. Each runs the real script against a fake session.

## Python API (`docker/api/src/`)

- FastAPI with Pydantic v2. Request and response models are defined in the router file.
- SQL uses asyncpg positional parameters with an explicit `::type` cast on every one. Never build SQL from input.
- Routers validate and scope; logic lives in `docker/api/src/services/` as functions that can be tested without a database.
- Every router is mounted at `/v1/<name>` and `/<name>` in `docker/api/src/main.py`.
- Authorisation is a dependency from `docker/api/src/auth/dependencies.py`. A route a customer can reach scopes every query to their customer and returns 404, not 403, for another customer's object.
- Anything a customer sees goes through `docker/api/src/services/tenant_redaction.py`.
- `/v1/cdrs/ingest` always returns 200.

## Portal (`docker/ui/app/src/`)

- React 19, TypeScript, Vite, TanStack Query, Tailwind 4.
- The check is `npm run build` in `docker/ui/app`. `tsc --noEmit` checks nothing, because `tsconfig.json` is a solution file.
- All hooks sit above every early return (Gotcha 4).
- Colours come from theme tokens only; both themes must pass. Use the themed `Select`, never a native `<select>`.
- API calls go through the modules in `docker/ui/app/src/api/`.

## SQL migrations (`docker/postgres/init/`)

- One numbered file per change, re-runnable (`IF NOT EXISTS`), additive where possible.
- Add a row to `scripts/db/check_migrations.sql`.
- Replacing a view or function creates a re-apply hazard for older files. Read Gotcha 16 before you do.
- `cdrs` is a compressed TimescaleDB hypertable in production and a plain table in CI. DDL and bulk updates must be valid and safe on both.

## Shell and operations

- Commands given to the owner are single-line and paste-ready. A backslash continuation breaks on paste.
- Every command on a VM needs `sudo`.
- A script that changes production says so at the top and is never run by an agent.
