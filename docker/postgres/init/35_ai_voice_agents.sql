-- ==========================================================================
-- 35_ai_voice_agents.sql
-- AI voice agents: ai_agents + ai_agent_sessions.
--
-- INIT TWIN of docker/postgres/migrations/2026-07-01_ai_voice_agents.sql.
-- A fresh database gets this schema from init/ (files run in name order on
-- first initdb). The migrations/ file is kept for its history and operator
-- notes; the SQL below is the same statements.
--
-- Idempotent: every statement is IF NOT EXISTS / CREATE OR REPLACE / a
-- repeatable GRANT, so it is safe to re-run by hand on an existing database:
--
--   psql -U <superuser> -d voip -v ON_ERROR_STOP=1 -f docker/postgres/init/35_ai_voice_agents.sql
-- ==========================================================================

BEGIN;

-- ---------------------------------------------------------------------------
-- ai_agents — tenant-owned agent configuration
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_agents (
    id                    INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id           INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name                  TEXT NOT NULL,
    enabled               BOOLEAN NOT NULL DEFAULT true,

    system_prompt         TEXT NOT NULL DEFAULT 'You are a helpful voice assistant answering a phone call. Keep replies short and spoken-friendly.',
    greeting              TEXT,

    -- Speech-to-text provider (self-hosted Whisper HTTP is the default path).
    stt_provider          TEXT,           -- whisper_http | deepgram | noop | ...
    stt_model             TEXT,
    stt_language          TEXT,
    stt_base_url          TEXT,           -- self-hosted whisper server base URL
    stt_api_key_ref       TEXT,           -- ENV VAR NAME (not the secret)

    -- LLM provider (OpenAI-compatible; self-hosted vLLM/Ollama by default).
    llm_provider          TEXT,           -- openai_compat | azure | ...
    llm_model             TEXT,
    llm_base_url          TEXT,           -- e.g. http://vllm:8000/v1
    llm_api_key_ref       TEXT,           -- ENV VAR NAME (not the secret)
    temperature           NUMERIC(4,2) NOT NULL DEFAULT 0.4,
    max_tokens            INT NOT NULL DEFAULT 512,

    -- TTS provider (self-hosted Piper/HTTP by default).
    tts_provider          TEXT,           -- http | openai | elevenlabs | ...
    tts_voice             TEXT,
    tts_model             TEXT,
    tts_base_url          TEXT,           -- self-hosted TTS server base URL
    tts_api_key_ref       TEXT,           -- ENV VAR NAME (not the secret)

    -- Behavior / guardrails.
    tools                 JSONB NOT NULL DEFAULT '[]'::jsonb,   -- extra tool/function defs
    fallback_destination  TEXT,           -- E.164/extension to transfer to on failure
    max_turns             INT NOT NULL DEFAULT 40,
    max_duration_seconds  INT NOT NULL DEFAULT 600,
    barge_in_enabled      BOOLEAN NOT NULL DEFAULT true,
    store_transcript      BOOLEAN NOT NULL DEFAULT true,          -- per-agent compliance switch

    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Listing: by owning customer (tenant scoping) + lifecycle filter.
CREATE INDEX IF NOT EXISTS idx_ai_agents_customer ON ai_agents (customer_id);
CREATE INDEX IF NOT EXISTS idx_ai_agents_customer_enabled
    ON ai_agents (customer_id, enabled) WHERE enabled = true;

-- ---------------------------------------------------------------------------
-- ai_agent_sessions — one row per call handled by an agent
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_agent_sessions (
    id                    INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    agent_id              INT NOT NULL REFERENCES ai_agents(id) ON DELETE CASCADE,
    call_uuid             VARCHAR(64),
    customer_id           INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,

    status                VARCHAR(16) NOT NULL DEFAULT 'active',   -- active | completed | failed
    outcome               VARCHAR(32),                             -- transferred | completed_by_tool | no_input | max_duration | ...
    turn_count            INT NOT NULL DEFAULT 0,

    transcript            JSONB,          -- turn-by-turn (NULL when store_transcript=false)
    tool_calls            JSONB,          -- summary of tool invocations
    result                JSONB,          -- captured structured data / disposition

    -- Cost inputs (for metering / billing).
    stt_seconds           NUMERIC(10,2),
    llm_prompt_tokens     INT,
    llm_completion_tokens INT,
    tts_characters        INT,

    started_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at              TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Lookups: sessions for an agent; tenant scoping; correlate to a call leg.
CREATE INDEX IF NOT EXISTS idx_ai_sessions_agent ON ai_agent_sessions (agent_id);
CREATE INDEX IF NOT EXISTS idx_ai_sessions_customer ON ai_agent_sessions (customer_id);
CREATE INDEX IF NOT EXISTS idx_ai_sessions_call_uuid ON ai_agent_sessions (call_uuid);

-- ---------------------------------------------------------------------------
-- Grants — runtime API role needs row CRUD (least-privilege: no DDL). No
-- freeswitch grant: the call path does not read these tables.
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ai_agents TO api;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ai_agent_sessions TO api;

-- Grant USAGE on the owning IDENTITY sequences so INSERTs can draw nextval.
-- (Resolved dynamically + idempotently; identity sequences have generated names.)
DO $$
DECLARE
    seqname TEXT;
BEGIN
    seqname := pg_get_serial_sequence('public.ai_agents', 'id');
    IF seqname IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO api', seqname);
    END IF;
    seqname := pg_get_serial_sequence('public.ai_agent_sessions', 'id');
    IF seqname IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO api', seqname);
    END IF;
END $$;

COMMIT;
