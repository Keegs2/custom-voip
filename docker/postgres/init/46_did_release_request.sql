-- ==========================================================================
-- 46_did_release_request.sql
-- A customer can ASK for one of its numbers to be released
-- (POST /numbers/{did}/release-request). The request does not unassign
-- anything: the number keeps working until an administrator releases it
-- (POST /numbers/{did}/unassign). The request is recorded on the inventory
-- row so the admin inventory shows it.
--
-- No existing did_inventory status fits (changing status would stop the
-- number routing), so two nullable columns are added.
--
-- Idempotent (ADD COLUMN IF NOT EXISTS). Safe to re-run by hand:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/46_did_release_request.sql
-- ==========================================================================

ALTER TABLE did_inventory ADD COLUMN IF NOT EXISTS release_requested_at TIMESTAMPTZ;
ALTER TABLE did_inventory ADD COLUMN IF NOT EXISTS release_requested_by INT
    REFERENCES users(id) ON DELETE SET NULL;

COMMENT ON COLUMN did_inventory.release_requested_at IS
    'Set when the owning customer asks for the number to be released. NULL = no '
    'request. Cleared when the number is unassigned or assigned again.';

CREATE INDEX IF NOT EXISTS idx_did_inv_release_requested
    ON did_inventory (release_requested_at)
    WHERE release_requested_at IS NOT NULL;
