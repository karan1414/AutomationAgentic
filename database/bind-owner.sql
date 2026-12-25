-- Run before first login with -v github_id=... -v owner_id=... as the migration owner.
-- Verify the numeric ID independently. Never match a name or email.
\set ON_ERROR_STOP on
BEGIN;
-- \gset requires exactly one returned row. An unknown owner aborts the transaction.
INSERT INTO auth_users(github_id, legacy_owner_id)
SELECT :'github_id'::bigint, :'owner_id'
WHERE EXISTS (SELECT FROM projects WHERE owner_id=:'owner_id')
RETURNING github_id, owner_id \gset bound_
COMMIT;
\echo Bound GitHub user :bound_github_id to :bound_owner_id
