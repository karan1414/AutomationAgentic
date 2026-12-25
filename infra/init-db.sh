#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --set=app_password="$DB_APP_PASSWORD" <<'SQL'
CREATE ROLE automation_app LOGIN PASSWORD :'app_password';
\i /opt/aa-database/grants.sql
SQL
