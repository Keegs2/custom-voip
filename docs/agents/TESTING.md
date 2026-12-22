# Testing and CI

How to run every test in this repo on your machine, and what CI runs on a pull request.

## Start here

**What it does**

- The Python suite in `tests/` drives the real API routers and the real migration files against throwaway PostgreSQL clusters. No Docker, no network, no cloud.
- The Lua harnesses in `tests/lua/` run the real FreeSWITCH routing scripts under a stubbed FreeSWITCH.
- The UI has no unit tests in CI. Its check is the production build (`tsc -b && vite build`).
- CI (`.github/workflows/ci.yml`) runs all of the above on every pull request into `RCF-V1` and every push to it. It only verifies. It never deploys.
- **A test that skipped did not run.** CI fails the job if any pytest test skipped or xfailed.

**Key files**

| Path | Purpose |
|---|---|
| `.github/workflows/ci.yml` | The two CI jobs: `api-tests` and `ui-build` |
| `.github/scripts/check_no_skips.py` | Reads pytest's JUnit XML and fails on any skip or xfail |
| `tests/requirements.txt` | Python test dependencies (`docker/api/requirements.txt` + `pytest==9.1.1` + `pytest-asyncio==1.4.0`) |
| `tests/CLAUDE.md` | How the suite is organised and how to add a test |
| `tests/lua/*_harness.lua` | Lua harnesses, one file per script under test |
| `scripts/vmalert-pager/test/run_tests.sh` | Shell tests for the vmalert pager |
| `docker/ui/app/package.json` | `npm run build` = `tsc -b && vite build` |

**Commands** (all from the repo root)

```bash
# 1. Python deps (once)
python3 -m pip install -r tests/requirements.txt

# 2. Python suite. -rsx prints every skip and xfail.
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx

# 3. Same skip gate CI applies
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx --junitxml=/tmp/pytest-results.xml
python3 .github/scripts/check_no_skips.py /tmp/pytest-results.xml

# 4. Lua harnesses (each prints "ALL ... PASSED" and exits 0)
for h in tests/lua/*_harness.lua; do lua "$h" || echo "FAILED $h"; done

# 5. vmalert pager tests
bash scripts/vmalert-pager/test/run_tests.sh

# 6. UI type-check + build
cd docker/ui/app && npm ci && npm run build
```

On Linux the PostgreSQL path is `/usr/lib/postgresql/16/bin`. One file: `python3 -m pytest tests/test_cdr_export.py -q -rsx`. One harness: `lua tests/lua/onnet_router_harness.lua`.

**Rules**

