-- Review-only jobs share the existing queue and approval FK, but can never publish.
ALTER TABLE jobs
    ADD COLUMN review_only boolean NOT NULL DEFAULT false,
    ADD COLUMN work_items integer NOT NULL DEFAULT 1 CHECK (work_items BETWEEN 1 AND 5),
    DROP CONSTRAINT jobs_check,
    DROP CONSTRAINT jobs_check2,
    DROP CONSTRAINT jobs_check9,
    ADD CONSTRAINT job_input CHECK (
        (kind = 'analysis' AND num_nonnulls(framework_version,input_type,input_text) = 0)
        OR (kind = 'generation' AND framework_version IS NOT NULL
            AND num_nonnulls(input_type,input_text) = CASE WHEN review_only THEN 0 ELSE 2 END)
    ),
    ADD CONSTRAINT job_completion_stage CHECK (
        status NOT IN ('succeeded','draft_pr') OR stage = CASE
            WHEN kind = 'analysis' THEN 'analyse' WHEN review_only THEN 'verify' ELSE 'publish' END
    ),
    ADD CONSTRAINT job_publication CHECK (
        (pr_url IS NOT NULL) = (NOT review_only AND kind = 'generation'
            AND status IN ('succeeded','draft_pr'))
    ),
    ADD CONSTRAINT review_only_job CHECK (
        (NOT review_only AND work_items = 1) OR (review_only AND kind = 'generation'
            AND status <> 'draft_pr' AND stage <> 'publish' AND commit_sha IS NULL
            AND (status <> 'succeeded' OR test_result IS NOT NULL))
    );

CREATE TABLE verification_batches (
    job_id uuid PRIMARY KEY REFERENCES jobs(id),
    inputs jsonb NOT NULL CHECK (jsonb_typeof(inputs) = 'array'),
    staging_ref text NOT NULL,
    results jsonb NOT NULL CHECK (jsonb_typeof(results) = 'array'),
    artifact jsonb,
    digest text CHECK (digest ~ '^[0-9a-f]{64}$'),
    CHECK ((artifact IS NULL) = (digest IS NULL))
);

CREATE FUNCTION protect_batch_artifact() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.artifact IS NOT NULL THEN
        RAISE EXCEPTION 'verified batch artifacts are immutable';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER immutable_batch_artifact BEFORE UPDATE ON verification_batches
    FOR EACH ROW EXECUTE FUNCTION protect_batch_artifact();

CREATE OR REPLACE VIEW job_results AS
    SELECT j.id, j.project_id, j.kind, j.status, j.stage,
           coalesce(j.framework_version, f.version) AS framework_version,
           j.attempts, j.repairs, j.base_sha, j.commit_sha, j.test_result,
           j.pr_url, j.summary, j.error_code, j.created_at, j.finished_at
      FROM jobs j LEFT JOIN frameworks f ON j.id = f.analysis_id
     WHERE NOT j.review_only;

INSERT INTO schema_migrations(version) VALUES ('005_verification_batches');
