-- 48_build_a_bot.sql — Build-a-Bot (docs/BUILD_A_BOT_CONTRACT.md, Part 1 B1–B8)
--
-- Creates:
--   customers.bots_enabled            per-customer entitlement (admin switch)
--   bots                              one row per bot (draft state; soft delete)
--   bot_versions                      immutable published plans
--   bot_numbers                       number -> bot binding (a number: at most one bot)
--   bot_conversations                 one row per call result (idempotent on call_uuid)
--   bot_transcripts                   transcripts, own table (purged after the retention days)
--   bot_collections                   details a bot collected (+ email state)
--   bot_outbox                        email / completion-webhook deliveries
--   bot_do_not_call                   numbers that asked not to be called (per customer)
--   bot_jobs, bot_outbound_calls      Operations Worker jobs and their calls
--   bot_usage_daily                   per-customer daily usage counters
--   bab_fs_number, bab_fs_bot, bab_fs_outbound_call
--                                     the read-only views FreeSWITCH reads (B5)
--
-- Also adds 'bot' to did_inventory.product_type (cdrs.product_type is an
-- unconstrained VARCHAR(10): 'bot' needs no change there).
--
-- The retired AI Voice Agents tables (ai_agents, ai_agent_sessions — script 35)
-- are deliberately LEFT IN PLACE with their data. Nothing reads them any more.
--
-- Idempotent: safe to run on an existing database (by hand, psql -v
-- ON_ERROR_STOP=1 -f) and on a fresh init in file order. Never drops a table or
-- a column.

-- ---------------------------------------------------------------------------
-- Entitlement
-- ---------------------------------------------------------------------------
ALTER TABLE customers ADD COLUMN IF NOT EXISTS bots_enabled BOOLEAN NOT NULL DEFAULT false;

-- did_inventory.product_type: allow 'bot' (an admin assigns a number for
-- Build-a-Bot). Keeps every value allowed before.
ALTER TABLE did_inventory DROP CONSTRAINT IF EXISTS did_inventory_product_type_check;
ALTER TABLE did_inventory ADD CONSTRAINT did_inventory_product_type_check
    CHECK (product_type IN ('rcf', 'trunk', 'api', 'ucaas', 'voicemail', 'bot'));

-- ---------------------------------------------------------------------------
-- Bots and their immutable versions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bots (
    id                  SERIAL PRIMARY KEY,
    customer_id         INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name                VARCHAR(80) NOT NULL,
    mold                VARCHAR(32) NOT NULL
                            CHECK (mold IN ('receptionist', 'after_hours', 'on_call', 'faq',
                                            'operations_worker', 'custom')),
    mode                VARCHAR(16) NOT NULL DEFAULT 'guided'
                            CHECK (mode IN ('guided', 'developer')),
    status              VARCHAR(16) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft', 'live', 'paused')),
    voice               VARCHAR(32) NOT NULL,
    language            VARCHAR(16) NOT NULL DEFAULT 'en-US',
    answers             JSONB NOT NULL DEFAULT '{}'::jsonb,
    developer           JSONB,
    include_transcript  BOOLEAN NOT NULL DEFAULT false,
    -- the current draft, compiled on every save (NULL when the draft is invalid)
    draft_plan          JSONB,
    draft_ok            BOOLEAN NOT NULL DEFAULT false,
    draft_hash          VARCHAR(64),
    published_version   INT,
    published_hash      VARCHAR(64),
    created_by          INT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at          TIMESTAMPTZ,
    CONSTRAINT bots_mode_matches_mold CHECK ((mode = 'developer') = (mold = 'custom'))
);
CREATE INDEX IF NOT EXISTS idx_bots_customer ON bots(customer_id) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS bot_versions (
    id                  SERIAL PRIMARY KEY,
    bot_id              INT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    version             INT NOT NULL CHECK (version >= 1),
    plan                JSONB NOT NULL,
    template_version    VARCHAR(40) NOT NULL,
    content_hash        VARCHAR(64) NOT NULL,
    -- what the plan was compiled from (the completion webhook of a live call
    -- uses the published developer settings, never the draft)
    answers             JSONB NOT NULL DEFAULT '{}'::jsonb,
    developer           JSONB,
    include_transcript  BOOLEAN NOT NULL DEFAULT false,
    published_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_by        INT REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT uq_bot_versions_bot_version UNIQUE (bot_id, version)
);

-- A published version never changes.
CREATE OR REPLACE FUNCTION bab_versions_immutable() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'bot_versions rows are immutable';
END
$$;
DROP TRIGGER IF EXISTS trg_bab_versions_immutable ON bot_versions;
CREATE TRIGGER trg_bab_versions_immutable BEFORE UPDATE ON bot_versions
    FOR EACH ROW EXECUTE FUNCTION bab_versions_immutable();

