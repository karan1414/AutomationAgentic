GRANT USAGE ON SCHEMA public TO automation_app;
GRANT SELECT ON projects, frameworks, jobs, project_versions, job_results TO automation_app;
GRANT INSERT ON projects, frameworks, jobs TO automation_app;
GRANT UPDATE (secret_ref) ON projects TO automation_app;
GRANT UPDATE (approved_rules,approved_by,approved_at) ON frameworks TO automation_app;
GRANT UPDATE (stage,status,attempts,repairs,lease_id,lease_until,base_sha,finished_at,error_code,summary,test_result,commit_sha,pr_url) ON jobs TO automation_app;

-- Owner binding and account deactivation are reserved for the migration owner.
GRANT SELECT, INSERT (github_id,login), UPDATE (login) ON auth_users TO automation_app;
GRANT SELECT, INSERT (digest,github_id), UPDATE (last_seen_at,revoked_at), DELETE
    ON auth_sessions TO automation_app;
GRANT SELECT, INSERT (state_digest,browser_digest,verifier), DELETE ON oauth_states TO automation_app;

GRANT UPDATE (installation_id, github_connected) ON projects TO automation_app;
GRANT SELECT, INSERT, UPDATE (ciphertext,expires_at,refresh_expires_at,updated_at), DELETE
    ON github_grants TO automation_app;
GRANT SELECT, INSERT (state_digest,session_digest), DELETE ON github_setup_states TO automation_app;
GRANT SELECT, INSERT (delivery) ON github_deliveries TO automation_app;

GRANT SELECT, INSERT, UPDATE (last_seen_at), DELETE ON email_sessions TO automation_app;
GRANT SELECT, INSERT, DELETE ON email_link_requests TO automation_app;
GRANT SELECT, INSERT, UPDATE (results, artifact, digest) ON verification_batches TO automation_app;

GRANT SELECT, INSERT ON publish_intents TO automation_app;
GRANT SELECT, INSERT, DELETE ON analysis_preflights TO automation_app;
