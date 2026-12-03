-- ==========================================================================
-- 45_cps_tier_changes_nullable.sql
-- Let a customer's CPS tier be REMOVED (contract C6:
-- DELETE /customers/{id}/tier?tier_type=trunk|api).
--
-- cps_tier_changes.new_tier_id was NOT NULL, and trg_log_tier_change logs
-- every tier change — so setting customers.trunk_tier_id / api_tier_id to
-- NULL made the trigger's INSERT fail and the whole UPDATE roll back. A
-- removal is a change like any other: it is logged with new_tier_id NULL.
--
-- Idempotent (DROP NOT NULL on an already-nullable column is a no-op). Safe
-- to re-run by hand:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/45_cps_tier_changes_nullable.sql
-- ==========================================================================

ALTER TABLE cps_tier_changes ALTER COLUMN new_tier_id DROP NOT NULL;
