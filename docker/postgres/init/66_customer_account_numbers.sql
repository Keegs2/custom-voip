-- ==========================================================================
-- 66_customer_account_numbers.sql
-- Account numbers on the customer record, so TED can find, show and edit a
-- customer by account number.
--
-- WHAT THIS DOES (one transaction, idempotent — re-running is a no-op):
--   Five nullable TEXT columns on customers. No default, no backfill, no
--   index (TED reads the whole customer list and filters it itself), and not
--   unique: two customers may share a number. Each has a named CHECK; a NULL
--   always passes (a CHECK refuses only FALSE).
--     macnum                     8 digits, zero-padded, not 00000000
--     parent_macnum              same rule, the parent account's MACNUM
--     salesforce_account_id      exactly 18 ASCII letters or digits
--     connectwise_account_number at most 64 characters, no format rule
--     connectwise_company_id     at most 64 characters, no format rule
--   The API (routers/customers.py) pads and validates before writing; the
--   CHECKs are the backstop. In a PostgreSQL regex `$` matches only at the
--   very end of the value (never before a trailing newline), and COLLATE "C"
--   with explicit ranges keeps the match ASCII-only in any locale.
--   Staff only: tenants never receive these columns
--   (services/tenant_redaction.py FORBIDDEN_TENANT_CUSTOMER_KEYS).
--
-- LOCKING: customers is read on the call path — East FreeSWITCH and the API
-- read the PRIMARY directly, and the lock is WAL-replayed on every zone
-- replica. Adding a nullable column rewrites nothing; each CHECK scans a tiny
-- table (milliseconds). The ALTERs take a brief ACCESS EXCLUSIVE lock, and a
-- WAITING request already queues every new call-setup read behind it, so
-- lock_timeout = 1s makes the migration fail fast instead. Before applying:
--   * apply at low traffic;
--   * check for long or idle-in-transaction sessions holding customers:
--       sudo -u postgres psql -d voip -c "SELECT pid, state, xact_start, query FROM pg_stat_activity WHERE state LIKE 'idle in transaction%' OR (xact_start < now() - interval '10 seconds' AND state <> 'idle')"
--   * on "canceling statement due to lock timeout", just re-run the file —
--     it is one transaction (nothing half-applied) and idempotent.
--
-- ORDER: apply BEFORE the new API build. That build SELECTs these columns for
-- staff (customer list, get, create, update); without them those answer 500.
-- The OLD API keeps working after this migration: it names its columns
-- explicitly, and every new column is nullable. Nothing on the media VMs or
-- SBCs reads these columns.
--
-- PRODUCTION NOTE: init scripts only run on the first initdb of a fresh data
-- directory. Apply MANUALLY on the bare-metal East primary (services VM) as a
-- SUPERUSER; it replicates to every zone replica:
--     hostname | grep -q '^services$' && sudo -u postgres psql -d voip -v ON_ERROR_STOP=on -f /opt/revup/docker/postgres/init/66_customer_account_numbers.sql
--
-- Verification (after applying):
--     hostname | grep -q '^services$' && sudo -u postgres psql -d voip -f /opt/revup/scripts/db/check_migrations.sql
--   Expect "66_customer_account_numbers | applied".
-- Rollback: roll the API back and leave the columns (nullable, inert). Never
-- drop them while an API build that selects them is running.
-- ==========================================================================

BEGIN;

SET LOCAL lock_timeout = '1s';

ALTER TABLE customers
    ADD COLUMN IF NOT EXISTS macnum TEXT,
    ADD COLUMN IF NOT EXISTS parent_macnum TEXT,
    ADD COLUMN IF NOT EXISTS salesforce_account_id TEXT,
    ADD COLUMN IF NOT EXISTS connectwise_account_number TEXT,
    ADD COLUMN IF NOT EXISTS connectwise_company_id TEXT;

DO $$
DECLARE
    chk RECORD;
BEGIN
    FOR chk IN
        SELECT * FROM (VALUES
            ('customers_macnum_check',
             $c$macnum COLLATE "C" ~ '^[0-9]{8}$' AND macnum <> '00000000'$c$),
            ('customers_parent_macnum_check',
             $c$parent_macnum COLLATE "C" ~ '^[0-9]{8}$' AND parent_macnum <> '00000000'$c$),
            ('customers_salesforce_account_id_check',
             $c$salesforce_account_id COLLATE "C" ~ '^[0-9A-Za-z]{18}$'$c$),
            ('customers_connectwise_account_number_check',
             $c$char_length(connectwise_account_number) <= 64$c$),
            ('customers_connectwise_company_id_check',
             $c$char_length(connectwise_company_id) <= 64$c$)
        ) AS v(name, expr)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'customers'::regclass
                          AND conname = chk.name) THEN
            EXECUTE format('ALTER TABLE customers ADD CONSTRAINT %I CHECK (%s)',
                           chk.name, chk.expr);
        END IF;
    END LOOP;
END
$$;

COMMENT ON COLUMN customers.macnum IS
    'Granite account number (MACNUM; Salesforce''s "account number" is the same value). 8 digits, zero-padded. Not unique. Staff only (66).';
COMMENT ON COLUMN customers.parent_macnum IS
    'The parent account''s MACNUM. 8 digits, zero-padded. Staff only (66).';
COMMENT ON COLUMN customers.salesforce_account_id IS
    'Salesforce record ID: exactly 18 ASCII letters or digits, case-sensitive. Staff only (66).';
COMMENT ON COLUMN customers.connectwise_account_number IS
    'ConnectWise account number: free text, at most 64 characters (final format not known yet). Staff only (66).';
COMMENT ON COLUMN customers.connectwise_company_id IS
    'ConnectWise''s own company ID: free text, at most 64 characters. Staff only (66).';

COMMIT;
