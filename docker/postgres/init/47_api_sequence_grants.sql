-- 47_api_sequence_grants.sql
--
-- The API role must be able to use every sequence in the schema.
--
-- Several earlier scripts grant the API table access without the matching
-- sequence (05_schema_cdr.sql grants `cdrs` to api but its sequences only to
-- freeswitch), and "GRANT ... ON ALL SEQUENCES" in 02/03/04 only covers the
-- sequences that existed when those scripts ran. The visible result was that
-- every call record was refused at insert time with
--     permission denied for sequence cdrs_id_seq
-- while /cdrs/ingest still answered 200 (it must, so FreeSWITCH never retries),
-- so the cdrs table stayed empty.
--
-- Idempotent: safe to run on an existing database and on every fresh init.

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO api;

-- Sequences created later by the role that runs these scripts get the same
-- grant automatically, so a new table cannot reintroduce the problem.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO api;
