# tests — the Python and Lua test suite

How the suite in `tests/` is organised and how to add a test that runs in CI. For commands, tool versions and what CI does, read `docs/agents/TESTING.md`.

## Start here

**What it does**

- `tests/test_*.py` (pytest) imports the real API code from `docker/api/src` and calls the real routers through `httpx.ASGITransport`, behind the real JWT middleware.
- DB-backed modules start a throwaway PostgreSQL 16 (`initdb` + `pg_ctl`, unix socket only, trust auth) and build its schema from the **real migration files** in `docker/postgres/init/`.
- External systems are replaced by in-process fakes: ClickHouse (`homer_ch_fake.py`), the Flow assistant's remote AI step (`ivr_assist_fake_ted.py`), KMS and object storage (local backends), text-to-speech (monkeypatched).
- `tests/lua/*_harness.lua` runs the real FreeSWITCH Lua scripts under stubbed `session` / `freeswitch` globals and asserts on what they would do.
- Nothing here needs Docker, a network, or a running database.

**Key files**

| Path | Purpose |
|---|---|
| `tests/conftest.py` | Suite-wide isolation: resets two per-process caches before every test |
| `tests/requirements.txt` | `-r ../docker/api/requirements.txt`, `pytest==9.1.1`, `pytest-asyncio==1.4.0` |
| `tests/voicemail_db.py` | `find_pg_bin()`, `EphemeralPG`, and the prerequisite migration chain |
| `tests/voicemail_api_harness.py` | `Harness`: PostgreSQL + API pool + app + client + minted JWTs for one module |
| `tests/admin_redesign_harness.py` | `AdminHarness(Harness)`: adds `cdrs`, carrier trunks and IVR migrations |
| `tests/cdr_schema.py` | `CDR_COLUMN_MIGRATIONS`: the list of `cdrs` migrations every scratch schema replays |
| `tests/homer_ch_fake.py` | In-memory ClickHouse that parses the Homer router's real SQL |
| `tests/ivr_assist_fake_ted.py` | `httpx.MockTransport` that plays the Flow assistant's remote side |
| `tests/fixtures/` | Golden IVR graphs and plans, assistant eval cases, a Homer ground-truth call |
| `tests/lua/ivr_sandbox.lua` | Shared FreeSWITCH sandbox for the IVR harnesses |
| `tests/lua/fixtures/ivr_plans/*.json` | Published-plan fixtures for `ivr_engine_harness.lua` |

**Commands** (from the repo root; the full list is in `docs/agents/TESTING.md`)

```bash
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests -q -rsx
TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin python3 -m pytest tests/test_voicemail_api.py -q -rsx
lua tests/lua/onnet_router_harness.lua
```

**Rules**

- **A test that skipped did not run.** CI fails on any skip or xfail (`.github/scripts/check_no_skips.py`). Never add `skip`, `skipif` or `xfail` to make CI green.
- **Build schemas from the real migration files**, never from hand-copied DDL. Copies go stale on the next migration and fail with `UndefinedColumnError`.
- **Added a `cdrs` column? Append the migration filename to `CDR_COLUMN_MIGRATIONS` in `tests/cdr_schema.py`.** Every scratch `cdrs` then gets it; no test module changes.
- **Every JWT a test mints needs a `users` row.** The middleware rejects a token whose user is missing or not active (`seed_token_users()` in `tests/voicemail_db.py`).
- **No network and no cloud.** A test that needs an outside system gets a fake in this directory.
- **Lua must run on 5.3.** Production `mod_lua` and CI use Lua 5.3; do not use newer syntax in scripts or harnesses.
- **A test that cannot run in CI is not a pytest file.** Put it beside the code with its own runner, like `scripts/homer/test_sip_number_index_clickhouse.py`.

**Read next**

