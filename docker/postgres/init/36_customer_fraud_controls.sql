-- ==========================================================================
-- 36_customer_fraud_controls.sql
-- customers.international_calling_enabled + max_concurrent_calls.
--
-- INIT TWIN of docker/postgres/migrations/2026-07-01_customer_fraud_controls.sql.
-- A fresh database gets this schema from init/ (files run in name order on
-- first initdb). The migrations/ file is kept for its history and operator
-- notes; the SQL below is the same statements.
--
-- Idempotent: every statement is IF NOT EXISTS / CREATE OR REPLACE / a
-- repeatable GRANT, so it is safe to re-run by hand on an existing database:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/36_customer_fraud_controls.sql
-- ==========================================================================

ALTER TABLE customers
    ADD COLUMN IF NOT EXISTS international_calling_enabled BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE customers
    ADD COLUMN IF NOT EXISTS max_concurrent_calls INTEGER NOT NULL DEFAULT 30;
