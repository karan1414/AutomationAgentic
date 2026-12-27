-- A publish request is a separate leased job; verification jobs remain read-only.
ALTER TABLE jobs
    ADD COLUMN publish_batch_id uuid REFERENCES verification_batches(job_id),
    ADD COLUMN review_digest text CHECK (review_digest ~ '^[0-9a-f]{64}$'),
    DROP CONSTRAINT job_input,
    DROP CONSTRAINT jobs_error_code_check,
    ADD CONSTRAINT jobs_error_code_check CHECK (error_code IN ('needs_input','access_denied','repo_changed',
        'stale_base','mcp_unavailable','locator_unverified','unsafe_change','timeout',
        'verification_failed','publication_failed','internal_error')),
    ADD CONSTRAINT job_input CHECK (
        (kind = 'analysis' AND num_nonnulls(framework_version,input_type,input_text) = 0)
        OR (kind = 'generation' AND framework_version IS NOT NULL AND num_nonnulls(input_type,input_text)
            = CASE WHEN review_only OR publish_batch_id IS NOT NULL THEN 0 ELSE 2 END)
    ),
    ADD CONSTRAINT explicit_publication CHECK (
        (publish_batch_id IS NULL AND review_digest IS NULL)
        OR (publish_batch_id IS NOT NULL AND review_digest IS NOT NULL AND kind = 'generation'
            AND NOT review_only AND base_sha IS NOT NULL AND stage = 'publish')
    );

CREATE UNIQUE INDEX one_live_or_published_batch_pr ON jobs(publish_batch_id)
    WHERE publish_batch_id IS NOT NULL AND status IN ('queued','running','succeeded','draft_pr');
CREATE INDEX batch_publish_history ON jobs(publish_batch_id, created_at DESC, id DESC)
    WHERE publish_batch_id IS NOT NULL;

CREATE OR REPLACE VIEW job_results AS
    SELECT j.id, j.project_id, j.kind, j.status, j.stage,
           coalesce(j.framework_version, f.version) AS framework_version,
           j.attempts, j.repairs, j.base_sha, j.commit_sha, j.test_result,
           j.pr_url, j.summary, j.error_code, j.created_at, j.finished_at
      FROM jobs j LEFT JOIN frameworks f ON j.id = f.analysis_id
     WHERE NOT j.review_only AND j.publish_batch_id IS NULL;

INSERT INTO schema_migrations(version) VALUES ('006_draft_publication');
