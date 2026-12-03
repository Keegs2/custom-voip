-- Users table for JWT authentication
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    customer_id INT REFERENCES customers(id) ON DELETE SET NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user', 'readonly')),
    name VARCHAR(255) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    last_login TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users USING hash (email);
CREATE INDEX IF NOT EXISTS idx_users_customer ON users(customer_id);
GRANT ALL ON users TO api;
GRANT USAGE, SELECT ON users_id_seq TO api;

-- NO USER IS SEEDED HERE. An init script is committed to a public repository,
-- so a user it creates would have a password everyone can read.
--   * The first administrator is created by the API at startup when this table
--     has no admin and BOOTSTRAP_ADMIN_EMAIL + BOOTSTRAP_ADMIN_PASSWORD
--     (>= 12 characters) are set (docker/api/src/services/bootstrap.py).
--   * Sandbox tenant users are created with scripts/sandbox/create_test_users.py,
--     which reads the password from stdin.
