-- 50_pv_delivery.sql — Programmable Voice: delivery and money
-- (docs/PV_FOUNDATION_CONTRACT.md K2 script 50, K5, K7, K8)
--
-- Runs after 49_pv_core.sql (pv_calls, pv_call_events).
--
-- Creates:
--   pv_signing_secrets          a customer's webhook signing secrets (at most
--                               two unretired: the old and the new during a
--                               rotation); seeded from
--                               customers.webhook_signing_secret, which is no
--                               longer read by Programmable Voice
--   pv_fs_signing_secret        the view FreeSWITCH reads (unretired secrets,
--                               newest first); the freeswitch role gets the
--                               view and nothing of the table
--   pv_webhook_outbox           one row per callback to deliver (the delivery
--                               a customer sees; its id is X-Crag-Event-Id)
--   pv_webhook_deliveries       one row per attempt (the delivery log)
--   pv_rate_destination, pv_tariff, pv_per_call_fee, pv_affordable_seconds
--                               rating helpers
--   pv_max_call_seconds, pv_max_inbound_seconds
--                               seconds the customer's balance buys (api and
--                               freeswitch may execute them)
--   pv_rate_call                rates one Programmable Voice leg exactly once
--   rate_cdr                    superseded: product_type 'api' goes through
--                               pv_rate_call; every other product is rated as
--                               in 40_payments_ledger.sql, with the UPDATE of
--                               cdrs bounded by the CDR's start_time
--
-- Idempotent: safe to run on an existing database (by hand, psql -v
-- ON_ERROR_STOP=1 -f) and on a fresh init in file order. Never drops a table or
-- a column.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------------------
-- Signing secrets
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_signing_secrets (
    id          BIGSERIAL PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    secret      TEXT NOT NULL CHECK (length(secret) >= 8),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    retired_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pv_signing_secrets_customer
    ON pv_signing_secrets (customer_id, created_at DESC);

-- Each customer's existing secret becomes their first one. A customer that
-- already has any row here (even a retired one) is left alone, so a re-run
-- never brings a retired or replaced secret back.
INSERT INTO pv_signing_secrets (customer_id, secret)
SELECT c.id, c.webhook_signing_secret
  FROM customers c
 WHERE length(COALESCE(c.webhook_signing_secret, '')) >= 8
   AND NOT EXISTS (SELECT 1 FROM pv_signing_secrets s WHERE s.customer_id = c.id);

-- A new customer gets a first secret whichever code path creates it.
CREATE OR REPLACE FUNCTION pv_first_signing_secret()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    INSERT INTO pv_signing_secrets (customer_id, secret)
    VALUES (NEW.id,
            CASE WHEN length(COALESCE(NEW.webhook_signing_secret, '')) >= 8
                 THEN NEW.webhook_signing_secret
                 ELSE encode(gen_random_bytes(32), 'hex') END);
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_pv_first_signing_secret ON customers;
CREATE TRIGGER trg_pv_first_signing_secret
    AFTER INSERT ON customers
    FOR EACH ROW EXECUTE FUNCTION pv_first_signing_secret();

CREATE OR REPLACE VIEW pv_fs_signing_secret AS
SELECT customer_id, secret, created_at
  FROM pv_signing_secrets
 WHERE retired_at IS NULL
 ORDER BY created_at DESC, id DESC;

-- ---------------------------------------------------------------------------
-- Callback delivery (K7)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_webhook_outbox (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Insert order. Callbacks of one call are sent in this order: a row is
    -- not claimed while an earlier row of the same call is unfinished.
    seq                BIGSERIAL NOT NULL UNIQUE,
    customer_id        INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    call_sid           TEXT NOT NULL,
    kind               TEXT NOT NULL CHECK (kind IN ('status', 'recording')),
    event              TEXT NOT NULL,
    sequence_number    INT NOT NULL,
    url                TEXT NOT NULL,
    method             TEXT NOT NULL DEFAULT 'POST' CHECK (method IN ('POST', 'GET')),
    -- The form-encoded parameters, fixed when the callback is queued.
    body               TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'sending', 'delivered', 'failed')),
    attempts           INT NOT NULL DEFAULT 0,
    next_attempt_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    claimed_at         TIMESTAMPTZ,
    last_status_code   INT,
    last_latency_ms    INT,
    last_error         TEXT,
    last_response_body TEXT,
    replay_of          UUID REFERENCES pv_webhook_outbox(id) ON DELETE SET NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at       TIMESTAMPTZ,
    finished_at        TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pv_outbox_due
    ON pv_webhook_outbox (next_attempt_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_pv_outbox_unfinished
    ON pv_webhook_outbox (call_sid, seq) WHERE status IN ('pending', 'sending');
CREATE INDEX IF NOT EXISTS idx_pv_outbox_customer
    ON pv_webhook_outbox (customer_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_pv_outbox_call
    ON pv_webhook_outbox (call_sid, seq);

CREATE TABLE IF NOT EXISTS pv_webhook_deliveries (
    id            BIGSERIAL PRIMARY KEY,
    outbox_id     UUID NOT NULL REFERENCES pv_webhook_outbox(id) ON DELETE CASCADE,
    attempt       INT NOT NULL,
    at            TIMESTAMPTZ NOT NULL,
    status_code   INT,
    latency_ms    INT,
    error         TEXT,
    response_body TEXT
);

CREATE INDEX IF NOT EXISTS idx_pv_deliveries_outbox
    ON pv_webhook_deliveries (outbox_id, attempt);

-- ---------------------------------------------------------------------------
-- Rating helpers
-- ---------------------------------------------------------------------------

-- The digits a rate prefix is matched against: rate prefixes carry no '+', and
-- a ten-digit number without '+' is a NANP national number.
CREATE OR REPLACE FUNCTION pv_rate_destination(p_number TEXT)
RETURNS TEXT
LANGUAGE sql IMMUTABLE
AS $$
    SELECT CASE
             WHEN p_number LIKE '+%' THEN d.digits
             WHEN length(d.digits) = 10 THEN '1' || d.digits
             ELSE d.digits
           END
      FROM (SELECT regexp_replace(COALESCE(p_number, ''), '\D', '', 'g') AS digits) d;
$$;

-- The customer's rate for a number: their assigned rate table for that
-- direction, else the table flagged is_default. No row when nothing matches;
-- callers never substitute a rate.
CREATE OR REPLACE FUNCTION pv_tariff(p_customer_id INT, p_inbound BOOLEAN, p_number TEXT)
RETURNS TABLE(rate_per_min DECIMAL, cost_per_min DECIMAL, connection_fee DECIMAL,
              min_duration INT, increment INT)
LANGUAGE sql STABLE
AS $$
    SELECT r.rate_per_min, r.cost_per_min, COALESCE(r.connection_fee, 0),
           GREATEST(COALESCE(r.min_duration, 0), 0), GREATEST(COALESCE(r.increment, 1), 1)
      FROM get_rate(
               COALESCE(
                   (SELECT CASE WHEN p_inbound THEN a.inbound_rate_table_id
                                ELSE a.outbound_rate_table_id END
                      FROM customer_rate_assignments a
                     WHERE a.customer_id = p_customer_id),
                   (SELECT t.id FROM rate_tables t WHERE t.is_default ORDER BY t.id LIMIT 1)),
               pv_rate_destination(p_number)::varchar) r
     WHERE pv_rate_destination(p_number) <> '';
$$;

-- The per-call fee of the customer's API tier. No tier, no fee.
CREATE OR REPLACE FUNCTION pv_per_call_fee(p_customer_id INT)
RETURNS DECIMAL
LANGUAGE sql STABLE
AS $$
    SELECT COALESCE(
        (SELECT t.per_call_fee
           FROM customers c JOIN cps_tiers t ON t.id = c.api_tier_id
          WHERE c.id = p_customer_id), 0);
$$;

-- Whole seconds `p_available` buys at a rate, in the rate's increments, so a
-- call cut at this length is billed at most `p_available`. 0 when it does not
-- cover the connection fee and the minimum duration.
CREATE OR REPLACE FUNCTION pv_affordable_seconds(
    p_available DECIMAL, p_rate_per_min DECIMAL, p_connection_fee DECIMAL,
    p_min_duration INT, p_increment INT)
RETURNS INT
LANGUAGE plpgsql IMMUTABLE
AS $$
DECLARE
    v_left    DECIMAL := p_available - p_connection_fee;
    v_seconds DECIMAL;
BEGIN
    IF v_left IS NULL OR v_left <= 0 THEN
        RETURN 0;
    END IF;
    IF p_rate_per_min <= 0 THEN
        RETURN 14400;
    END IF;
    v_seconds := floor(v_left * 60 / p_rate_per_min);
    v_seconds := floor(v_seconds / p_increment) * p_increment;
    IF v_seconds < p_min_duration THEN
        RETURN 0;
    END IF;
    RETURN LEAST(v_seconds, 14400)::int;
END;
$$;

-- Seconds an outbound leg to `destination` may last: available balance
-- (balance + credit limit) minus the per-call fee and the connection fee, at
-- the customer's outbound rate. 0 when the customer is not active or the
-- destination has no rate. Clamped to [0, 14400].
CREATE OR REPLACE FUNCTION pv_max_call_seconds(customer_id INT, destination TEXT)
RETURNS INT
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_available DECIMAL;
    v_rate      RECORD;
BEGIN
    SELECT COALESCE(c.balance, 0) + COALESCE(c.credit_limit, 0)
      INTO v_available
      FROM customers c
     WHERE c.id = pv_max_call_seconds.customer_id AND c.status = 'active';
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    SELECT * INTO v_rate
      FROM pv_tariff(pv_max_call_seconds.customer_id, false, pv_max_call_seconds.destination);
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    RETURN pv_affordable_seconds(
        v_available - pv_per_call_fee(pv_max_call_seconds.customer_id),
        v_rate.rate_per_min, v_rate.connection_fee, v_rate.min_duration, v_rate.increment);
END;
$$;

-- Seconds an inbound leg may last. The function is not told which number was
-- called, so it answers for the customer's most expensive enabled API number,
-- and 0 when any of them has no inbound rate (a call to it could not be
-- billed) or the customer has none.
CREATE OR REPLACE FUNCTION pv_max_inbound_seconds(customer_id INT)
RETURNS INT
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_available DECIMAL;
    v_numbers   INT;
    v_rated     INT;
    v_seconds   INT;
BEGIN
    SELECT COALESCE(c.balance, 0) + COALESCE(c.credit_limit, 0)
      INTO v_available
      FROM customers c
     WHERE c.id = pv_max_inbound_seconds.customer_id AND c.status = 'active';
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    SELECT count(*), count(t.rate_per_min),
           min(pv_affordable_seconds(v_available, t.rate_per_min, t.connection_fee,
                                     t.min_duration, t.increment))
      INTO v_numbers, v_rated, v_seconds
      FROM api_dids d
      LEFT JOIN LATERAL pv_tariff(d.customer_id, true, d.did) t ON true
     WHERE d.customer_id = pv_max_inbound_seconds.customer_id AND d.enabled;
    IF v_numbers = 0 OR v_rated < v_numbers THEN
        RETURN 0;
    END IF;
    RETURN v_seconds;
END;
$$;

-- ---------------------------------------------------------------------------
-- pv_rate_call — rate one Programmable Voice leg, exactly once (K8)
--
-- Runs in the caller's transaction. The pv_calls row is locked, so concurrent
-- calls for the same leg run one after the other and the second finds
-- rated_at set. In that one transaction: the CDR is updated (bounded by its
-- start_time, so no other chunk is touched), the balance moves, one `usage`
-- ledger entry keyed by the call is appended, and pv_calls gets its price.
--
-- The charge is the connection fee and the per-minute rate in the rate's
-- increments (answered legs only), plus the per-call fee of an API-placed
-- leg, rounded to the ledger's four decimals so price, ledger entry and
-- balance movement are the same amount.
--
-- Returns the price, or NULL when nothing was rated: no pv_calls row, no CDR,
-- already rated, or an answered leg whose destination has no rate (left
-- unrated, with an `unrated` note in the call's timeline).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION pv_rate_call(p_uuid VARCHAR(64), p_start_time TIMESTAMPTZ)
RETURNS DECIMAL
LANGUAGE plpgsql
AS $$
DECLARE
    v_call_sid    TEXT := 'CA' || replace(lower(p_uuid), '-', '');
    v_call        RECORD;
    v_billsec     INT;
    v_rate        RECORD;
    v_rate_per_min DECIMAL;
    v_connection  DECIMAL := 0;
    v_billed      INT := 0;
    v_usage       DECIMAL := 0;
    v_carrier     DECIMAL := 0;
    v_fee         DECIMAL := 0;
    v_price       DECIMAL;
    v_new_balance DECIMAL;
BEGIN
    SELECT c.customer_id, c.direction, c.to_number, c.rated_at
      INTO v_call
      FROM pv_calls c
     WHERE c.call_sid = v_call_sid
       FOR UPDATE;
    IF NOT FOUND OR v_call.rated_at IS NOT NULL THEN
        RETURN NULL;
    END IF;

    SELECT (d.billable_ms / 1000)
      INTO v_billsec
      FROM cdrs d
     WHERE d.uuid = p_uuid AND d.start_time = p_start_time AND d.rated_at IS NULL;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_billsec > 0 THEN
        SELECT * INTO v_rate
          FROM pv_tariff(v_call.customer_id, v_call.direction = 'inbound', v_call.to_number);
        IF NOT FOUND THEN
            INSERT INTO pv_call_events (event_id, call_sid, customer_id, at, type, detail)
            VALUES (md5('pv-unrated:' || v_call_sid)::uuid::text, v_call_sid,
                    v_call.customer_id, NOW(), 'unrated',
                    jsonb_build_object('reason', 'no_rate'))
            ON CONFLICT (event_id) DO NOTHING;
            RETURN NULL;
        END IF;
        v_rate_per_min := v_rate.rate_per_min;
        v_connection := v_rate.connection_fee;
        v_billed := (ceil(GREATEST(v_billsec, v_rate.min_duration)::decimal / v_rate.increment)
                     * v_rate.increment)::int;
        v_usage := v_connection + v_billed / 60.0 * v_rate.rate_per_min;
        v_carrier := v_billed / 60.0 * COALESCE(v_rate.cost_per_min, 0);
    END IF;

    IF v_call.direction = 'outbound-api' THEN
        v_fee := pv_per_call_fee(v_call.customer_id);
    END IF;

    v_price := round(v_usage + v_fee, 4);

    UPDATE cdrs
       SET billable_ms = v_billed * 1000,
           rate_per_min = v_rate_per_min,
           total_cost = v_price,
           carrier_cost = v_carrier,
           margin = v_price - v_carrier,
           rated_at = NOW()
     WHERE uuid = p_uuid AND start_time = p_start_time;

    IF v_price > 0 THEN
        UPDATE customers
           SET balance = balance - v_price, updated_at = NOW()
         WHERE id = v_call.customer_id
        RETURNING balance INTO v_new_balance;

        INSERT INTO ledger_entries
            (customer_id, amount, currency, entry_type, source, idempotency_key,
             external_ref, balance_after, metadata)
        VALUES
            (v_call.customer_id, -v_price, 'USD', 'usage', 'rating',
             'pv_usage:' || v_call_sid, p_uuid, v_new_balance,
             jsonb_build_object('call_sid', v_call_sid, 'cdr_uuid', p_uuid,
                                'destination', v_call.to_number,
                                'billed_seconds', v_billed,
                                'rate_per_min', v_rate_per_min,
                                'connection_fee', v_connection,
                                'per_call_fee', v_fee))
        ON CONFLICT (idempotency_key) DO NOTHING;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ledger entry for % exists but the call is unrated', v_call_sid;
        END IF;
    END IF;

    UPDATE pv_calls
       SET price = v_price, price_unit = 'USD', billed_seconds = v_billed,
           rated_at = NOW(), updated_at = NOW()
     WHERE call_sid = v_call_sid;

    RETURN v_price;
END;
$$;

-- ---------------------------------------------------------------------------
-- rate_cdr — supersedes the version in 40_payments_ledger.sql.
--
-- product_type 'api' is rated by pv_rate_call (one path, one idempotency key,
-- whether the CDR ingest or an administrator asks). Every other product is
-- rated exactly as before; the only difference is that the UPDATE of cdrs
-- names the CDR's start_time, so it cannot touch another (compressed) chunk.
-- tests/test_pv_money.py proves the result is identical for those products.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION rate_cdr(p_uuid VARCHAR(64))
RETURNS DECIMAL
LANGUAGE plpgsql
AS $$
DECLARE
    v_customer_id INT;
    v_direction VARCHAR;
    v_destination VARCHAR;
    v_duration_ms INT;
    v_product_type VARCHAR;
    v_start_time TIMESTAMPTZ;
    v_rate_table_id INT;
    v_rate DECIMAL;
    v_cost DECIMAL;
    v_carrier_cost DECIMAL;
    v_connection_fee DECIMAL;
    v_min_duration INT;
    v_increment INT;
    v_billable_ms INT;
    v_total_cost DECIMAL;
    v_new_balance DECIMAL;
BEGIN
    SELECT customer_id, direction, destination, duration_ms, product_type, start_time
    INTO v_customer_id, v_direction, v_destination, v_duration_ms, v_product_type, v_start_time
    FROM cdrs WHERE uuid = p_uuid AND rated_at IS NULL;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_product_type = 'api' THEN
        RETURN pv_rate_call(p_uuid, v_start_time);
    END IF;

    SELECT CASE WHEN v_direction = 'inbound' THEN inbound_rate_table_id ELSE outbound_rate_table_id END
    INTO v_rate_table_id
    FROM customer_rate_assignments WHERE customer_id = v_customer_id;

    v_rate_table_id := COALESCE(v_rate_table_id, 1);

    SELECT rate_per_min, cost_per_min, connection_fee, min_duration, increment
    INTO v_rate, v_cost, v_connection_fee, v_min_duration, v_increment
    FROM get_rate(v_rate_table_id, v_destination);

    v_rate := COALESCE(v_rate, 0.01);
    v_connection_fee := COALESCE(v_connection_fee, 0);
    v_min_duration := COALESCE(v_min_duration, 0) * 1000;
    v_increment := COALESCE(v_increment, 6) * 1000;

    v_billable_ms := GREATEST(v_duration_ms, v_min_duration);
    v_billable_ms := CEIL(v_billable_ms::DECIMAL / v_increment) * v_increment;

    v_total_cost := v_connection_fee + (v_billable_ms / 60000.0 * v_rate);

    v_carrier_cost := v_billable_ms / 60000.0 * COALESCE(v_cost, 0);

    UPDATE cdrs
    SET billable_ms = v_billable_ms,
        rate_per_min = v_rate,
        total_cost = v_total_cost,
        carrier_cost = v_carrier_cost,
        margin = v_total_cost - v_carrier_cost,
        rated_at = NOW()
    WHERE uuid = p_uuid AND start_time = v_start_time;

    UPDATE customers
    SET balance = balance - v_total_cost, updated_at = NOW()
    WHERE id = v_customer_id
    RETURNING balance INTO v_new_balance;

    INSERT INTO ledger_entries
        (customer_id, amount, currency, entry_type, source, idempotency_key,
         external_ref, balance_after, metadata)
    VALUES
        (v_customer_id, -v_total_cost, 'USD', 'usage', 'rating', p_uuid,
         p_uuid, v_new_balance,
         jsonb_build_object('cdr_uuid', p_uuid, 'destination', v_destination,
                            'billable_ms', v_billable_ms, 'rate_per_min', v_rate))
    ON CONFLICT (idempotency_key) DO NOTHING;

    RETURN v_total_cost;
END;
$$;

-- ---------------------------------------------------------------------------
-- Grants
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON
    pv_signing_secrets, pv_webhook_outbox, pv_webhook_deliveries TO api;
GRANT USAGE, SELECT ON
    pv_signing_secrets_id_seq, pv_webhook_outbox_seq_seq, pv_webhook_deliveries_id_seq TO api;
GRANT SELECT ON pv_fs_signing_secret TO api;

-- freeswitch: the view only. (REVOKE makes a re-run on a database where
-- someone granted more put it right.)
REVOKE ALL ON pv_signing_secrets, pv_webhook_outbox, pv_webhook_deliveries FROM freeswitch;
GRANT SELECT ON pv_fs_signing_secret TO freeswitch;

REVOKE ALL ON FUNCTION pv_max_call_seconds(INT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION pv_max_inbound_seconds(INT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pv_max_call_seconds(INT, TEXT) TO api, freeswitch;
GRANT EXECUTE ON FUNCTION pv_max_inbound_seconds(INT) TO api, freeswitch;
REVOKE ALL ON FUNCTION pv_rate_call(VARCHAR, TIMESTAMPTZ) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pv_rate_call(VARCHAR, TIMESTAMPTZ) TO api;
GRANT EXECUTE ON FUNCTION rate_cdr(VARCHAR) TO api;
