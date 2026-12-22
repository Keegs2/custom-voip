-- DID Assignment for UCaaS Extensions
-- Depends on: 10_schema_ucaas.sql (extensions table)
--
-- Links an E.164 DID to an extension as the user's "personal business number":
--   - Outbound caller ID on PSTN calls
--   - Inbound routing target (ring this extension when the DID is called)
--   - Displayed in the directory / chat user picker
--
-- This is separate from product DID tables (rcf_numbers, api_dids, trunk_dids)
-- which serve specific revenue-generating products.

-- The `extensions` table belongs to the UCaaS schema (10_schema_ucaas.sql), which
-- exists only on the `unified` branch. On RCF-V1 there is no such table, and a
-- bare ALTER here stopped a fresh `initdb` at this file, so nothing after it
-- (14 onward) was ever applied to a new local database. Guarded: a no-op when
-- the table is absent, unchanged behaviour when it is present.
DO $$
BEGIN
    IF to_regclass('public.extensions') IS NULL THEN
        RAISE NOTICE '11a: no extensions table on this branch, skipping';
        RETURN;
    END IF;

    -- Add assigned_did column to extensions
    ALTER TABLE extensions ADD COLUMN IF NOT EXISTS assigned_did VARCHAR(20);

    -- Partial unique index: each DID can only be assigned to one extension,
    -- but many extensions may have NULL (no DID assigned).
    CREATE UNIQUE INDEX IF NOT EXISTS idx_extensions_did
        ON extensions(assigned_did) WHERE assigned_did IS NOT NULL;
END
$$;
