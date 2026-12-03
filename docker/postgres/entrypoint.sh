#!/bin/bash
# All-in-one dev/test image: run PostgreSQL AND PgBouncer in one container so the
# local stack exercises the SAME pooled :6432 path as production (where PgBouncer
# is a separate bare-metal service). In production this image is NOT used — bare
# PG + bare PgBouncer run on the services VM.
#
# Credentials come ONLY from the environment — there is no default password
# anywhere in this image or in the init scripts:
#   POSTGRES_PASSWORD  superuser (the base image's variable)
#   DB_FS_PASSWORD     role "freeswitch" (FS_DB_USER)
#   DB_API_PASSWORD    role "api"        (API_DB_USER)
# The two role passwords are applied on EVERY start, so the environment is the
# source of truth on a fresh database and on an existing one alike.
set -e

: "${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD}"
: "${DB_FS_PASSWORD:?set DB_FS_PASSWORD (password of the freeswitch database role)}"
: "${DB_API_PASSWORD:?set DB_API_PASSWORD (password of the api database role)}"

PG_DB="${POSTGRES_DB:-voip}"
PG_SUPER_USER="${POSTGRES_USER:-voip}"
PG_SUPER_PASS="${POSTGRES_PASSWORD}"
FS_USER="${FS_DB_USER:-freeswitch}"
API_USER="${API_DB_USER:-api}"

# Start PostgreSQL via the base TimescaleDB entrypoint in the background.
# ("$@" = the CMD, i.e. "postgres", plus any extra args.)
docker-entrypoint.sh "$@" &
PG_PID=$!

# Wait for PostgreSQL to accept TCP connections. During first initdb the base
# entrypoint runs the init scripts on a temporary server that listens on the
# unix socket only, so this loop also waits for init to finish.
until pg_isready -U "$PG_SUPER_USER" -d "$PG_DB" -h 127.0.0.1 -p 5432 >/dev/null 2>&1; do
    if ! kill -0 "$PG_PID" 2>/dev/null; then
        echo "[pgbouncer-init] ERROR: PostgreSQL exited during startup" >&2
        exit 1
    fi
    echo "[pgbouncer-init] waiting for PostgreSQL..."
    sleep 1
done

# Set the service roles' passwords from the environment. The values are passed
# as psql variables (never on a command line, never interpolated into SQL by
# the shell) and quoted by psql itself (:'var' / :"var"). The statement is not
# logged: log_statement is switched off for this session.
echo "[pgbouncer-init] applying service role passwords from the environment..."
PGPASSWORD="$PG_SUPER_PASS" psql -h 127.0.0.1 -p 5432 -U "$PG_SUPER_USER" -d "$PG_DB" \
    -X -q -v ON_ERROR_STOP=1 \
    -v fs_user="$FS_USER" -v api_user="$API_USER" \
    -v fs_pw="$DB_FS_PASSWORD" -v api_pw="$DB_API_PASSWORD" <<'SQL'
SET log_statement = 'none';
SET log_min_duration_statement = -1;
ALTER ROLE :"fs_user"  WITH LOGIN PASSWORD :'fs_pw';
ALTER ROLE :"api_user" WITH LOGIN PASSWORD :'api_pw';
SQL

# Build the PgBouncer userlist from the roles' REAL stored secrets in pg_authid
# (SCRAM-SHA-256 verifiers on PG16). With auth_type=scram-sha-256, PgBouncer
# authenticates clients against these secrets AND passes them through to log in
# to PostgreSQL. Re-derived every boot, so it follows the passwords set above.
echo "[pgbouncer-init] building userlist from pg_authid SCRAM secrets..."
# Emit exactly: "user" "secret"  (PgBouncer userlist format — double-quoted).
# SCRAM verifiers contain '$' and ':' but never '"', so plain concatenation is safe.
PGPASSWORD="$PG_SUPER_PASS" psql -h 127.0.0.1 -p 5432 -U "$PG_SUPER_USER" -d "$PG_DB" \
    -X -A -t -v ON_ERROR_STOP=1 \
    -v su="$PG_SUPER_USER" -v fs_user="$FS_USER" -v api_user="$API_USER" \
    > /etc/pgbouncer/userlist.txt <<'SQL'
SELECT '"' || rolname || '" "' || rolpassword || '"'
  FROM pg_authid
 WHERE rolname IN (:'su', :'fs_user', :'api_user')
   AND rolpassword IS NOT NULL;
SQL

# Sanity: every role we expect must have landed a secret, else PgBouncer auth
# will silently reject that user. Fail loud instead.
if [ "$(grep -c '"' /etc/pgbouncer/userlist.txt)" -lt 3 ]; then
    echo "[pgbouncer-init] ERROR: userlist is missing a role secret (expected 3 roles)" >&2
    exit 1
fi

echo "[pgbouncer-init] starting PgBouncer on :6432..."
# Run in the foreground (no -d, so no pidfile needed) but backgrounded by the
# shell; the `user = postgres` directive drops root privileges. Logs flow to
# the container's stdout/stderr.
pgbouncer /etc/pgbouncer/pgbouncer.ini &

# Keep the container alive on PostgreSQL (the main process). If PG exits, so do we.
wait "$PG_PID"