- **Read the skip summary.** Without PostgreSQL binaries, `lua` or `openssl`, tests skip and the run still ends green.
- **Never use `tsc --noEmit` for the UI.** `docker/ui/app/tsconfig.json` is a solution file (`"files": []` plus references), so it checks zero files and always passes.
- **Do not push until tested.** The owner confirms locally first.
- **CI gets no secrets and no write token.** It runs PR code, including model-written code. See [CI security rules](#ci-security-rules).
- **A new test must run in CI.** If it needs a new tool, install the tool in the workflow. Never add a skip for it.
- **Tests never touch production.** No test connects to a VM, the production database, a carrier or a cloud API.

**Read next**

- Adding or changing a test → `tests/CLAUDE.md`
- A test skipped locally → [What skips and why](#what-skips-and-why)
- Changing the workflow → [What CI runs](#what-ci-runs) and [CI security rules](#ci-security-rules)
- Tests that exist but CI does not run → [Tests outside CI](#tests-outside-ci)
- Placing a real test call → [Live call test numbers](#live-call-test-numbers)
- Running the whole stack locally → `docs/agents/LOCAL_DEV.md`
- Migrations the tests replay → `docs/agents/DATABASE.md` and `docker/postgres/CLAUDE.md`

## Tools and versions

| Tool | CI uses | Why that version | Local note |
|---|---|---|---|
| Python | 3.12 | `docker/api/Dockerfile` is `python:3.12-slim-bookworm` | Any interpreter that can install `tests/requirements.txt` |
| PostgreSQL | 16, vanilla (apt `postgresql-16`) | The version the suite is written against. The tests expect **no TimescaleDB** | macOS: `brew install postgresql@16`. Only the binaries are used; no server needs to be running |
| Lua | 5.3 (`lua5.3`) | Production `mod_lua` is built against Lua 5.3 (`docker/freeswitch/Dockerfile`) | Any Lua 5.3+ runs the harnesses. Scripts must stay 5.3-compatible because CI runs 5.3 |
| Node | 20 | `docker/ui/Dockerfile` is `node:20-alpine` | |
| openssl CLI | The runner's own | The voicemail outage tests build CMS AuthEnvelopedData (AES-256-GCM) | An `openssl` that cannot build that format makes those tests skip |
| bash, curl | The runner's own | `scripts/vmalert-pager/test/run_tests.sh` | |

`TEST_PG_BIN` names the directory holding `initdb`, `pg_ctl` and `psql`. If it is unset the harnesses try `pg_ctl` on `PATH`, then a list of Homebrew and Debian paths (`find_pg_bin()` in `tests/voicemail_db.py`; several modules carry their own copy).

## What skips and why

| Missing | What skips | Where the skip is written |
|---|---|---|
| `initdb` / `pg_ctl` | Every DB-backed module (most of the suite) | `pytest.skip("no local PostgreSQL binaries; ...")` in each module's fixture and in `tests/voicemail_api_harness.py` |
| PostgreSQL fails to start | The same modules | `pytest.skip("could not start throwaway PostgreSQL: ...")` |
| `psql` in the same directory | The migration replays that need real `psql` (49, 50, 51, 55 and their backfill scripts) | `tests/test_cdr_leg_split.py`, `tests/test_cdr_quality_migration50.py`, `tests/test_cdr_quality_migration51.py`, `tests/test_cdr_refresh_call_quality_55.py` |
| A `lua` interpreter on `PATH` | The pytest tests that shell out to Lua | `tests/test_classify_destination.py`, `tests/test_voicemail_deposit.py` |
| `openssl`, or one without CMS AES-GCM | The sealed-voicemail tests | `tests/test_voicemail_outage_crypto.py`, `tests/test_voicemail_outage_sealed.py` |
| A Python package from `tests/requirements.txt` | Any module that calls `pytest.importorskip` (asyncpg, httpx, cryptography, numpy, google-cloud-kms, google-cloud-speech, uvicorn) | Top of each module |

How CI catches it:

1. `pytest` runs with `--junitxml`.
2. `.github/scripts/check_no_skips.py` parses the XML. pytest records skips, xfails and module-level `importorskip` as `<skipped>`.
3. Any `<skipped>` element fails the job and prints the test name and reason. A report with zero test cases also fails ("the suite did not run").

One thing the gate does not see: `tests/lua/ivr_egress_identity_harness.lua` prints `SKIPPED (no baseline requested)` and exits 0 unless `BASELINE_REF` or `BASELINE_ROUTER` is set. That is by design. It was a one-off proof for a refactor, and CI's shallow checkout has no history to build a baseline from. In CI it only proves the file still loads.

## What CI runs

File: `.github/workflows/ci.yml`. State: LIVE.

| Setting | Value |
|---|---|
| Triggers | `pull_request` into `RCF-V1` (drafts and bot PRs included), `push` to `RCF-V1` |
| Permissions | Top-level `contents: read` |
| Concurrency | One run per PR. A new push cancels the PR's running check. Runs on `RCF-V1` itself always finish |
| Runner | `ubuntu-24.04` |

### Job `api-tests` (timeout 20 min)

Environment: `TEST_PG_BIN=/usr/lib/postgresql/16/bin`, `LUA=lua5.3`.

1. Checkout with `persist-credentials: false`.
2. Set up Python 3.12 with the pip cache keyed on `docker/api/requirements.txt` and `tests/requirements.txt`.
3. `apt-get install postgresql-16 lua5.3`, then print the `initdb`, `psql` and Lua versions.
4. `python -m pip install --prefer-binary -r tests/requirements.txt`.
5. `python -m pytest tests -q -rsx --junitxml="$RUNNER_TEMP/pytest-results.xml"`.
6. `python .github/scripts/check_no_skips.py "$RUNNER_TEMP/pytest-results.xml"`. Runs even when pytest failed.
7. Every `tests/lua/*_harness.lua` with `lua5.3`. Fails if the glob matches nothing or any harness exits non-zero. All harnesses run even after one fails.
8. `bash scripts/vmalert-pager/test/run_tests.sh`.

Steps 7 and 8 run whenever the system packages installed, so one failing step does not hide the others.

### Job `ui-build` (timeout 15 min)

Working directory `docker/ui/app`, Node 20 with the npm cache keyed on `package-lock.json`.

1. `npm ci`
2. `npm run build` (`tsc -b && vite build`, the same command the Docker image build runs). An unused import fails it.

`npm run lint` is not in CI: it fails on existing code (13 errors as of 2026-12-22, none in code a live page renders; the breakdown is in `docker/ui/CLAUDE.md` §21, per the root guide; not re-counted in this pass).

## CI security rules

CI executes PR code, including model-written code from the CRAG Ops agent. It must stay a read-only sandbox.

- **No secrets.** Never give CI repository secrets, environments, cloud credentials or a write-scoped `GITHUB_TOKEN`. Keep top-level `permissions: contents: read`.
- **No path to production.** Nothing in CI may reach a VM, the database, a carrier or a GCP API.
- **Triggers are `pull_request` and `push` only.** Never `pull_request_target` or `workflow_run`: they run PR code with the base repository's token and secrets.
- **Pin every third-party action to a full commit SHA** with a `# vX.Y.Z` comment. `actions/checkout` keeps `persist-credentials: false`.
- **A PR's own copy of `.github/` is what CI runs for that PR.** Review changes there as changes to the gate itself.
- **A new test must run, not skip.** If it needs a new tool, install it in the workflow.

## Tests outside CI

These exist in the repo. The workflow does not run them (it runs `pytest tests`, the Lua glob and the pager script only). Run them by hand when you touch the code they cover.

| Test | Covers | Run |
|---|---|---|
| `docker/carrier-monitor/test_*.py` (4 files) | The ops-agent sidecar | `cd docker/carrier-monitor && python3 -m pytest -q` or `python3 test_<name>.py`. See `docker/carrier-monitor/CLAUDE.md` |
| `scripts/backup/test/test_paging_units.py` | The `revup-*` paging units and the slot-WAL guard | `python3 scripts/backup/test/test_paging_units.py` |
| `infra/monitoring/test_revup_alert_extractors.py` | The alert-log label extractors | `python3 infra/monitoring/test_revup_alert_extractors.py` |
| `scripts/homer/test_sip_number_index_clickhouse.py` | The SIP number index, against a real ClickHouse 23.3 container | See the file header. Deliberately not a pytest file: CI has no ClickHouse and a skip would fail CI |
| `docker/ui/app/scripts/sipLadderLayout.fixture.test.ts` | The SIP ladder layout | `cd docker/ui/app && node scripts/run-layout-test.mjs` (from the file header; not run in this pass) |

## Live call test numbers

Tests on the real platform are placed by the owner or an engineer, never by CI. These claims come from the root guide and the owner's test notes, not from code.

| Number | Use |
|---|---|
| +16174544217 | RCF test DID. Its `forward_to` is changed for testing, so read `rcf_numbers` before relying on a target. `cdrs.freeswitch_node` shows which zone and FreeSWITCH took the call |
| 5305480845 (Denver), 5305480846 (Chicago) | Sinch origination test TNs. Use them for anything that depends on Sinch session timers |
| 5595335873 (ATL), 5595335908 (DEN) | Sinch toll-free 8XX-T test TNs, admitted through `TF_TEST_TNS` |

## History

- 2026-10-23 (#147): GitHub Actions CI added.
- 2026-12-22: this guide split out of the root `CLAUDE.md` "Testing" and "CI" sections and verified against `.github/workflows/ci.yml`.
