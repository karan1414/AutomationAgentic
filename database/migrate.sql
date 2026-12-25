-- Run with psql as the migration owner. Refuse empty databases; use schema.sql for those.
\set ON_ERROR_STOP on
BEGIN;
SELECT pg_advisory_xact_lock(hashtext('automation-agentic:schema'));
SELECT 'projects'::regclass, 'frameworks'::regclass, 'jobs'::regclass;
SELECT to_regclass('schema_migrations') IS NULL AS apply_auth \gset
\if :apply_auth
    \ir migrations/001_auth.sql
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='002_github_app') AS apply_github \gset
\if :apply_github
    \ir migrations/002_github_app.sql
\endif
\ir grants.sql
COMMIT;
