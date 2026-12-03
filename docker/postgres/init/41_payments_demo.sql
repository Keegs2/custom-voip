-- ==========================================================================
-- 41_payments_demo.sql
-- Payments demo: customers.is_demo, mpp_sessions, demo_scenarios, reset_demo_ledger().
--
-- INIT TWIN of docker/postgres/migrations/2026-07-20_payments_demo.sql.
-- A fresh database gets this schema from init/ (files run in name order on
-- first initdb). The migrations/ file is kept for its history and operator
-- notes; the SQL below is the same statements.
--
-- Idempotent: every statement is IF NOT EXISTS / CREATE OR REPLACE / a
-- repeatable GRANT, so it is safe to re-run by hand on an existing database:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/41_payments_demo.sql
-- ==========================================================================

BEGIN;

-- ---------------------------------------------------------------------------
-- 1) customers.is_demo — marks a customer as demo-seeded. The Reset endpoint
--    (§9) deletes ledger/payment/mpp/auto-recharge rows ONLY for is_demo
--    customers, so the demo is physically isolated from real tenants. Defaults
--    false: every existing (real) customer is NOT a demo customer.
-- ---------------------------------------------------------------------------
ALTER TABLE customers ADD COLUMN IF NOT EXISTS is_demo BOOLEAN NOT NULL DEFAULT false;

-- Fast "find the demo customers" lookup used by seed/reset/state.
CREATE INDEX IF NOT EXISTS idx_customers_is_demo
    ON customers(is_demo) WHERE is_demo;

-- ---------------------------------------------------------------------------
-- 2) mpp_sessions — Stripe MPP agent "tab" (design §4 Rail B / §9 story 4).
--    An autonomous agent opens a spend-limited session, streams micro-charges
--    (each accumulates into total_charged), then the tab settles as ONE ledger
--    entry. Everything is DECIMAL dollars; the provider converts at ITS seam.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mpp_sessions (
    id               BIGSERIAL PRIMARY KEY,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    -- Provider session handle (mpp_sess_… for the demo; a real SPT session later).
    provider         VARCHAR(20) NOT NULL DEFAULT 'stripe_mpp',
    provider_session_id TEXT,
    -- Hard spend ceiling for the session; a charge that would exceed it is refused.
    spend_limit      DECIMAL(12,4) NOT NULL,
    -- Running tab: SUM of accepted micro-charges so far (money the agent owes).
    total_charged    DECIMAL(12,4) NOT NULL DEFAULT 0,
    charge_count     INT NOT NULL DEFAULT 0,
    currency         VARCHAR(3) NOT NULL DEFAULT 'USD',
    status           VARCHAR(20) NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'settled', 'closed', 'expired')),
    -- What the agent/session is for (display in the exec dashboard).
    label            TEXT,
    -- Ledger + provider refs stamped at settlement.
    settlement_ref   TEXT,             -- pi_… stamped when the tab settles
    metadata         JSONB,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    settled_at       TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mpp_sessions_customer
    ON mpp_sessions(customer_id, created_at DESC);
-- "Active tabs" panel: open sessions for a customer.
CREATE INDEX IF NOT EXISTS idx_mpp_sessions_open
    ON mpp_sessions(customer_id) WHERE status = 'open';

-- ---------------------------------------------------------------------------
-- 3) demo_scenarios — thin audit of which demo control buttons fired, so the
--    exec state view can render a recent-activity trail ("seeded 2m ago",
--    "call-drain fired auto-recharge $50", …). Not on any money path.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS demo_scenarios (
    id           BIGSERIAL PRIMARY KEY,
    customer_id  INT REFERENCES customers(id) ON DELETE CASCADE,
    scenario     VARCHAR(40) NOT NULL,   -- seed | call_drain | agent_usage | decline | topup | mpp | reset
    detail       JSONB,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_demo_scenarios_created
    ON demo_scenarios(created_at DESC);

-- ---------------------------------------------------------------------------
-- 4) reset_demo_ledger() — SECURITY DEFINER purge of ONLY demo-customer ledger
--    rows. `ledger_entries` is append-only for the `api` role (Wave-1 migration
--    grants SELECT+INSERT only — NO DELETE), which is the whole point: a real
--    customer's ledger can never be mutated by the app. But the demo Reset MUST
--    clear the demo customer's ledger. We reconcile these with a SECURITY DEFINER
--    function that runs as the function OWNER (the migration runner / table owner)
--    and deletes ledger rows ONLY for customers flagged is_demo. The `api` role is
--    granted EXECUTE on it — so the app can reset the DEMO ledger WITHOUT gaining
--    any ability to delete a real customer's entries. The WHERE clause is the hard
--    guard: is_demo = true, always.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION reset_demo_ledger()
RETURNS INT
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_deleted INT;
BEGIN
    DELETE FROM ledger_entries le
    USING customers c
    WHERE le.customer_id = c.id
      AND c.is_demo = true;   -- HARD GUARD: only demo customers, never a real one
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END;
$$;

-- ---------------------------------------------------------------------------
-- 5) GRANTs — least privilege. The demo tables get full CRUD for `api` (the
--    application role); reset needs DELETE on them. `customers.is_demo` needs no
--    new grant (the existing table-level GRANT on customers covers new columns).
--    The demo-ledger purge is via EXECUTE on the SECURITY DEFINER function above,
--    NOT a DELETE grant on ledger_entries (append-only stays intact for `api`).
--    FreeSWITCH gets NOTHING new — the demo never touches the call path.
--    Re-running these GRANTs is harmless (idempotent).
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE mpp_sessions TO api;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE demo_scenarios TO api;

GRANT USAGE, SELECT ON SEQUENCE mpp_sessions_id_seq TO api;
GRANT USAGE, SELECT ON SEQUENCE demo_scenarios_id_seq TO api;

-- The app resets the demo ledger only through this guarded function.
GRANT EXECUTE ON FUNCTION reset_demo_ledger() TO api;

COMMIT;