-- ---------------------------------------------------------------------------
-- Number bindings: a number is bound to at most one bot, a bot has at most one
-- number. The API also refuses a number that another product uses (and the
-- other products refuse a number bound to a bot: services/number_ownership.py).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bot_numbers (
    id          SERIAL PRIMARY KEY,
    bot_id      INT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    customer_id INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    did         VARCHAR(20) NOT NULL,
    bound_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    bound_by    INT REFERENCES users(id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bot_numbers_did ON bot_numbers(did);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bot_numbers_bot ON bot_numbers(bot_id);

-- ---------------------------------------------------------------------------
-- Operations Worker jobs (declared before conversations, which reference calls)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bot_jobs (
    id               SERIAL PRIMARY KEY,
    bot_id           INT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name             VARCHAR(80) NOT NULL,
    purpose          TEXT NOT NULL,
    caller_id        VARCHAR(20) NOT NULL,
    call_window      JSONB NOT NULL,
    max_attempts     SMALLINT NOT NULL DEFAULT 2 CHECK (max_attempts BETWEEN 1 AND 5),
    retry_minutes    INT NOT NULL DEFAULT 30 CHECK (retry_minutes BETWEEN 5 AND 1440),
    leave_voicemail  BOOLEAN NOT NULL DEFAULT false,
    status           VARCHAR(16) NOT NULL DEFAULT 'active'
                         CHECK (status IN ('active', 'completed', 'cancelled')),
    created_by       INT REFERENCES users(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at     TIMESTAMPTZ,
    cancelled_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_bot_jobs_bot ON bot_jobs(bot_id);
CREATE INDEX IF NOT EXISTS idx_bot_jobs_active ON bot_jobs(customer_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS bot_outbound_calls (
    id               BIGSERIAL PRIMARY KEY,
    job_id           INT NOT NULL REFERENCES bot_jobs(id) ON DELETE CASCADE,
    bot_id           INT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    position         INT NOT NULL,
    contact_name     VARCHAR(80) NOT NULL,
    destination      VARCHAR(20) NOT NULL,
    notes            TEXT,
    status           VARCHAR(24) NOT NULL DEFAULT 'queued'
                         CHECK (status IN ('queued', 'calling', 'done', 'no_answer', 'busy',
                                           'failed', 'skipped_do_not_call', 'cancelled')),
    attempts         SMALLINT NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    claimed_at       TIMESTAMPTZ,
    last_attempt_at  TIMESTAMPTZ,
    outcome          VARCHAR(20),
    caller_mood      VARCHAR(12),
    conversation_id  BIGINT,
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bot_calls_job ON bot_outbound_calls(job_id, position);
CREATE INDEX IF NOT EXISTS idx_bot_calls_due ON bot_outbound_calls(customer_id, next_attempt_at)
    WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS idx_bot_calls_calling ON bot_outbound_calls(customer_id)
    WHERE status = 'calling';

-- ---------------------------------------------------------------------------
-- Conversations, transcripts, collections
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bot_conversations (
    id                 BIGSERIAL PRIMARY KEY,
    call_uuid          VARCHAR(64) NOT NULL,
    bot_id             INT REFERENCES bots(id) ON DELETE SET NULL,
    customer_id        INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    bot_version        INT NOT NULL DEFAULT 0,
    direction          VARCHAR(10) NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    test               BOOLEAN NOT NULL DEFAULT false,
    outbound_call_id   BIGINT REFERENCES bot_outbound_calls(id) ON DELETE SET NULL,
    caller             VARCHAR(32),
    called             VARCHAR(32),
    started_at         TIMESTAMPTZ NOT NULL,
    ended_at           TIMESTAMPTZ,
    talk_seconds       INT NOT NULL DEFAULT 0,
    segments           SMALLINT NOT NULL DEFAULT 1,
    outcome            VARCHAR(20) NOT NULL,
    routed_to          VARCHAR(24),
    route_result       VARCHAR(12),
    caller_mood        VARCHAR(12),
    collections_count  INT NOT NULL DEFAULT 0,
    model              VARCHAR(80),
    error              TEXT,
    received_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bot_conversations_call_uuid ON bot_conversations(call_uuid);
CREATE INDEX IF NOT EXISTS idx_bot_conversations_bot ON bot_conversations(bot_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_bot_conversations_customer
    ON bot_conversations(customer_id, started_at DESC);

CREATE TABLE IF NOT EXISTS bot_transcripts (
    conversation_id  BIGINT PRIMARY KEY REFERENCES bot_conversations(id) ON DELETE CASCADE,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    entries          JSONB NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bot_transcripts_created ON bot_transcripts(created_at);

CREATE TABLE IF NOT EXISTS bot_collections (
    id               BIGSERIAL PRIMARY KEY,
    conversation_id  BIGINT NOT NULL REFERENCES bot_conversations(id) ON DELETE CASCADE,
    bot_id           INT REFERENCES bots(id) ON DELETE SET NULL,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    collect_id       VARCHAR(24) NOT NULL,
    label            VARCHAR(80) NOT NULL,
    fields           JSONB NOT NULL DEFAULT '{}'::jsonb,
    caller           VARCHAR(32),
    email_state      VARCHAR(16) NOT NULL DEFAULT 'pending'
                         CHECK (email_state IN ('pending', 'sent', 'not_configured', 'failed')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bot_collections_customer ON bot_collections(customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bot_collections_conversation ON bot_collections(conversation_id);

-- Email and completion-webhook deliveries. One row per conversation and kind.
CREATE TABLE IF NOT EXISTS bot_outbox (
    id               BIGSERIAL PRIMARY KEY,
    kind             VARCHAR(16) NOT NULL CHECK (kind IN ('email', 'webhook')),
    conversation_id  BIGINT NOT NULL REFERENCES bot_conversations(id) ON DELETE CASCADE,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    status           VARCHAR(16) NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'not_configured')),
    payload          JSONB NOT NULL DEFAULT '{}'::jsonb,
    attempts         SMALLINT NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    claimed_at       TIMESTAMPTZ,
    last_error       TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at          TIMESTAMPTZ,
    CONSTRAINT uq_bot_outbox_conversation_kind UNIQUE (conversation_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_bot_outbox_due ON bot_outbox(next_attempt_at) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS bot_do_not_call (
    id               SERIAL PRIMARY KEY,
    customer_id      INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    number           VARCHAR(20) NOT NULL,
    bot_id           INT REFERENCES bots(id) ON DELETE SET NULL,
    conversation_id  BIGINT REFERENCES bot_conversations(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_bot_do_not_call UNIQUE (customer_id, number)
);

CREATE TABLE IF NOT EXISTS bot_usage_daily (
    customer_id     INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    day             DATE NOT NULL,
    conversations   INT NOT NULL DEFAULT 0,
    talk_seconds    BIGINT NOT NULL DEFAULT 0,
    outbound_calls  INT NOT NULL DEFAULT 0,
    PRIMARY KEY (customer_id, day)
);

-- ---------------------------------------------------------------------------
-- What FreeSWITCH reads (B5). Views run with their owner's rights, so the
-- freeswitch role needs SELECT on these three views and nothing else.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW bab_fs_number AS
SELECT n.did,
       b.id                              AS bot_id,
       b.customer_id,
       b.status,
       (c.status = 'active')             AS customer_active,
       c.bots_enabled
  FROM bot_numbers n
  JOIN bots b      ON b.id = n.bot_id AND b.deleted_at IS NULL
  JOIN customers c ON c.id = b.customer_id
  LEFT JOIN did_inventory i ON i.did = n.did
 WHERE b.status IN ('live', 'paused')
   AND (i.id IS NULL OR (i.status = 'assigned' AND i.customer_id = b.customer_id));

CREATE OR REPLACE VIEW bab_fs_bot AS
SELECT b.id                              AS bot_id,
       b.customer_id,
       (c.status = 'active')             AS customer_active,
       c.bots_enabled,
       b.status,
       b.published_version,
       v.plan                            AS published_plan,
       b.draft_plan,
       b.draft_ok
  FROM bots b
  JOIN customers c ON c.id = b.customer_id
  LEFT JOIN bot_versions v ON v.bot_id = b.id AND v.version = b.published_version
 WHERE b.deleted_at IS NULL;

CREATE OR REPLACE VIEW bab_fs_outbound_call AS
SELECT oc.id,
       oc.bot_id,
       oc.customer_id,
       oc.job_id,
       oc.destination,
       j.caller_id,
       oc.status,
       jsonb_build_object(
           'name', oc.contact_name,
           'notes', oc.notes,
           'purpose', j.purpose,
           'leave_voicemail', j.leave_voicemail
       )                                 AS contact
  FROM bot_outbound_calls oc
  JOIN bot_jobs j  ON j.id = oc.job_id AND j.status = 'active'
  JOIN bots b      ON b.id = oc.bot_id AND b.deleted_at IS NULL
  JOIN customers c ON c.id = oc.customer_id AND c.status = 'active' AND c.bots_enabled
 WHERE oc.status IN ('queued', 'calling');

-- ---------------------------------------------------------------------------
-- Grants
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON
    bots, bot_versions, bot_numbers, bot_jobs, bot_outbound_calls, bot_conversations,
    bot_transcripts, bot_collections, bot_outbox, bot_do_not_call, bot_usage_daily
    TO api;
GRANT USAGE, SELECT ON
    bots_id_seq, bot_versions_id_seq, bot_numbers_id_seq, bot_jobs_id_seq,
    bot_outbound_calls_id_seq, bot_conversations_id_seq, bot_collections_id_seq,
    bot_outbox_id_seq, bot_do_not_call_id_seq
    TO api;
GRANT SELECT ON bab_fs_number, bab_fs_bot, bab_fs_outbound_call TO api;

-- freeswitch: the three views only. (REVOKE makes a re-run on a database where
-- someone granted more by hand converge to the contract.)
REVOKE ALL ON
    bots, bot_versions, bot_numbers, bot_jobs, bot_outbound_calls, bot_conversations,
    bot_transcripts, bot_collections, bot_outbox, bot_do_not_call, bot_usage_daily
    FROM freeswitch;
GRANT SELECT ON bab_fs_number, bab_fs_bot, bab_fs_outbound_call TO freeswitch;
