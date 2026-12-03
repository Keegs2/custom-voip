# RevUp test targets (Phase 0 safety net)
#
# Quick start:
#   make test           # everything that runs without the live stack
#   make test-lua       # FreeSWITCH Lua characterization tests
#   make test-lessons   # SIP/FreeSWITCH "hard-won lessons" regression guard
#   make test-homer     # existing Homer pipeline acceptance tests
#   make test-api       # API security/contract tests (no live stack)
#
# Python test dependencies:  python3 -m pip install -r tests/requirements.txt
# The database-backed API tests build a throwaway PostgreSQL from
# docker/postgres/init/ and SKIP when no PostgreSQL binaries are found — set
# TEST_PG_BIN=/path/to/postgresql/bin (read the -rs summary).
#
# SIPp integration scenarios are NOT run here (they need the live docker compose
# stack + provisioned DB rows). See docker/sipp/scenarios/README.md.

# Pick a Lua interpreter (5.4 or 5.3) for the bundled fallback runner.
LUA := $(shell command -v lua 2>/dev/null || command -v lua5.4 2>/dev/null || command -v lua5.3 2>/dev/null)
PYTEST := python3 -m pytest

.PHONY: test test-lua test-lessons test-homer test-api help

help:
	@echo "Targets: test | test-lua | test-lessons | test-homer | test-api"

# ---- FreeSWITCH Lua characterization tests ----
# Prefer real busted; fall back to the bundled pure-Lua runner (busted shim).
test-lua:
	@if command -v busted >/dev/null 2>&1; then \
		echo ">> busted tests/lua/spec"; \
		busted tests/lua/spec; \
	elif [ -n "$(LUA)" ]; then \
		echo ">> $(LUA) tests/lua/run.lua  (busted not installed; using bundled runner)"; \
		echo "   (install full runner with: luarocks install busted)"; \
		$(LUA) tests/lua/run.lua; \
	else \
		echo "ERROR: no 'busted' and no 'lua' interpreter found."; \
		echo "Install one: 'brew install lua' and/or 'luarocks install busted'."; \
		exit 1; \
	fi

# ---- SIP / FreeSWITCH lessons regression guard ----
test-lessons:
	$(PYTEST) tests/lessons/test_sip_lessons.py -v

# ---- Existing Homer pipeline acceptance tests ----
test-homer:
	$(PYTEST) tests/test_homer_pipeline.py -v

# ---- API tests that need no live stack ----
# Security contracts of the unified remediation (token types, directory
# endpoint, writer/product gates, redaction, validators, ownership rules, fresh
# database + idempotent init scripts) plus the existing stack-free API suites.
API_STACK_FREE_TESTS := \
	tests/test_remediation_unit.py \
	tests/test_remediation_db.py \
	tests/test_bots_unit.py \
	tests/test_bots_db.py \
	tests/test_conference_live.py \
	tests/test_esl_consumer.py \
	tests/test_ledger.py \
	tests/test_payments_demo.py \
	tests/test_payments_provider.py \
	tests/test_queues_fifo.py \
	tests/test_webhook_signing.py \
	tests/lessons/test_api_lessons.py \
	tests/lessons/test_db_lessons.py

test-api:
	$(PYTEST) $(API_STACK_FREE_TESTS) -q -rs

# ---- Everything runnable without the live stack ----
test: test-lua test-lessons test-homer test-api test-bab
	@echo ""
	@echo "All Phase 0 offline test suites passed."

# Build-a-Bot call helper (standard library only; the image runs Python 3.11).
.PHONY: test-bab
test-bab:
	python3 -B -m unittest discover -s docker/freeswitch/scripts/bab/tests -t docker/freeswitch/scripts
