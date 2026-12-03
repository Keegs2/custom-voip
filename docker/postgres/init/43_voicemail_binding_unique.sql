-- ==========================================================================
-- 43_voicemail_binding_unique.sql
-- One mailbox per attached line: UNIQUE (attach_product, attach_ref) on
-- voicemail_box_bindings (binding_type = 'attached').
--
-- Without it the same number could be attached to two mailboxes — of two
-- different customers — and the deposit lookup would pick one of them.
--
-- Dedupe first, SAFELY: for each (attach_product, attach_ref) held by more
-- than one binding, the OLDEST binding (lowest id — the original owner) is
-- kept. The later ones are not thrown away: they are copied to
-- voicemail_binding_duplicates_removed (with when they were removed) and then
-- deleted, so an operator can review and restore one by hand.
--
-- Idempotent: after the first run there are no duplicates left and the index
-- exists. Safe to re-run by hand:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/43_voicemail_binding_unique.sql
--
-- Review what was removed:
--   SELECT * FROM voicemail_binding_duplicates_removed ORDER BY removed_at DESC;
-- ==========================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS voicemail_binding_duplicates_removed (
    id             INT NOT NULL,
    mailbox_id     INT NOT NULL,
    binding_type   VARCHAR(20) NOT NULL,
    did            VARCHAR(20),
    attach_product VARCHAR(20),
    attach_ref     VARCHAR(64),
    created_at     TIMESTAMPTZ,
    kept_binding_id INT NOT NULL,
    removed_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

WITH ranked AS (
    SELECT id, mailbox_id, binding_type, did, attach_product, attach_ref, created_at,
           first_value(id) OVER w AS keep_id,
           row_number()   OVER w AS rn
      FROM voicemail_box_bindings
     WHERE binding_type = 'attached'
       AND attach_product IS NOT NULL
       AND attach_ref IS NOT NULL
    WINDOW w AS (PARTITION BY attach_product, attach_ref ORDER BY id)
), moved AS (
    INSERT INTO voicemail_binding_duplicates_removed
        (id, mailbox_id, binding_type, did, attach_product, attach_ref, created_at, kept_binding_id)
    SELECT id, mailbox_id, binding_type, did, attach_product, attach_ref, created_at, keep_id
      FROM ranked
     WHERE rn > 1
    RETURNING id
)
DELETE FROM voicemail_box_bindings b
 USING moved
 WHERE b.id = moved.id;

CREATE UNIQUE INDEX IF NOT EXISTS uq_vm_binding_attached
    ON voicemail_box_bindings (attach_product, attach_ref)
    WHERE binding_type = 'attached';

GRANT SELECT ON voicemail_binding_duplicates_removed TO api;

COMMIT;
