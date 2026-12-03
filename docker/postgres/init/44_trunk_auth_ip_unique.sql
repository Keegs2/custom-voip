-- ==========================================================================
-- 44_trunk_auth_ip_unique.sql
-- A source address authenticates exactly ONE trunk: UNIQUE (ip_address) on
-- trunk_auth_ips, across all customers (contract C6).
--
-- The old constraint was UNIQUE (trunk_id, ip_address): two customers could
-- register the same address, and which trunk (and which customer's bill) a
-- call landed on was decided by row order.
--
-- Dedupe first, SAFELY: for each address held by more than one row, the
-- OLDEST row (lowest id — the original owner) is kept. The later rows are
-- copied to trunk_auth_ip_duplicates_removed (with when they were removed)
-- and then deleted, so an operator can review them and contact the customer.
--
-- Idempotent: after the first run there are no duplicates left and the index
-- exists. Safe to re-run by hand:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/44_trunk_auth_ip_unique.sql
--
-- Review what was removed:
--   SELECT * FROM trunk_auth_ip_duplicates_removed ORDER BY removed_at DESC;
-- ==========================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS trunk_auth_ip_duplicates_removed (
    id            INT NOT NULL,
    trunk_id      INT NOT NULL,
    customer_id   INT,
    ip_address    INET NOT NULL,
    description   VARCHAR(100),
    kept_row_id   INT NOT NULL,
    removed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

WITH ranked AS (
    SELECT a.id, a.trunk_id, t.customer_id, a.ip_address, a.description,
           first_value(a.id) OVER w AS keep_id,
           row_number()      OVER w AS rn
      FROM trunk_auth_ips a
      LEFT JOIN sip_trunks t ON t.id = a.trunk_id
    WINDOW w AS (PARTITION BY a.ip_address ORDER BY a.id)
), moved AS (
    INSERT INTO trunk_auth_ip_duplicates_removed
        (id, trunk_id, customer_id, ip_address, description, kept_row_id)
    SELECT id, trunk_id, customer_id, ip_address, description, keep_id
      FROM ranked
     WHERE rn > 1
    RETURNING id
)
DELETE FROM trunk_auth_ips a
 USING moved
 WHERE a.id = moved.id;

CREATE UNIQUE INDEX IF NOT EXISTS uq_trunk_auth_ip_global
    ON trunk_auth_ips (ip_address);

GRANT SELECT ON trunk_auth_ip_duplicates_removed TO api;

COMMIT;
