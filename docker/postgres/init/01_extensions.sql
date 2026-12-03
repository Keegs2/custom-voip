-- Enable required extensions
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;  -- Query performance monitoring
CREATE EXTENSION IF NOT EXISTS btree_gin;           -- For composite GIN indexes

-- Create additional roles for service isolation.
--
-- NO PASSWORD is set here: an init script is committed to a public repository
-- and must never carry a credential. The roles are created without a password
-- (a role with no password cannot log in over the network), and the container
-- entrypoint (docker/postgres/entrypoint.sh) sets their passwords on EVERY
-- start from the environment:
--     DB_FS_PASSWORD   -> role "freeswitch"
--     DB_API_PASSWORD  -> role "api"
-- (the superuser's comes from POSTGRES_PASSWORD, handled by the base image).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'freeswitch') THEN
        CREATE ROLE freeswitch LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'api') THEN
        CREATE ROLE api LOGIN;
    END IF;
END $$;

-- Performance settings - reduced for Docker Desktop testing
-- Note: TimescaleDB image already has shared_preload_libraries configured
ALTER SYSTEM SET max_connections = 100;
ALTER SYSTEM SET shared_buffers = '256MB';
ALTER SYSTEM SET effective_cache_size = '512MB';
ALTER SYSTEM SET maintenance_work_mem = '64MB';
ALTER SYSTEM SET checkpoint_completion_target = 0.9;
ALTER SYSTEM SET wal_buffers = '16MB';
ALTER SYSTEM SET work_mem = '4MB';
ALTER SYSTEM SET random_page_cost = 1.1;

-- Statement timeout to prevent runaway queries
ALTER SYSTEM SET statement_timeout = '30s';
