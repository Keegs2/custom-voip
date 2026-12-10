-- 51_pv_flows.sql — Programmable Voice flows (docs/PV_FLOWS_CONTRACT.md F7)
--
-- Creates:
--   pv_flows            a customer's flow: the draft graph, its compiled plan,
--                       and which published version is live
--   pv_flow_versions    published versions; immutable (trigger)
--   api_dids.flow_id    the flow a number runs (NULL = the customer's own URL)
--   pv_calls.flow_id / flow_version
--                       the flow a call started on (version 0 = the draft)
--   trg_api_dids_flow_follows_url
--                       a number whose voice URL is changed to anything but its
--                       flow's own document stops naming the flow, whoever
--                       writes the row
--
-- FreeSWITCH gets nothing new: it reads a flow's document URL from the
-- existing views (pv_fs_number.voice_url, pv_fs_call.voice_url) and fetches
-- documents from the API. It never reads a flow.
--
-- Idempotent: safe to run on an existing database (by hand, psql -v
-- ON_ERROR_STOP=1 -f) and on a fresh init in file order. Never drops a table or
-- a column.

-- ---------------------------------------------------------------------------
-- Flows
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_flows (
    id            BIGSERIAL PRIMARY KEY,
    flow_id       VARCHAR(34) NOT NULL CHECK (flow_id ~ '^FL[0-9a-f]{32}$'),
    customer_id   INT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name          VARCHAR(100) NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
    draft_graph   JSONB NOT NULL,
    -- Written only by the API's compiler; NULL while the draft has an error.
    draft_plan    JSONB,
    draft_ok      BOOLEAN NOT NULL DEFAULT FALSE,
    draft_hash    CHAR(64),
    live_version  INT CHECK (live_version >= 1),
    -- users.id of who made / last changed it (no foreign key, like the audit
    -- log: the flow outlives the user, and an administrator's id is recorded
    -- whether or not this database holds their row).
    created_by    INT,
    updated_by    INT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at    TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pv_flows_flow_id ON pv_flows(flow_id);
CREATE INDEX IF NOT EXISTS idx_pv_flows_customer
    ON pv_flows(customer_id, id DESC) WHERE deleted_at IS NULL;

-- ---------------------------------------------------------------------------
-- Published versions. A row is never changed: a call that started on a
-- version runs that version until it ends.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pv_flow_versions (
    flow_pk           BIGINT NOT NULL REFERENCES pv_flows(id) ON DELETE CASCADE,
    version           INT NOT NULL CHECK (version >= 1),
    graph             JSONB NOT NULL,
    plan              JSONB NOT NULL,
    content_hash      CHAR(64) NOT NULL,
    compiler_version  INT NOT NULL,
    published_by      INT,                 -- users.id, no foreign key (see pv_flows)
    published_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (flow_pk, version)
);

CREATE OR REPLACE FUNCTION pv_flow_versions_immutable() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'pv_flow_versions: version % of flow % is immutable', OLD.version, OLD.flow_pk;
END
$$;
DROP TRIGGER IF EXISTS trg_pv_flow_versions_immutable ON pv_flow_versions;
CREATE TRIGGER trg_pv_flow_versions_immutable BEFORE UPDATE ON pv_flow_versions
    FOR EACH ROW EXECUTE FUNCTION pv_flow_versions_immutable();

-- ---------------------------------------------------------------------------
-- Numbers and calls name their flow by its public id.
-- ---------------------------------------------------------------------------
ALTER TABLE api_dids ADD COLUMN IF NOT EXISTS flow_id VARCHAR(34);
ALTER TABLE api_dids DROP CONSTRAINT IF EXISTS api_dids_flow_id_fkey;
ALTER TABLE api_dids ADD CONSTRAINT api_dids_flow_id_fkey
    FOREIGN KEY (flow_id) REFERENCES pv_flows(flow_id);
CREATE INDEX IF NOT EXISTS idx_api_dids_flow ON api_dids(flow_id) WHERE flow_id IS NOT NULL;

-- No foreign key: a call is history and outlives whatever it ran.
ALTER TABLE pv_calls ADD COLUMN IF NOT EXISTS flow_id VARCHAR(34);
ALTER TABLE pv_calls ADD COLUMN IF NOT EXISTS flow_version INT;

-- A number names a flow only while its voice URL is that flow's document.
-- Older writers of api_dids.voice_url (the legacy number routes, the hosted
-- call-flow tools) know nothing about flow_id; this keeps the two columns in
-- step for them. The API's own flow attach sets both columns together.
CREATE OR REPLACE FUNCTION api_dids_flow_follows_url() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.flow_id IS NOT NULL
       AND NEW.flow_id IS NOT DISTINCT FROM OLD.flow_id
       AND NEW.voice_url IS DISTINCT FROM OLD.voice_url
       AND position('/v2/flow-doc/' || NEW.flow_id || '?' IN COALESCE(NEW.voice_url, '')) = 0 THEN
        NEW.flow_id := NULL;
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS trg_api_dids_flow_follows_url ON api_dids;
CREATE TRIGGER trg_api_dids_flow_follows_url BEFORE UPDATE ON api_dids
    FOR EACH ROW EXECUTE FUNCTION api_dids_flow_follows_url();

-- ---------------------------------------------------------------------------
-- Grants. The freeswitch role gets nothing new. (REVOKE makes a re-run on a
-- database where someone granted more by hand converge to the contract.)
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON pv_flows, pv_flow_versions TO api;
GRANT USAGE, SELECT ON pv_flows_id_seq TO api;
REVOKE ALL ON pv_flows, pv_flow_versions FROM freeswitch;
