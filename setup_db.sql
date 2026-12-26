-- Not normally needed: with DB_ROOT_PASSWORD set, whisker-local creates all this itself.
-- This is the by-hand alternative. Run once as root on your own MariaDB server.
-- Replace both passwords with the ones in your .env.
CREATE DATABASE IF NOT EXISTS whisker CHARACTER SET utf8mb4;

-- DB_PASSWORD
CREATE USER IF NOT EXISTS 'whisker'@'%' IDENTIFIED BY 'CHANGE_ME_DB_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, CREATE VIEW, ALTER, DROP, INDEX ON whisker.* TO 'whisker'@'%';

-- GRAFANA_DB_PASSWORD (read-only)
CREATE USER IF NOT EXISTS 'grafana_ro'@'%' IDENTIFIED BY 'CHANGE_ME_GRAFANA_DB_PASSWORD';
GRANT SELECT ON whisker.* TO 'grafana_ro'@'%';
