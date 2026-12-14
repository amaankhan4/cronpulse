-- Local development convenience only. CI creates its own test database.
-- The psql \gexec command lets CREATE DATABASE run outside a transaction.
SELECT 'CREATE DATABASE cronpulse_test'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'cronpulse_test')\gexec
