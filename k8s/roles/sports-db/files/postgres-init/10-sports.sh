#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -v writer_pw="$SPORTS_WRITER_PASSWORD" \
  -v reader_pw="$SPORTS_READER_PASSWORD" \
  --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE ROLE sports_writer LOGIN PASSWORD :'writer_pw';
CREATE ROLE sports_reader LOGIN PASSWORD :'reader_pw';
CREATE DATABASE sports OWNER sports_writer;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE sports TO sports_reader;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname sports <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE sports_writer GRANT SELECT ON TABLES TO sports_reader;
SQL
