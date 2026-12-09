-- 49_pv_core.sql — Programmable Voice core (docs/PV_FOUNDATION_CONTRACT.md K1, K2)
--
-- Creates:
--   customers.account_sid       the account identifier a customer sees (AC + 32 hex)
--   api_dids.status_callback_events
--   pv_api_keys                 API keys: prefix + sha256(secret), never the key
--   pv_calls                    one row per call leg (the call resource)
--   pv_call_events              the timeline of a call, keyed by event id
--   pv_call_commands            commands waiting for a live call (redirect)
--   pv_idempotency              stored POST responses, 24 hours
--   pv_fs_number, pv_fs_call, pv_fs_command, pv_take_command()
--                               what FreeSWITCH reads (and the one thing it changes)
--
-- Idempotent: safe to run on an existing database (by hand, psql -v
-- ON_ERROR_STOP=1 -f) and on a fresh init in file order. Never drops a table or
-- a column.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------------------
-- K1 — account SID
-- ---------------------------------------------------------------------------
ALTER TABLE customers ADD COLUMN IF NOT EXISTS account_sid VARCHAR(34);

UPDATE customers
   SET account_sid = 'AC' || encode(gen_random_bytes(16), 'hex')
 WHERE account_sid IS NULL;

-- Every customer created from now on gets one, whoever inserts the row.
ALTER TABLE customers
    ALTER COLUMN account_sid SET DEFAULT ('AC' || encode(gen_random_bytes(16), 'hex'));
ALTER TABLE customers ALTER COLUMN account_sid SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_account_sid ON customers(account_sid);

ALTER TABLE customers DROP CONSTRAINT IF EXISTS customers_account_sid_format;
ALTER TABLE customers ADD CONSTRAINT customers_account_sid_format
    CHECK (account_sid ~ '^AC[0-9a-f]{32}$');

-- ---------------------------------------------------------------------------
-- Numbers: which status callbacks a number's calls send
-- ---------------------------------------------------------------------------
ALTER TABLE api_dids
    ADD COLUMN IF NOT EXISTS status_callback_events TEXT[] NOT NULL DEFAULT '{completed}';

ALTER TABLE api_dids DROP CONSTRAINT IF EXISTS api_dids_status_callback_events_check;
ALTER TABLE api_dids ADD CONSTRAINT api_dids_status_callback_events_check
    CHECK (status_callback_events <@ ARRAY['initiated', 'ringing', 'answered', 'completed']);

