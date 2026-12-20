#!/bin/bash
# Runs in /docker-entrypoint-initdb.d after init-sdio.sql (alphabetical order
# puts init-sdio.sql first). Creates the two service accounts.
set -e
mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" <<SQL
CREATE USER IF NOT EXISTS 'federator'@'%'  IDENTIFIED BY '${FEDDB_PASSWORD}';
CREATE USER IF NOT EXISTS 'superbroker'@'%' IDENTIFIED BY '${SBDB_PASSWORD}';
GRANT ALL PRIVILEGES ON feddb.* TO 'federator'@'%';
GRANT ALL PRIVILEGES ON sbdb.*  TO 'superbroker'@'%';
GRANT ALL PRIVILEGES ON sbdb2.* TO 'superbroker'@'%';
FLUSH PRIVILEGES;
SQL