- Running the suite, CI steps, skip causes → `docs/agents/TESTING.md`
- Adding a Python test → [Add a Python test](#add-a-python-test)
- Adding a Lua harness → [Add a Lua harness](#add-a-lua-harness)
- Adding a migration → [When you add a migration](#when-you-add-a-migration), then `docker/postgres/CLAUDE.md`
- What the API code under test does → `docker/api/src/CLAUDE.md`
- Sidecar tests that live outside this directory → [Tests that live elsewhere](#tests-that-live-elsewhere)

## Layout

```
tests/
  conftest.py                  autouse cache resets
  requirements.txt
  voicemail_db.py              ephemeral PostgreSQL + prerequisite migrations
  voicemail_api_harness.py     Harness (PG + app + client + tokens)
  admin_redesign_harness.py    AdminHarness (adds cdrs, carrier trunks, IVR)
  cdr_schema.py                CDR_COLUMN_MIGRATIONS
  homer_ch_fake.py             fake ClickHouse
  ivr_assist_fake_ted.py       fake Flow assistant remote
  test_*.py                    one module per feature or migration
  fixtures/
    homer_ground_truth_20260610.md   one real call, used by test_homer_pipeline.py
    ivr/*.graph.json, *.plan.json    compiler golden pairs + context.json, expectations.json
    ivr_assist/eval_cases.json       Flow assistant eval cases
  lua/
    *_harness.lua              one harness per script under test
    ivr_sandbox.lua            shared sandbox (not a harness; not run directly)
    fixtures/ivr_plans/*.json  plans for the engine harness
```

There is no `pytest.ini`, `pyproject.toml` or `tests/__init__.py`. Modules put `docker/api/src` on `sys.path` themselves and import helpers by bare name (`from voicemail_db import ...`).

## Test modules by area

| Area | Modules (`tests/test_*.py`) |
|---|---|
| CDR ingest, legs, search, activity | `cdr_onnet_ingest`, `cdr_leg_split`, `cdr_search_filters`, `cdr_activity`, `cdr_stir_outcome`, `cdr_schema_guard` |
| Call quality | `call_quality_model`, `cdr_quality_metrics`, `cdr_quality_migration50`, `cdr_quality_migration51`, `cdr_refresh_call_quality_55`, `grafana_quality_sql` |
| CDR export | `cdr_export` |
| Tenant safety and auth | `tenant_redaction`, `tenant_write_guards`, `support_role_authz`, `user_status`, `access_log_redaction` |
| Numbers, trunks, carriers | `customer_numbers`, `did_intake`, `number_drift`, `number_request_staff`, `trunks_delete`, `carrier_trunks`, `kamailio_trunk_auth_strip`, `classify_destination` |
| Admin, reporting, billing | `admin_redesign_63`, `customer_account_numbers`, `reports`, `ledger`, `metrics_calls_active` |
| API Calling (retired) | `api_calling_retired`, `api_calls` |
| Homer / SIP capture | `homer_pipeline`, `homer_number_search`, `homer_index_search`, `homer_leg_correlation`, `homer_pcap_export`, `homer_west_teardown` |
| Voicemail | `voicemail_api`, `voicemail_auth`, `voicemail_billing`, `voicemail_crypto`, `voicemail_deposit`, `voicemail_retention`, `voicemail_migration54`, `voicemail_migration56` |
| Voicemail transcription | `voicemail_transcription_api`, `_chunking`, `_config`, `_crypto`, `_document`, `_provider`, `_worker` |
| Voicemail outage resilience | `voicemail_outage_crypto`, `voicemail_outage_sealed`, `voicemail_outage_forwarder`, `voicemail_outage_migration58` |
| Visual IVR | `ivr_api`, `ivr_admin_overview`, `ivr_audio`, `ivr_compiler`, `ivr_policy`, `ivr_simulator`, `ivr_migration` |
| IVR Flow assistant | `ivr_assist_api`, `ivr_assist_unit`, `ivr_assist_eval`, `ivr_assist_migration`, `ivr_assist_pre61` |

## Ephemeral PostgreSQL

### How it works

1. `find_pg_bin()` picks the binary directory: `TEST_PG_BIN`, then `pg_ctl` on `PATH`, then known Homebrew and Debian paths.
2. `EphemeralPG(pg_bin, port).start()` runs `initdb` into a temp directory and starts `pg_ctl` with `listen_addresses=''`. The server listens only on a unix socket inside that temp directory.
3. The fixture connects as `postgres` (trust auth) and executes migration files with asyncpg.
4. `stop()` stops the server and deletes the temp directory.

It is vanilla PostgreSQL. There is **no TimescaleDB**, so `docker/postgres/init/01_extensions.sql` is never applied. The two roles it would create are made by hand:

```sql
CREATE ROLE api LOGIN PASSWORD 'api_secret';
CREATE ROLE freeswitch LOGIN PASSWORD 'fs_secret';
```

Tests that need TimescaleDB behaviour (compressed chunks) use a stand-in. See the header of `tests/test_cdr_refresh_call_quality_55.py`.

### The shared harnesses

| Helper | Gives you | Schema it builds |
|---|---|---|
| `voicemail_db.apply_prerequisites(conn)` | Roles + base tables | `02`, `03`, `09`, `17`, `20`, `22`, `24`, `31`, `34`, `39` |
| `voicemail_db.apply_voicemail_schema(conn)` | Voicemail tables | `54`, `56` |
| `voicemail_api_harness.Harness(port)` | PostgreSQL, the API pool as the runtime `api` role, the app with real routers and `JWTAuthMiddleware`, an `httpx.AsyncClient`, tokens, customers `101` / `102` / `103` | Both of the above, plus `66` |
| `admin_redesign_harness.AdminHarness(port)` | Everything in `Harness`, plus `cdrs` and the customers, trunks, numbers and carrier-trunks routers | Adds `05`'s `CREATE TABLE cdrs`, `CDR_COLUMN_MIGRATIONS`, `25`, `26`, `40`, `41`, `42`, `44`, `59`, `60`, then the module's `EXTRA_MIGRATIONS` applied **twice** |
| `cdr_schema.apply_cdr_column_migrations(conn)` | The `cdrs` column migrations on any scratch `cdrs` table, applied twice by default | `23`, `47`, `48`, `50`, `51`, `55`, `60`, `65` |

`Harness` details worth knowing:

- Each module owns one event loop (`Harness.run(coro)`). asyncpg pools are bound to their loop.
- It sets voicemail env to local backends (`VOICEMAIL_KMS_PROVIDER=local`, `VOICEMAIL_STORAGE=memory`) and restores the environment in `stop()`.
- `Harness.start()` is where the "no PostgreSQL" skip is raised.

About 15 older modules (for example `tests/test_carrier_trunks.py`, `tests/test_cdr_search_filters.py`, `tests/test_tenant_redaction.py`) carry their own copy of the PostgreSQL fixture instead of importing `voicemail_db`. New modules should import the shared helpers.

### Migrations not in `CDR_COLUMN_MIGRATIONS`, and why

| Migration | Why it is left out | Who applies it |
|---|---|---|
| `40_carrier_trunks.sql` | Also creates `carrier_trunks`, its seeds and the `carrier_trunk_health` view | Modules that need it apply it explicitly (`tests/test_carrier_trunks.py`, `AdminHarness`) |
| `49_cdr_call_legs_index_cagg.sql` | A `psql` script (`\gset`, `\if`, TimescaleDB-only statements). asyncpg cannot run it | `tests/test_cdr_leg_split.py` runs it through the real `psql` binary |

### Port numbers

Each module passes its own `PORT`. Because the server has no TCP listener, the port only names the socket file. The convention is still one port per module, by range:

| Range | Area |
|---|---|
| 55470–55489 | Voicemail, transcription, customer numbers |
| 55490–55499 | Transcription API |
| 55500–55509 | Tenant hardening, voicemail outage |
| 55520–55529 | Visual IVR and Flow assistant |
| 55540–55549 | Admin redesign |

Pick an unused number: `grep -n "^PORT" tests/*.py`.

## Suite-wide isolation (`tests/conftest.py`)

pytest runs every module in one process, each against a different database. Two per-process caches would leak between modules, so two autouse fixtures reset them:

| Fixture | Resets | Why |
|---|---|---|
| `_fresh_user_status_cache` | `auth.user_status` (the JWT middleware's `users.status` TTL cache) | User `3` in one module's database is not user `3` in the next |
| `_fresh_homer_capability_cache` | `routers.homer` number-index capability (cached 60 s) | A value cached by one test must not route the next test's search |

Both act only if the module is already imported, so they do not change import order. If you add a process-wide cache to the API, add its reset here.

## Fakes

| Fake | Replaces | How it behaves |
|---|---|---|
| `tests/homer_ch_fake.py` | ClickHouse behind `docker/api/src/routers/homer.py` | Parses the router's real SQL (fetch by Call-ID, X-CID scan, fingerprint map) against in-memory rows. Literals are unescaped with ClickHouse rules, so a wrongly escaped value fails the test. `fail` injects HTTP 500 per query kind; `calls` records every request |
| `tests/ivr_assist_fake_ted.py` | The Flow assistant's remote AI step | Checks the wire format strictly (method, path, token header, base64url body without padding), validates the payload against the contract schema in `docs/IVR_ASSIST_INTERFACES.md`, records requests, and answers from a script. `scripted_result` is a deterministic provider |
| `fake_tts` fixture in `tests/test_ivr_api.py` | The `tts` sidecar (`docker/tts/`) | Monkeypatches `services.ivr.tts.list_voices` and `synthesize` |
| Local KMS + memory storage (env set by `Harness`) | Cloud KMS and the voicemail bucket | Real envelope crypto with a local master key; nothing contacts a cloud API |
| A local `ThreadingHTTPServer` in `tests/test_voicemail_outage_forwarder.py` | The East API, as seen by `docker/vm-forwarder/forwarder.py` | Plays the sealed-deposit endpoint and its response table |

## Lua harnesses (`tests/lua/`)

Each harness is a standalone Lua program. It loads the real script from `docker/freeswitch/scripts/`, stubs the FreeSWITCH globals, prints `PASS` / `FAIL` lines, and exits non-zero on any failure. Run them from the repo root.

| Harness | Script under test | Proves |
|---|---|---|
| `onnet_router_harness.lua` | `inbound_router.lua` | On-net routing, caller-ID masking, the API Calling gate, CDR A/B leg vars, failover and no-redial rules |
| `trunk_outbound_cdr_harness.lua` | `trunk_outbound.lua` | B-leg CDR block, failover attempts, session-timer variable |
| `voicemail_harness.lua` | `inbound_router.lua`, `lib/vm_box.lua`, `lib/vm_deposit.lua`, `lib/json.lua` | The voicemail call flow; every shell command the code would run is captured, never executed |
| `ivr_engine_harness.lua` | `inbound_router.lua`, `lib/ivr_engine.lua`, `lib/ivr_prompts.lua`, `lib/media_leg.lua`, `lib/schedule.lua`, `lib/rules.lua` | Every plan fixture through a generic battery; a guard that no customer text reaches a FreeSWITCH `${...}` expansion |
| `ivr_schedule_rules_harness.lua` | `lib/schedule.lua`, `lib/rules.lua` | Time zones, DST edges, business hours, caller checks |
| `ivr_egress_identity_harness.lua` | `inbound_router.lua` against an older copy | Byte-identical RCF egress across a refactor. **Opt-in**: without `BASELINE_REF` or `BASELINE_ROUTER` it prints `SKIPPED` and exits 0 (this is what CI sees) |
| `term_trunks_harness.lua` | `lib/term_trunks.lua` | Trunk cache parsing, Tier 1 ordering, toll-free selection |
| `db_client_harness.lua` | `lib/db_client.lua` | Termination-trunk and customer-grade reads on a fake `luasql`, including error paths |

`ivr_sandbox.lua` is `dofile()`d by the two IVR harnesses. It records every side effect in one ordered event log (`set:`, `exec:`, `answer`, `hangup:`, `log:`, `api:`, `db:`). It does not end in `_harness.lua`, so CI does not run it on its own.

Optional inputs, all environment variables read by the harness itself:

- `IVR_PLAN_DIR=tests/fixtures/ivr lua tests/lua/ivr_engine_harness.lua` runs the engine over the compiler's golden plans.
- `BASELINE_ROUTER=<file>` (`onnet_router_harness.lua`) and `BASELINE_TRUNK=<file>` (`trunk_outbound_cdr_harness.lua`) add a comparison against a pre-change script.

Two pytest modules also shell out to Lua and skip without an interpreter: `tests/test_classify_destination.py` and `tests/test_voicemail_deposit.py`.

## Add a Python test

1. Name the file `tests/test_<feature>.py`. pytest collects it and CI runs it with no workflow change.
2. Put the API on the path at the top of the module:
   ```python
   API_SRC = Path(__file__).resolve().parents[1] / "docker" / "api" / "src"
   sys.path.insert(0, str(API_SRC))
   ```
3. Need a database? Subclass or instantiate `Harness` / `AdminHarness` with an unused `PORT`, in a module-scoped fixture that calls `start()` and `stop()`. Apply your own migration through `EXTRA_MIGRATIONS` so its idempotency is proven.
4. Seed a `users` row for every token you mint (`seed_token_users`).
5. Use explicit `::type` casts in any SQL you write, as the API does. See `docs/agents/DATABASE.md`.
6. Need an outside system? Use or extend a fake from this directory. Do not reach the network.
7. Need a new Python package? Add it to `docker/api/requirements.txt` if the API needs it, otherwise to `tests/requirements.txt`. CI installs only that file.
8. Need a new system tool? Add it to the `Install PostgreSQL 16 and Lua 5.3` step in `.github/workflows/ci.yml` in the same PR.
9. Run it with `-rsx` and confirm the summary shows no skip for your module.

Async tests: either drive coroutines with `Harness.run()`, or mark them `@pytest.mark.asyncio` (`tests/test_cdr_export.py` does; no global asyncio mode is configured).

## Add a Lua harness

1. Name it `tests/lua/<name>_harness.lua`. CI globs `tests/lua/*_harness.lua`.
2. Load the real script with `loadfile` from `docker/freeswitch/scripts/`. Stub only the globals (`session`, `freeswitch`, `os`, `io`).
3. Count failures, print a final `ALL ... PASSED` or `N ... FAILED` line, and `os.exit(1)` on any failure. CI judges only the exit code.
4. Keep it Lua 5.3-compatible.
5. For IVR work, reuse `tests/lua/ivr_sandbox.lua` and add plans to `tests/lua/fixtures/ivr_plans/`.

## When you add a migration

| Change | Test work |
|---|---|
| New `cdrs` column only (`ADD COLUMN IF NOT EXISTS`, index, role-guarded grants) | Append the filename to `CDR_COLUMN_MIGRATIONS` in `tests/cdr_schema.py` |
| Migration that creates other objects | Apply it explicitly in the modules that need it, or add it to `AdminHarness.BASE_MIGRATIONS` |
| Migration that replaces a view or function | Add a test that applies it twice and after its predecessors, as the `test_*_migration*.py` modules do |
| `psql`-only script (meta-commands) | Run it through `Path(PG_BIN, "psql")`, as `tests/test_cdr_leg_split.py` does |

The migration process itself (hand-applied, numbering, re-apply hazards) is in `docs/agents/DATABASE.md` and `docker/postgres/CLAUDE.md`.

## Tests that live elsewhere

CI runs only `pytest tests`, the Lua glob and `scripts/vmalert-pager/test/run_tests.sh`.

| Path | In CI | Notes |
|---|---|---|
| `scripts/vmalert-pager/test/run_tests.sh` | Yes | Drives `vmalert_pager.sh --dry-run` against `file://` fixtures. Needs bash, curl, python3 |
| `docker/carrier-monitor/test_*.py` | **No** | Offline self-checks for the ops-agent. Run by hand: `docker/carrier-monitor/CLAUDE.md` |
| `scripts/backup/test/test_paging_units.py` | **No** | Paging-unit checks |
| `infra/monitoring/test_revup_alert_extractors.py` | **No** | Alert extractor checks |
| `scripts/homer/test_sip_number_index_clickhouse.py` | **No**, by design | Needs a real ClickHouse container |

The full table with run commands is in `docs/agents/TESTING.md` → "Tests outside CI".
