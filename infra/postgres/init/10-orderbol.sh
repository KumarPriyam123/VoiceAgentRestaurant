#!/usr/bin/env bash
# Runs once, when the Postgres volume is first initialised.
# Creates the n8n role and database and the integration-test database.
# Values are passed as psql variables so they are quoted, never spliced into SQL.
set -euo pipefail

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v n8n_user="$N8N_DB_USER" -v n8n_pass="$N8N_DB_PASSWORD" \
  -v test_db="${POSTGRES_DB}_test" <<'SQL'
CREATE ROLE :"n8n_user" LOGIN PASSWORD :'n8n_pass';
CREATE DATABASE n8n OWNER :"n8n_user";
CREATE DATABASE :"test_db" OWNER CURRENT_USER;
SQL
