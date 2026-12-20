#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --set=app_password="$DB_APP_PASSWORD" <<'SQL'
CREATE ROLE automation_app LOGIN PASSWORD :'app_password';
GRANT USAGE ON SCHEMA public TO automation_app;
GRANT SELECT ON projects, frameworks, jobs, project_versions, job_results TO automation_app;
GRANT INSERT ON projects, frameworks, jobs TO automation_app;
GRANT UPDATE (secret_ref) ON projects TO automation_app;
GRANT UPDATE (approved_rules,approved_by,approved_at) ON frameworks TO automation_app;
GRANT UPDATE (stage,status,attempts,repairs,lease_id,lease_until,base_sha,finished_at,error_code,summary,test_result,commit_sha,pr_url) ON jobs TO automation_app;
SQL
