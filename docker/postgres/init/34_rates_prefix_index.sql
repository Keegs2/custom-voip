-- ==========================================================================
-- 34_rates_prefix_index.sql
-- Rate-lookup composite index on rates(rate_table_id, prefix).
--
-- INIT TWIN of docker/postgres/migrations/2026-06-10_rates_prefix_index.sql.
-- A fresh database gets this schema from init/ (files run in name order on
-- first initdb). The migrations/ file is kept for its history and operator
-- notes; the SQL below is the same statements.
--
-- Idempotent: every statement is IF NOT EXISTS / CREATE OR REPLACE / a
-- repeatable GRANT, so it is safe to re-run by hand on an existing database:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/34_rates_prefix_index.sql
-- ==========================================================================

CREATE INDEX IF NOT EXISTS idx_rates_table_prefix
    ON rates (rate_table_id, prefix text_pattern_ops);
