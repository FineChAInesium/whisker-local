#!/bin/sh
# Runs once, when the db container starts with an empty volume: read-only login for Grafana.
mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" <<SQL
CREATE USER IF NOT EXISTS 'grafana_ro'@'%' IDENTIFIED BY '$GRAFANA_DB_PASSWORD';
GRANT SELECT ON whisker.* TO 'grafana_ro'@'%';
SQL
