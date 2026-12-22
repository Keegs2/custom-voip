# Contributing: your first day

For an engineer joining this repository. It takes you from a fresh clone to an open pull request. Each step links to the guide with the detail.

If you work with a coding agent (Claude Code, Codex, Gemini, Copilot), it reads [`CLAUDE.md`](CLAUDE.md) (also reachable as `AGENTS.md`) and follows the same rules as you.

## 1. What you need

| Need | For | Notes |
|---|---|---|
| Git and a GitHub account with write access to this repository | Everything | Ask the owner to add you as a collaborator. |
| Docker Desktop (or Docker Engine on Linux) | Running the API, database and portal locally | |
| Node.js 20.19 or newer | Portal development and the build check | CI uses Node 20. |
| Python 3.12 | API tests | CI uses 3.12. |
| PostgreSQL 16 binaries | API tests (they start their own throwaway database) | macOS: `brew install postgresql@16` |
| Lua 5.3 or newer | Call-logic tests | macOS: `brew install lua` |

You do not need, and will not be given, access to Google Cloud or the production VMs. Only the owner touches production.

On Windows, clone with symlink support (`git clone -c core.symlinks=true ...`). `AGENTS.md` files are symlinks to `CLAUDE.md`.

## 2. Clone and run it

```bash
git clone https://github.com/Keegs2/custom-voip.git
cd custom-voip
cp .env.example .env
docker compose up -d --build postgres redis api ui
```

Then check it:

| Check | Expect |
|---|---|
| `curl http://localhost:8088/health/detailed` | every component `healthy` |
| Open `http://localhost:8080` | the portal |
| Log in | with the development admin account described in [`docs/agents/LOCAL_DEV.md`](docs/agents/LOCAL_DEV.md) |

- If a port is taken, change `API_PORT`, `UI_HTTP_PORT` or `UI_HTTPS_PORT` in `.env`.
- This starts the API, database and portal only, which is enough for most work. Running FreeSWITCH and Kamailio locally is slower and is covered in the guide.
- To work on the portal with hot reload: `cd docker/ui/app && npm ci && npm run dev`, then open `http://localhost:5173`.

## 3. Run the tests

```bash
# Portal: must compile
cd docker/ui/app && npm ci && npm run build && cd ../../..

# API
python3 -m venv .venv && . .venv/bin/activate && pip install -r tests/requirements.txt
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python -m pytest tests -q -rsx

# Call logic
lua tests/lua/onnet_router_harness.lua
```

- On Linux, `TEST_PG_BIN` is usually `/usr/lib/postgresql/16/bin`.
- Read the summary line. If tests were skipped, a tool is missing, and a skipped test did not run. CI fails on any skip.
- Use `npm run build`, never `tsc --noEmit`. The second checks nothing in this project.

More: [`docs/agents/TESTING.md`](docs/agents/TESTING.md).

## 4. Learn the system

Read these in order. Together they take about an hour.

1. [`README.md`](README.md): the picture.
2. [`docs/agents/ARCHITECTURE.md`](docs/agents/ARCHITECTURE.md): the parts and how they connect.
3. [`docs/agents/PRODUCTS.md`](docs/agents/PRODUCTS.md): what is live and what is switched off.
4. [`docs/agents/GOTCHAS.md`](docs/agents/GOTCHAS.md): mistakes that have already caused outages.
5. The `CLAUDE.md` in the directory you will work in.

## 5. Make a change

```bash
git fetch origin
git switch -c <type>/<short-name> origin/RCF-V1      # types: feat, fix, docs, chore, ci, deps
# ... change code, add tests, update the guide for that directory ...
git push -u origin <type>/<short-name>
gh pr create --base RCF-V1
```

1. Branch from `RCF-V1`. Open the pull request against `RCF-V1`, never against another feature branch.
2. Put a new feature behind a flag that defaults off.
3. Add tests. Update the guide in the directory you changed.
4. In the pull request say why, what changed, how you tested it and what the deploy needs.
5. CI must pass. The owner reviews, merges with a merge commit, and deploys in a maintenance window.

More: [`docs/agents/GIT.md`](docs/agents/GIT.md) and [`docs/agents/CODING.md`](docs/agents/CODING.md).

## 6. Things you must never do

| Never | Why |
|---|---|
| Run `docker compose` with `--remove-orphans` on a production VM | It deletes the container that serves our STIR/SHAKEN certificate, or the whole services stack. Carriers then cannot verify our signed calls. Compose's "orphan containers" warning is harmless: ignore it. |
| Run `gcloud`, `tofu`, `terraform` or `ssh` against production | Only the owner does. The cloud project is shared with other teams. |
| Commit a secret, a `.env` file, a key or a certificate | This repository is public. |
| Merge your own pull request, or push to `RCF-V1` | The owner merges and deploys. |
| Change what the billing export contains without a default-off flag | The billing system reads that file. |
| Show a customer rates, costs, exact call durations or routing details | Product rule. |

The full list of commands that must never be run in production is in [`docs/agents/DEPLOY.md`](docs/agents/DEPLOY.md).

## 7. Who to ask

The owner of this repository. There is one owner, who also deploys and operates the platform, so write questions and pull requests so they can be answered without a call: what you saw, what you expected, the exact command and its output.
