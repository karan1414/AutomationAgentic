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
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='003_email_pilot') AS apply_email \gset
\if :apply_email
    \ir migrations/003_email_pilot.sql
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='004_repository_findings') AS apply_findings \gset
\if :apply_findings
    \ir migrations/004_repository_findings.sql
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='005_verification_batches') AS apply_batches \gset
\if :apply_batches
    \ir migrations/005_verification_batches.sql
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='006_draft_publication') AS apply_publication \gset
\if :apply_publication
    \ir migrations/006_draft_publication.sql
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version='007_publish_intents') AS apply_intents \gset
\if :apply_intents
    \ir migrations/007_publish_intents.sql
\endif
\ir grants.sql
COMMIT;
