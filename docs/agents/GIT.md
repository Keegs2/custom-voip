# Git and pull requests

How code moves from a change on your machine to the production branch. Deploying it afterwards is in `docs/agents/DEPLOY.md`.

## Start here

**What you need to know**

- `RCF-V1` is the production branch and the repository's default branch. Production VMs run a commit of `RCF-V1`.
- Merging deploys nothing. The owner pulls on each VM by hand in a maintenance window.
- The repository is public. Nothing secret, and no other team's internal hostnames, may be committed.

**Rules**

| Rule | Why |
|---|---|
| Open every pull request against `RCF-V1`. Never stack a PR on another feature branch. | A stacked PR was merged into its parent after the parent had landed, and its commits never reached production. |
| Do not push, merge or deploy until the owner says so. | The owner tests locally first and is the only person who deploys. |
| The owner merges in the GitHub UI with "Create a merge commit". Never squash. | History and rollback SHAs depend on the merge commits. |
| Work in a git worktree under `.claude/worktrees/`, never by rewriting files in the main checkout. | The main checkout holds the owner's uncommitted work. |
| Never commit `.env`, keys or certificates. `.gitignore` blocks `*.key`, `*.pem`, `*.crt` with three named public exceptions under `infra/stir/`. | Secrets live only on the VMs. |
| A change to `.github/` is a change to the gate itself. Call it out in the PR. | CI runs the PR's own copy of the workflow. |

**Commands**

```bash
git fetch origin
git worktree add .claude/worktrees/<name> -b <type>/<short-name> origin/RCF-V1
# ... change, test (docs/agents/TESTING.md) ...
git push -u origin <type>/<short-name>          # only once the owner has OK'd it
gh pr create --base RCF-V1
```

## Branches

| Branch | What it is | Deployed |
|---|---|---|
| `RCF-V1` | Production. | 3 zones in GCP. |
| `unified` | Sandbox: `RCF-V1` plus the UCaaS stack (softphone, conferencing, chat). PRs for the sandbox target `unified`. | One sandbox VM. |
| `main` | Not used for production. | No. |

Branch names follow `<type>/<short-name>` with the types already in the history: `feat/`, `fix/`, `docs/`, `chore/`, `ci/`, `deps/`.

## Commits

- Subject line: `<type>(<area>): <what changed>`, for example `fix(kamailio): only route[TRUNK_AUTH] can produce X-Trunk-ID`. Areas match the directories: `api`, `ui`, `kamailio`, `freeswitch`, `db`, `cdr-export`, `runbooks`.
- The body says why, and names anything the deployer must do (a migration, an env var, a rebuild).
- One logical change per commit. Tests and the docs for a change go in the same PR as the change.

## Pull requests

A PR description answers four questions, in this order:

1. **Why** the change is needed.
2. **What changed**, by component.
3. **How it was tested**, with the commands that actually ran and their result. Say what was not tested.
4. **Deploy notes**: which VMs, which commands, what it interrupts, and how to roll back.

Flag these to the owner in the PR, every time:

- Any change to CDR export content: new columns, new `product_type` values, changed hangup causes. It must ship behind an opt-in flag that defaults off, with the off state byte-identical, because the billing system reads that file.
- Anything that drops live calls when deployed.
- Any new migration, new environment variable, or new GCP resource.

## Working through TED OS

This repository is a TED OS Project (`custom-voip`), so several agents may work on it at once. Skip this section if you are not in a TED OS session.

- **Start:** read **Where things stand**. The owner's Standing rules there outrank this file on what needs the owner. Declare your work with `tedos intent "<what>" --path <paths>`.
- **Checks run under a Lock**, because the whole Mac shares them: `tedos lock run heavy --wait -- <build or npm ci>` and `tedos lock run test-run --wait -- <pytest or Lua harness>`. The commands themselves are in `docs/agents/TESTING.md`.
- **Portal dev server:** `tedos dev up ui` runs Vite for `docker/ui/app` on a port TED OS assigns (`.tedos/dev.json`). It proxies `/api/` to `$VITE_API_PROXY_TARGET`, default `http://localhost:8088`. Stop it with `tedos dev down ui`.
- **Do not start the docker-compose `ui` service on the owner's Mac.** It binds 8080, which TED OS uses.
- **Merged is not deployed.** There is no staging, and the Deployments session is off for this Project: do not use `tedos deploy request`. The owner deploys by hand (`docs/agents/DEPLOY.md`).

## What CI checks

`.github/workflows/ci.yml` runs on every PR into `RCF-V1` and on every push to it. It only verifies; it has no secrets and cannot reach production.

| Job | Runs |
|---|---|
| `api-tests` | `pytest tests` on Python 3.12 with PostgreSQL 16 and Lua 5.3, then fails if any test skipped, then every `tests/lua/*_harness.lua`, then the pager tests. |
| `ui-build` | `npm ci && npm run build` in `docker/ui/app` on Node 20. |

Details, and the rules that keep CI a read-only sandbox, are in `docs/agents/TESTING.md`.