-- ---------------------------------------------------------------------------
-- K1 / K6 — API keys. Only the prefix and sha256(secret) are stored.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_api_keys (
    id            BIGSERIAL PRIMARY KEY,
    customer_id   INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name          VARCHAR(80) NOT NULL,
    prefix        VARCHAR(12) NOT NULL CHECK (prefix ~ '^[A-Za-z0-9]{12}$'),
    secret_hash   CHAR(64) NOT NULL CHECK (secret_hash ~ '^[0-9a-f]{64}$'),
    scopes        TEXT[] NOT NULL DEFAULT '{}',
    created_by    INT REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at  TIMESTAMPTZ,
    expires_at    TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ,
    CONSTRAINT pv_api_keys_scopes_check CHECK (scopes <@ ARRAY[
        'calls:read', 'calls:write', 'numbers:read', 'numbers:write',
        'recordings:read', 'webhooks:read', 'webhooks:write', 'usage:read'])
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pv_api_keys_prefix ON pv_api_keys(prefix);
CREATE INDEX IF NOT EXISTS idx_pv_api_keys_customer ON pv_api_keys(customer_id, id DESC);

-- ---------------------------------------------------------------------------
-- K2 — calls
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_calls (
    call_sid                VARCHAR(34) PRIMARY KEY CHECK (call_sid ~ '^CA[0-9a-f]{32}$'),
    customer_id             INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    parent_call_sid         VARCHAR(34) CHECK (parent_call_sid ~ '^CA[0-9a-f]{32}$'),
    direction               VARCHAR(16) NOT NULL
                                CHECK (direction IN ('inbound', 'outbound-api', 'outbound-dial')),
    from_number             VARCHAR(32) NOT NULL DEFAULT '',
    to_number               VARCHAR(32) NOT NULL DEFAULT '',
    status                  VARCHAR(16) NOT NULL DEFAULT 'queued'
                                CHECK (status IN ('queued', 'initiated', 'ringing', 'in-progress',
                                                  'completed', 'busy', 'no-answer', 'failed',
                                                  'canceled')),
    number_did              VARCHAR(20),
    voice_url               TEXT,
    voice_method            VARCHAR(4) NOT NULL DEFAULT 'POST' CHECK (voice_method IN ('GET', 'POST')),
    fallback_url            TEXT,
    status_callback         TEXT,
    status_callback_events  TEXT[] NOT NULL DEFAULT '{completed}'
                                CHECK (status_callback_events
                                       <@ ARRAY['initiated', 'ringing', 'answered', 'completed']),
    ring_timeout_seconds    INT,
    max_duration_seconds    INT,
    queued_at               TIMESTAMPTZ,
    started_at              TIMESTAMPTZ,
    answered_at             TIMESTAMPTZ,
    ended_at                TIMESTAMPTZ,
    duration_seconds        INT,
    hangup_cause            VARCHAR(64),
    sip_code                INT,
    failure_reason          VARCHAR(64),
    node                    VARCHAR(64),
    price                   NUMERIC(12,6),
    price_unit              VARCHAR(3),
    billed_seconds          INT,
    rated_at                TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Internal (not part of the call resource): when the dispatcher handed the
    -- call to FreeSWITCH. A queued call with this set is never sent again
    -- without first asking FreeSWITCH whether the channel exists.
    dispatched_at           TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_pv_calls_customer_created
    ON pv_calls(customer_id, created_at DESC, call_sid DESC);
CREATE INDEX IF NOT EXISTS idx_pv_calls_parent
    ON pv_calls(parent_call_sid) WHERE parent_call_sid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pv_calls_queued
    ON pv_calls(queued_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS idx_pv_calls_live
    ON pv_calls(customer_id) WHERE status IN ('queued', 'initiated', 'ringing', 'in-progress');

-- A terminal status never changes again, whoever writes the row.
CREATE OR REPLACE FUNCTION pv_calls_terminal_is_final() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('completed', 'busy', 'no-answer', 'failed', 'canceled')
       AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'pv_calls %: status % is final', OLD.call_sid, OLD.status;
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS trg_pv_calls_terminal_is_final ON pv_calls;
CREATE TRIGGER trg_pv_calls_terminal_is_final BEFORE UPDATE ON pv_calls
    FOR EACH ROW EXECUTE FUNCTION pv_calls_terminal_is_final();

-- The timeline. No foreign key to pv_calls: an event may arrive before the
-- event that creates its call.
CREATE TABLE IF NOT EXISTS pv_call_events (
    event_id     VARCHAR(64) PRIMARY KEY,
    call_sid     VARCHAR(34) NOT NULL CHECK (call_sid ~ '^CA[0-9a-f]{32}$'),
    customer_id  INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    at           TIMESTAMPTZ NOT NULL,
    seq          BIGSERIAL NOT NULL,
    type         VARCHAR(32) NOT NULL,
    detail       JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_pv_call_events_call ON pv_call_events(call_sid, seq);

CREATE TABLE IF NOT EXISTS pv_call_commands (
    id           BIGSERIAL PRIMARY KEY,
    call_sid     VARCHAR(34) NOT NULL REFERENCES pv_calls(call_sid) ON DELETE CASCADE,
    customer_id  INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    command      VARCHAR(16) NOT NULL CHECK (command IN ('redirect')),
    args         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    taken_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_pv_call_commands_untaken
    ON pv_call_commands(call_sid, id) WHERE taken_at IS NULL;

-- Stored POST responses. status_code is NULL while the first request runs.
CREATE TABLE IF NOT EXISTS pv_idempotency (
    customer_id   INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    key           VARCHAR(255) NOT NULL,
    request_hash  CHAR(64) NOT NULL,
    status_code   INT,
    response      JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_pv_idempotency UNIQUE (customer_id, key)
);
CREATE INDEX IF NOT EXISTS idx_pv_idempotency_created ON pv_idempotency(created_at);

-- ---------------------------------------------------------------------------
-- What FreeSWITCH reads. Views run with their owner's rights, so the
-- freeswitch role needs SELECT on the three views, EXECUTE on
-- pv_take_command, and nothing on the tables.
--
-- pv_fs_number lists disabled numbers too (enabled = false): the engine
-- refuses a call to one, and says so. max_concurrent_calls is never NULL; a
-- value below 1 means no call is allowed (the engine and the API both refuse).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW pv_fs_number AS
SELECT a.did,
       a.customer_id,
       c.account_sid,
       COALESCE(a.enabled, false)            AS enabled,
       a.voice_url,
       COALESCE(a.voice_method, 'POST')      AS voice_method,
       a.fallback_url,
       (c.status = 'active')                 AS customer_active,
       c.international_calling_enabled       AS international_enabled,
       COALESCE(c.max_concurrent_calls, 30)  AS max_concurrent_calls
  FROM api_dids a
  JOIN customers c ON c.id = a.customer_id
  LEFT JOIN did_inventory i ON i.did = a.did
 WHERE i.id IS NULL OR (i.status = 'assigned' AND i.customer_id = a.customer_id);

CREATE OR REPLACE VIEW pv_fs_call AS
SELECT substr(p.call_sid, 3)::uuid           AS call_uuid,
       p.call_sid,
       p.customer_id,
       c.account_sid,
       p.from_number,
       p.to_number,
       p.voice_url,
       p.voice_method,
       p.fallback_url,
       p.ring_timeout_seconds,
       p.max_duration_seconds,
       (c.status = 'active')                 AS customer_active,
       c.international_calling_enabled       AS international_enabled,
       COALESCE(c.max_concurrent_calls, 30)  AS max_concurrent_calls
  FROM pv_calls p
  JOIN customers c ON c.id = p.customer_id
 WHERE p.direction = 'outbound-api'
   AND p.status IN ('queued', 'initiated', 'ringing', 'in-progress');

CREATE OR REPLACE VIEW pv_fs_command AS
SELECT m.id,
       substr(m.call_sid, 3)::uuid           AS call_uuid,
       m.command,
       m.args
  FROM pv_call_commands m
 WHERE m.taken_at IS NULL;

-- Marks the oldest untaken command of a call taken and returns it (no row when
-- there is none). The only write FreeSWITCH can make to these tables.
CREATE OR REPLACE FUNCTION pv_take_command(call_uuid uuid)
    RETURNS TABLE(id bigint, command varchar, args jsonb)
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
AS $$
    UPDATE pv_call_commands m
       SET taken_at = NOW()
     WHERE m.id = (
               SELECT q.id
                 FROM pv_call_commands q
                WHERE q.call_sid = 'CA' || replace(call_uuid::text, '-', '')
                  AND q.taken_at IS NULL
                ORDER BY q.id
                LIMIT 1
                  FOR UPDATE SKIP LOCKED)
    RETURNING m.id, m.command, m.args;
$$;

-- ---------------------------------------------------------------------------
-- Grants
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON
    pv_api_keys, pv_calls, pv_call_events, pv_call_commands, pv_idempotency
    TO api;
GRANT USAGE, SELECT ON
    pv_api_keys_id_seq, pv_call_events_seq_seq, pv_call_commands_id_seq
    TO api;
GRANT SELECT ON pv_fs_number, pv_fs_call, pv_fs_command TO api;

-- freeswitch: the three views and the one function. (REVOKE makes a re-run on
-- a database where someone granted more by hand converge to the contract.)
REVOKE ALL ON
    pv_api_keys, pv_calls, pv_call_events, pv_call_commands, pv_idempotency
    FROM freeswitch;
GRANT SELECT ON pv_fs_number, pv_fs_call, pv_fs_command TO freeswitch;

REVOKE ALL ON FUNCTION pv_take_command(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pv_take_command(uuid) TO freeswitch, api;
