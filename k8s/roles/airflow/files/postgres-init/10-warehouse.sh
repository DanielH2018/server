#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -v writer_pw="$WAREHOUSE_WRITER_PASSWORD" \
  -v reader_pw="$WAREHOUSE_READER_PASSWORD" \
  --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE ROLE warehouse_writer LOGIN PASSWORD :'writer_pw';
CREATE ROLE warehouse_reader LOGIN PASSWORD :'reader_pw';
CREATE DATABASE warehouse OWNER warehouse_writer;
REVOKE CONNECT ON DATABASE airflow FROM PUBLIC;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE warehouse TO warehouse_reader;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname warehouse <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE warehouse_writer GRANT SELECT ON TABLES TO warehouse_reader;
SQL
