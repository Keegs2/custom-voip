#!/bin/bash
# ==========================================================================
# OBSOLETE (marked 2026-12-22) - DO NOT RUN; it no longer works.
# Why: it only chains the other obsolete scripts in this directory
# (test_rcf.sh and test_rating.sh), neither of which authenticates.
# It is NOT the project's test suite.
# Use instead: docs/agents/TESTING.md - `python3 -m pytest tests -q -rs`, the
# `lua tests/lua/*_harness.lua` harnesses and `npm run build` in docker/ui/app.
# ==========================================================================
# Run All Tests for Voice Platform
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=============================================="
echo "  Voice Platform - Full Test Suite"
echo "=============================================="
echo ""

# Check if services are running
echo "Checking if services are running..."
if ! docker compose ps | grep -q "voip-api.*Up"; then
    echo "ERROR: Services not running. Start with: docker compose up -d"
    exit 1
fi

echo "All services are running."
echo ""

# Wait for services to be ready
echo "Waiting for services to be ready..."
sleep 5

# Run tests
echo ""
echo "=============================================="
echo "  Test 1: RCF Functionality"
echo "=============================================="
bash "$SCRIPT_DIR/test_rcf.sh" || echo "RCF tests had some failures"

# API Calling (scripts/test_api_calling.sh) is NOT run: the product is RETIRED
# (2026-09) and /v1/calls is unmounted unless the API runs with
# API_CALLING_ENABLED=true. Run that script by hand against such an API.

echo ""
echo "=============================================="
echo "  Test 2: Call Rating"
echo "=============================================="
bash "$SCRIPT_DIR/test_rating.sh" || echo "Rating tests had some failures"

echo ""
echo "=============================================="
echo "  Test Suite Complete"
echo "=============================================="
